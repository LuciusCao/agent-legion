//! P1 context-compaction flags: absolute tokens only, with an opt-in mode.

use clap::{Args, ValueEnum};

use crate::agent::{CompactionConfig, CompactionFailurePolicy, CompactionMode};

#[derive(Debug, Clone, Copy, ValueEnum)]
enum ModeArg {
    Off,
    Summary,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum FailurePolicyArg {
    Continue,
    Fail,
}

#[derive(Debug, Args)]
pub struct CompactionCli {
    /// Context compaction strategy. Default off preserves the original history.
    #[arg(long, default_value = "off")]
    context_compaction_mode: ModeArg,
    /// Absolute estimated/observed token pressure that triggers compaction.
    #[arg(long, value_parser = clap::value_parser!(u64).range(1..))]
    context_compaction_trigger_tokens: Option<u64>,
    /// Number of recent complete assistant+tool groups retained verbatim.
    #[arg(long, default_value_t = 3, value_parser = clap::value_parser!(u32).range(1..))]
    context_compaction_keep_turns: u32,
    /// Whether a failed summary continues with original history or ends the run.
    #[arg(long, default_value = "continue")]
    context_compaction_failure_policy: FailurePolicyArg,
}

impl CompactionCli {
    pub fn resolve(&self) -> anyhow::Result<CompactionConfig> {
        let mode = match self.context_compaction_mode {
            ModeArg::Off => CompactionMode::Off,
            ModeArg::Summary => CompactionMode::Summary,
        };
        let trigger_tokens = self.context_compaction_trigger_tokens;
        match (mode, trigger_tokens) {
            (CompactionMode::Summary, None) => anyhow::bail!(
                "--context-compaction-mode summary requires --context-compaction-trigger-tokens"
            ),
            (CompactionMode::Off, Some(_)) => anyhow::bail!(
                "--context-compaction-trigger-tokens requires --context-compaction-mode summary"
            ),
            _ => {}
        }
        Ok(CompactionConfig {
            mode,
            trigger_tokens,
            keep_turns: self.context_compaction_keep_turns,
            failure_policy: match self.context_compaction_failure_policy {
                FailurePolicyArg::Continue => CompactionFailurePolicy::Continue,
                FailurePolicyArg::Fail => CompactionFailurePolicy::Fail,
            },
        })
    }
}
