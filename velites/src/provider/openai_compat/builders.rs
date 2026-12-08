//! Chainable OpenAI-compatible provider configuration.

use std::time::Duration;

use super::OpenAiCompatProvider;

impl OpenAiCompatProvider {
    pub fn with_image_input(mut self, supported: bool) -> Self {
        self.image_input = supported;
        self
    }

    /// Override the per-read idle timeout (tests).
    pub fn with_read_idle_timeout(mut self, timeout: Duration) -> Self {
        self.read_idle_timeout = timeout;
        self
    }
}
