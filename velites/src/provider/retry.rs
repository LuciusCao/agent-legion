//! Internal retry wrapper (design §4 错误语义): transient model-call
//! failures (network errors, timeouts, 429, 5xx, interrupted streams) are
//! retried with exponential backoff INSIDE the harness. Each failed attempt
//! surfaces the pi-compatible `message_end` (stopReason=error) +
//! `auto_retry_start` event pair via `on_attempt_failed`, so a recovered
//! call is visible to the Host — which clears the recorded transient error
//! on the next successful `message_end` (`fold_model_error`), exactly like
//! it does for Node Pi. Deterministic failures (4xx other than 429) pass
//! through untouched and end the run as `stopReason=error` + `errorMessage`
//! with exit 0.

use std::time::Duration;

use super::{CompletionRequest, Provider, ProviderError, RequestKind};
use crate::events::Message;

/// Callback fired for each failed transient attempt BEFORE the backoff sleep,
/// as `(request_kind, retry_number, max_attempts, delay, error)` — `retry_number`
/// is the 1-based retry counter and `max_attempts` counts the initial call.
pub type OnAttemptFailed =
    Box<dyn Fn(RequestKind, u32, u32, Duration, &ProviderError) + Send + Sync>;

/// Retries `ProviderError::is_retryable()` failures with exponential backoff
/// ([`backoff_delay`]: `base_delay * 2^attempt`, saturating), up to
/// `max_retries` extra attempts.
pub struct RetryProvider<P> {
    inner: P,
    max_retries: u32,
    base_delay: Duration,
    on_attempt_failed: Option<OnAttemptFailed>,
}

impl<P> RetryProvider<P> {
    pub fn new(inner: P, max_retries: u32, base_delay: Duration) -> Self {
        Self {
            inner,
            max_retries,
            base_delay,
            on_attempt_failed: None,
        }
    }

    pub fn with_on_attempt_failed(
        mut self,
        callback: impl Fn(RequestKind, u32, u32, Duration, &ProviderError) + Send + Sync + 'static,
    ) -> Self {
        self.on_attempt_failed = Some(Box::new(callback));
        self
    }

    pub fn inner(&self) -> &P {
        &self.inner
    }
}

/// Backoff for one failed attempt: `base * 2^attempt`, saturating at both
/// steps. A large `--max-retries` (e.g. 40) would otherwise overflow
/// `2u32.pow(attempt)` — a debug panic, or a release wrap to a zero-delay
/// hot retry loop.
fn backoff_delay(base: Duration, attempt: u32) -> Duration {
    base.checked_mul(2u32.saturating_pow(attempt))
        .unwrap_or(Duration::MAX)
}

impl<P: Provider> RetryProvider<P> {
    async fn complete_request(
        &self,
        req: &CompletionRequest<'_>,
        kind: RequestKind,
    ) -> Result<Message, ProviderError> {
        let mut attempt: u32 = 0;
        loop {
            match self.inner.complete_with_kind(req, kind).await {
                Ok(message) => return Ok(message),
                Err(err) if err.is_retryable() && attempt < self.max_retries => {
                    let delay = backoff_delay(self.base_delay, attempt);
                    attempt += 1;
                    eprintln!(
                        "velites: transient provider error (attempt {attempt}/{}), retrying in {}ms: {err}",
                        self.max_retries + 1,
                        delay.as_millis(),
                    );
                    if let Some(callback) = &self.on_attempt_failed {
                        callback(kind, attempt, self.max_retries + 1, delay, &err);
                    }
                    tokio::time::sleep(delay).await;
                }
                Err(err) => return Err(err),
            }
        }
    }
}

impl<P: Provider> Provider for RetryProvider<P> {
    async fn complete(&self, req: &CompletionRequest<'_>) -> Result<Message, ProviderError> {
        self.complete_request(req, RequestKind::AgentTurn).await
    }

    async fn complete_with_kind(
        &self,
        req: &CompletionRequest<'_>,
        kind: RequestKind,
    ) -> Result<Message, ProviderError> {
        self.complete_request(req, kind).await
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicUsize, Ordering};

    use super::*;
    use crate::provider::stub::StubProvider;

    struct FlakyProvider {
        calls: AtomicUsize,
        fail_times: usize,
    }

    impl Provider for FlakyProvider {
        async fn complete(&self, req: &CompletionRequest<'_>) -> Result<Message, ProviderError> {
            let call = self.calls.fetch_add(1, Ordering::SeqCst);
            if call < self.fail_times {
                return Err(ProviderError::Transient("boom".into()));
            }
            let mut message = Message::bare(crate::events::Role::Assistant, Vec::new());
            message.model = Some(req.model.to_string());
            message.stop_reason = Some(crate::events::StopReason::Stop);
            Ok(message)
        }
    }

    fn request<'a>(model: &'a str) -> CompletionRequest<'a> {
        CompletionRequest {
            model,
            system: "",
            messages: &[],
            tools: &[],
            thinking: None,
        }
    }

    #[test]
    fn backoff_delay_saturates_instead_of_overflowing() {
        assert_eq!(
            backoff_delay(Duration::from_secs(1), 0),
            Duration::from_secs(1)
        );
        assert_eq!(
            backoff_delay(Duration::from_secs(1), 3),
            Duration::from_secs(8)
        );
        // 2^40 overflows u32: unsaturated this is a debug panic / a release
        // wrap to a zero-delay hot retry loop.
        let delay = backoff_delay(Duration::from_secs(1), 40);
        assert!(
            delay >= Duration::from_secs(1),
            "never a zero delay: {delay:?}"
        );
        // An absurd base saturates to Duration::MAX instead of wrapping.
        assert_eq!(
            backoff_delay(Duration::from_secs(u64::MAX), 1),
            Duration::MAX
        );
    }

    #[tokio::test]
    async fn recovers_after_transient_failures() {
        let provider = RetryProvider::new(
            FlakyProvider {
                calls: AtomicUsize::new(0),
                fail_times: 2,
            },
            3,
            Duration::from_millis(1),
        );
        let message = provider.complete(&request("m")).await.unwrap();
        assert_eq!(message.stop_reason, Some(crate::events::StopReason::Stop));
    }

    #[tokio::test]
    async fn callback_fires_per_failed_attempt_before_sleep() {
        use std::sync::{Arc, Mutex};

        type Seen = Arc<Mutex<Vec<(u32, u32, Duration, String)>>>;
        let seen: Seen = Arc::new(Mutex::new(Vec::new()));
        let recorder = Arc::clone(&seen);
        let provider = RetryProvider::new(
            FlakyProvider {
                calls: AtomicUsize::new(0),
                fail_times: 2,
            },
            3,
            Duration::from_millis(5),
        )
        .with_on_attempt_failed(move |_kind, attempt, max_attempts, delay, err| {
            recorder
                .lock()
                .unwrap()
                .push((attempt, max_attempts, delay, err.to_string()));
        });
        provider.complete(&request("m")).await.unwrap();

        let seen = seen.lock().unwrap();
        assert_eq!(seen.len(), 2);
        assert_eq!(seen[0].0, 1, "1-based retry counter");
        assert_eq!(seen[1].0, 2);
        assert_eq!(seen[0].1, 4, "max attempts = retries + initial call");
        assert_eq!(seen[0].2, Duration::from_millis(5));
        assert_eq!(seen[1].2, Duration::from_millis(10), "exponential backoff");
        assert!(seen[0].3.contains("boom"));
    }

    #[tokio::test]
    async fn gives_up_after_max_retries() {
        let flaky = FlakyProvider {
            calls: AtomicUsize::new(0),
            fail_times: usize::MAX,
        };
        let provider = RetryProvider::new(flaky, 2, Duration::from_millis(1));
        let err = provider.complete(&request("m")).await.unwrap_err();
        assert!(err.to_string().contains("boom"));
        // 1 initial attempt + 2 retries.
        assert_eq!(provider.inner.calls.load(Ordering::SeqCst), 3);
    }

    #[tokio::test]
    async fn deterministic_errors_are_not_retried() {
        struct AlwaysDeterministic;
        impl Provider for AlwaysDeterministic {
            async fn complete(
                &self,
                _req: &CompletionRequest<'_>,
            ) -> Result<Message, ProviderError> {
                Err(ProviderError::Call("HTTP 404: model not found".into()))
            }
        }
        let provider = RetryProvider::new(AlwaysDeterministic, 5, Duration::from_millis(1));
        let err = provider.complete(&request("m")).await.unwrap_err();
        assert!(err.to_string().contains("404"));
    }

    #[tokio::test]
    async fn passes_through_stub_success() {
        let dir = tempfile::tempdir().unwrap();
        let fixture = dir.path().join("fixture.json");
        std::fs::write(
            &fixture,
            r#"{"responses":[{"content":[{"type":"text","text":"ok"}]}]}"#,
        )
        .unwrap();
        let stub = StubProvider::from_fixture(&fixture).unwrap();
        let provider = RetryProvider::new(stub, 3, Duration::from_millis(1));
        let message = provider.complete(&request("m")).await.unwrap();
        assert_eq!(message.provider.as_deref(), Some("stub"));
    }
}
