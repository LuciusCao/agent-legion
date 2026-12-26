//! Runtime-owned LLM provider/model registry.
//!
//! `~/.velites/models.json` is the single source of truth for models that this
//! harness can execute.  The Host only selects `(provider, model)`; endpoint,
//! protocol dialect and credentials stay local to the Worker machine.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use anyhow::{anyhow, Context};
use serde::{Deserialize, Serialize};

mod config;
mod output_tokens;
pub use config::{ModelCapability, ModelConfig, ModelEntry};
pub use output_tokens::OutputTokensParam;

pub const ENV_MODELS_PATH: &str = "VELITES_MODELS_PATH";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
pub enum ApiKind {
    #[serde(rename = "openai-completions")]
    OpenAiCompletions,
    #[serde(rename = "anthropic-messages")]
    AnthropicMessages,
}

#[derive(Debug, Deserialize)]
pub struct ModelsFile {
    pub providers: BTreeMap<String, ProviderConfig>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ProviderConfig {
    pub api: ApiKind,
    pub base_url: String,
    pub api_key: String,
    #[serde(default = "default_anthropic_version")]
    pub anthropic_version: String,
    pub models: Vec<ModelEntry>,
}

#[derive(Debug, Clone)]
pub struct ResolvedProvider {
    pub name: String,
    pub api: ApiKind,
    pub base_url: String,
    pub api_key: String,
    pub anthropic_version: String,
    pub model: ModelConfig,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ListedModel {
    pub provider: String,
    pub model: String,
}

pub fn default_path() -> anyhow::Result<PathBuf> {
    if let Some(path) = std::env::var_os(ENV_MODELS_PATH) {
        return Ok(PathBuf::from(path));
    }
    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .ok_or_else(|| anyhow!("HOME is not set; cannot locate ~/.velites/models.json"))?;
    Ok(home.join(".velites").join("models.json"))
}

/// The run-time error when no registry file exists (#1102). Every provider,
/// `gateway` / `openai_compat` included, is configured only here; the
/// pre-0.2.0 `~/.velites/config.json` and `VELITES_BASE_URL` /
/// `VELITES_API_KEY` env bridge was removed, so the message names it for
/// operators still relying on it and points at the migration section.
pub fn missing_registry_error(path: &Path, provider: &str) -> anyhow::Error {
    anyhow!(
        "models registry {} does not exist; configure provider {provider:?} and its model \
         there (see docs/architecture/velites-model-registry.md). The legacy \
         ~/.velites/config.json and VELITES_BASE_URL/VELITES_API_KEY are no longer \
         read — migrate them per that doc's 'migrating from 0.1.x' section",
        path.display(),
    )
}

pub fn load_default() -> anyhow::Result<ModelsFile> {
    load(&default_path()?)
}

pub fn load(path: &Path) -> anyhow::Result<ModelsFile> {
    warn_if_world_readable(path);
    let raw = std::fs::read_to_string(path)
        .with_context(|| format!("failed to read models config {}", path.display()))?;
    let file: ModelsFile = serde_json::from_str(&raw)
        .with_context(|| format!("invalid JSON in models config {}", path.display()))?;
    validate(&file)?;
    Ok(file)
}

fn warn_if_world_readable(path: &Path) {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Ok(metadata) = std::fs::metadata(path) {
            let mode = metadata.permissions().mode();
            if mode & 0o077 != 0 {
                eprintln!(
                    "velites: warning: {} has mode {:o}, expected 0600 (may contain apiKey)",
                    path.display(),
                    mode & 0o777,
                );
            }
        }
    }
}

pub fn list_available(file: &ModelsFile) -> anyhow::Result<Vec<ListedModel>> {
    let mut listed = Vec::new();
    for (provider, config) in &file.providers {
        // Discovery is an executability promise, so unresolved credentials
        // make the runtime probe fail instead of advertising unusable models.
        resolve_api_key(&config.api_key).with_context(|| format!("provider {provider:?}"))?;
        for entry in &config.models {
            listed.push(ListedModel {
                provider: provider.clone(),
                model: entry.config().id,
            });
        }
    }
    listed.sort_by(|a, b| (&a.provider, &a.model).cmp(&(&b.provider, &b.model)));
    Ok(listed)
}

pub fn resolve(file: &ModelsFile, provider: &str, model: &str) -> anyhow::Result<ResolvedProvider> {
    let config = file
        .providers
        .get(provider)
        .ok_or_else(|| anyhow!("provider {provider:?} is not configured in models.json"))?;
    let model_config = config
        .models
        .iter()
        .map(ModelEntry::config)
        .find(|candidate| candidate.id == model)
        .ok_or_else(|| anyhow!("model {provider}/{model} is not configured in models.json"))?;
    Ok(ResolvedProvider {
        name: provider.to_string(),
        api: config.api,
        base_url: config.base_url.clone(),
        api_key: resolve_api_key(&config.api_key)
            .with_context(|| format!("provider {provider:?}"))?,
        anthropic_version: config.anthropic_version.clone(),
        model: model_config,
    })
}

impl<'de> Deserialize<'de> for ModelEntry {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct EntryVisitor;

        impl<'de> serde::de::Visitor<'de> for EntryVisitor {
            type Value = ModelEntry;

            fn expecting(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                formatter.write_str("a model id string or model configuration object")
            }

            fn visit_str<E>(self, value: &str) -> Result<Self::Value, E>
            where
                E: serde::de::Error,
            {
                Ok(ModelEntry::Id(value.to_string()))
            }

            fn visit_map<A>(self, mut map: A) -> Result<Self::Value, A::Error>
            where
                A: serde::de::MapAccess<'de>,
            {
                let mut fields = Vec::new();
                while let Some(key) = map.next_key::<String>()? {
                    fields.push((key, map.next_value::<serde_json::Value>()?));
                }
                parse_model_fields(fields)
                    .map(ModelEntry::Config)
                    .map_err(serde::de::Error::custom)
            }
        }

        deserializer.deserialize_any(EntryVisitor)
    }
}

fn parse_model_fields(fields: Vec<(String, serde_json::Value)>) -> Result<ModelConfig, String> {
    let id = fields
        .iter()
        .filter(|(key, _)| key == "id")
        .find_map(|(_, value)| value.as_str())
        .unwrap_or("<missing>")
        .to_string();
    let mut names = std::collections::BTreeSet::new();
    for (key, _) in &fields {
        if !names.insert(key) {
            return Err(format!("model {id:?} has duplicate field `{key}`"));
        }
    }
    if let Some(input) = fields
        .iter()
        .find(|(key, _)| key == "input")
        .map(|(_, value)| value)
    {
        let declared: Vec<config::ModelInput> = serde_json::from_value(input.clone())
            .map_err(|error| format!("model {id:?} field `input` is invalid: {error}"))?;
        let mut modalities = std::collections::BTreeSet::new();
        for modality in declared {
            if !modalities.insert(modality) {
                return Err(format!(
                    "model {id:?} field `input` contains duplicate modality {modality:?}"
                ));
            }
        }
        if modalities.is_empty() {
            return Err(format!("model {id:?} field `input` must not be empty"));
        }
        if !modalities.contains(&config::ModelInput::Text) {
            return Err(format!("model {id:?} field `input` must contain `text`"));
        }
    }
    let fields = fields.into_iter().collect::<serde_json::Map<_, _>>();
    serde_json::from_value(serde_json::Value::Object(fields))
        .map_err(|error| format!("model {id:?}: {error}"))
}

fn validate(file: &ModelsFile) -> anyhow::Result<()> {
    if file.providers.is_empty() {
        return Err(anyhow!("models config must contain at least one provider"));
    }
    for (name, provider) in &file.providers {
        if name.trim().is_empty() || provider.base_url.trim().is_empty() {
            return Err(anyhow!("provider name and baseUrl must not be empty"));
        }
        if provider.api_key.trim().is_empty() {
            return Err(anyhow!("provider {name:?} apiKey must not be empty"));
        }
        if provider.models.is_empty() {
            return Err(anyhow!("provider {name:?} must declare at least one model"));
        }
        let mut ids = std::collections::BTreeSet::new();
        for entry in &provider.models {
            let model = entry.config();
            if model.id.trim().is_empty() || !ids.insert(model.id.clone()) {
                return Err(anyhow!(
                    "provider {name:?} contains an empty or duplicate model id {:?}",
                    model.id
                ));
            }
            if model.max_output_tokens == Some(0)
                || model.thinking_budgets.values().any(|budget| *budget == 0)
            {
                return Err(anyhow!(
                    "provider {name:?} model {:?} token limits must be positive",
                    model.id
                ));
            }
            // #1093: the field choice exists only on the OpenAI dialect;
            // Anthropic Messages always sends `max_tokens`, so a non-default
            // declaration there would be silently ignored — reject it.
            if provider.api == ApiKind::AnthropicMessages
                && model.output_tokens_param != OutputTokensParam::MaxTokens
            {
                return Err(anyhow!(
                    "provider {name:?} model {:?}: outputTokensParam is only supported \
                     for api \"openai-completions\"",
                    model.id
                ));
            }
        }
    }
    Ok(())
}

fn resolve_api_key(value: &str) -> anyhow::Result<String> {
    let variable =
        if let Some(variable) = value.strip_prefix("${").and_then(|v| v.strip_suffix('}')) {
            Some(variable)
        } else {
            value.strip_prefix('$')
        };
    match variable {
        Some(name) if !name.is_empty() => std::env::var(name).with_context(|| {
            format!("environment variable {name} referenced by apiKey is not set")
        }),
        Some(_) => Err(anyhow!("apiKey environment reference must name a variable")),
        None => Ok(value.to_string()),
    }
}

fn default_anthropic_version() -> String {
    "2023-06-01".to_string()
}

// `outputTokensParam` registry tests live in the child module (split for the
// file size budget, #1093); everything else stays inline.
#[cfg(test)]
mod output_tokens_param_tests;
