//! Model-entry configuration, including explicit opt-in capabilities.

use std::collections::BTreeMap;
use std::collections::BTreeSet;

use serde::Deserialize;

use super::OutputTokensParam;

#[derive(Debug, Deserialize)]
#[serde(untagged)]
pub enum ModelEntry {
    Id(String),
    Config(ModelConfig),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Deserialize)]
pub enum ModelCapability {
    #[serde(rename = "image-input")]
    ImageInput,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(super) enum ModelInput {
    Text,
    Image,
}

#[derive(Debug, Clone, Default, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct ModelConfig {
    pub id: String,
    pub max_output_tokens: Option<u64>,
    #[serde(default)]
    pub thinking_budgets: BTreeMap<String, u64>,
    /// Request-body field carrying the per-call output cap on the
    /// `openai-completions` dialect (#1093). Absent → `max_tokens`.
    #[serde(default)]
    pub output_tokens_param: OutputTokensParam,
    /// Explicit model capabilities. Image input is never inferred from the
    /// model id or provider: the operator must opt in after verifying support.
    #[serde(default)]
    pub capabilities: BTreeSet<ModelCapability>,
    #[serde(default = "default_input")]
    pub(super) input: Vec<ModelInput>,
}

fn default_input() -> Vec<ModelInput> {
    vec![ModelInput::Text]
}

impl ModelConfig {
    pub fn supports_image_input(&self) -> bool {
        self.capabilities.contains(&ModelCapability::ImageInput)
            || self.input.contains(&ModelInput::Image)
    }
}

impl ModelEntry {
    pub(super) fn config(&self) -> ModelConfig {
        match self {
            Self::Id(id) => ModelConfig {
                id: id.clone(),
                ..ModelConfig::default()
            },
            Self::Config(config) => {
                let mut config = config.clone();
                if config.input.contains(&ModelInput::Image) {
                    config.capabilities.insert(ModelCapability::ImageInput);
                }
                config
            }
        }
    }
}
