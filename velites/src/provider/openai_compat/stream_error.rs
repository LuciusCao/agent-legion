//! Retry classification for OpenAI error objects carried inside HTTP 200 SSE.

use serde_json::Value;

use super::super::ProviderError;

/// SSE-only matrix: an OpenAI error object with a deterministic signal is
/// `Call`; every other OpenAI error object is `Transient`. Gateway code/msg
/// and malformed non-object errors stay `Call`. Non-streaming bodies and
/// HTTP non-2xx responses never use this classifier.
pub(super) fn classify_stream_error(chunk: &Value, detail: &str) -> ProviderError {
    let message = format!("stream error: {detail}");
    let gateway_error = chunk
        .get("code")
        .and_then(Value::as_i64)
        .is_some_and(|code| code != 0);
    let Some(error) = chunk.get("error").filter(|error| error.is_object()) else {
        return ProviderError::Call(message);
    };
    if gateway_error || stream_error_is_deterministic(error, detail) {
        ProviderError::Call(message)
    } else {
        ProviderError::Transient(message)
    }
}

fn stream_error_is_deterministic(error: &Value, detail: &str) -> bool {
    let structured = ["code", "type"].into_iter().any(|key| {
        error
            .get(key)
            .and_then(Value::as_str)
            .is_some_and(|signal| {
                let signal = signal.to_ascii_lowercase().replace('-', "_");
                matches!(
                    signal.as_str(),
                    "invalid_api_key"
                        | "authentication_error"
                        | "permission_denied"
                        | "insufficient_permissions"
                        | "invalid_request"
                        | "invalid_request_error"
                        | "model_not_found"
                        | "unknown_model"
                        | "context_length_exceeded"
                        | "context_window_exceeded"
                )
            })
    });
    let deterministic_http_code = error
        .get("code")
        .and_then(Value::as_i64)
        .is_some_and(|code| (400..500).contains(&code) && code != 429);
    structured || deterministic_http_code || deterministic_stream_error_text(detail)
}

fn deterministic_stream_error_text(detail: &str) -> bool {
    let detail = detail.to_ascii_lowercase();
    [
        "invalid api key",
        "incorrect api key",
        "authentication failed",
        "unauthorized",
        "permission denied",
        "invalid request",
        "bad request",
        "unknown model",
        "context length",
        "context window",
    ]
    .into_iter()
    .any(|phrase| detail.contains(phrase))
        || (detail.contains("model")
            && (detail.contains("not found") || detail.contains("does not exist")))
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn classify(chunk: &Value) -> ProviderError {
        let detail = chunk
            .get("error")
            .and_then(|error| error.get("message"))
            .and_then(Value::as_str)
            .unwrap_or("unknown error");
        classify_stream_error(chunk, detail)
    }

    #[test]
    fn generic_stream_errors_are_transient() {
        for chunk in [
            json!({"error": {"message": "upstream unavailable"}}),
            json!({"error": {
                "message": "mystery failure",
                "code": "upstream_failure",
                "type": "api_error"
            }}),
            json!({"error": {}}),
        ] {
            let err = classify(&chunk);
            assert!(err.is_retryable(), "expected transient for {chunk}: {err}");
        }
    }

    #[test]
    fn deterministic_stream_errors_stay_non_retryable() {
        for chunk in [
            json!({"error": {"message": "generic", "code": "invalid_api_key"}}),
            json!({"error": {"message": "generic", "type": "invalid_request_error"}}),
            json!({"error": {"message": "generic", "code": "model_not_found"}}),
            json!({"error": {"message": "generic", "code": "context_length_exceeded"}}),
            json!({"error": {"message": "Incorrect API key provided"}}),
            json!({"error": {"message": "Invalid request: bad messages"}}),
            json!({"error": {"message": "Model no-such-model not found"}}),
            json!({"error": {"message": "maximum context length exceeded"}}),
        ] {
            let err = classify(&chunk);
            assert!(!err.is_retryable(), "expected Call for {chunk}: {err}");
        }
    }
}
