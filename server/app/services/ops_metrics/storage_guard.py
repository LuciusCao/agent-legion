"""Host watermark classification shared by ops observation and claim admission."""

from __future__ import annotations

from dataclasses import dataclass

from server.app.configuration.storage_metrics import StorageMetricsConfig


@dataclass(frozen=True)
class GuardDecision:
    state: str
    alerts: list[dict[str, str]]
    resumed: bool = False
    identity_degraded: bool = False


class StorageGuard:
    def __init__(self, config: StorageMetricsConfig) -> None:
        self._config = config
        self._watermark_state = "normal"

    def require_resume(self) -> None:
        self._watermark_state = "hard"

    def classify(
        self,
        *,
        available_bytes: int | None,
        applicable: bool,
        recognized: bool,
        collector_up: bool | None,
        stale: bool,
    ) -> GuardDecision:
        if not applicable:
            self._watermark_state = "normal"
            return GuardDecision("not_applicable", [])
        if not recognized:
            return GuardDecision(
                "unknown",
                [{"kind": "host_deployment_unrecognized", "severity": "info"}],
            )
        if not collector_up:
            return GuardDecision(
                "unavailable",
                [{"kind": "host_collector_unavailable", "severity": "warning"}],
            )
        if stale:
            return GuardDecision(
                "stale",
                [{"kind": "host_collector_stale", "severity": "warning"}],
            )
        if available_bytes is None:
            return GuardDecision(
                "unavailable",
                [{"kind": "host_collector_unavailable", "severity": "warning"}],
            )
        if not self._config.thresholds_configured:
            self._watermark_state = "normal"
            return GuardDecision("normal", [])

        previous = self._watermark_state
        warning = self._config.warning_available_bytes
        hard = self._config.hard_available_bytes
        resume = self._config.resume_available_bytes
        assert warning is not None and hard is not None and resume is not None
        if available_bytes <= hard or (previous == "hard" and available_bytes < resume):
            current = "hard"
        elif available_bytes <= warning:
            current = "warning"
        else:
            current = "normal"
        self._watermark_state = current
        alerts = []
        if current in {"warning", "hard"}:
            alerts.append(
                {
                    "kind": "host_filesystem_low",
                    "severity": "critical" if current == "hard" else "warning",
                }
            )
        return GuardDecision(current, alerts, resumed=previous == "hard" and current != "hard")
