from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path


class ControlMetricsLogger:
    def __init__(self, path: str | Path, *, flush_every: int = 1) -> None:
        self.path = Path(path)
        self.flush_every = max(1, int(flush_every))
        self._rows_since_flush = 0

        self.path.parent.mkdir(parents=True, exist_ok=True)
        file_exists = self.path.exists()
        self._fp = self.path.open("a", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fp)
        if not file_exists:
            self._writer.writerow(
                [
                    "timestamp_utc",
                    "run_id",
                    "model",
                    "scenario_id",
                    "seed",
                    "tls_id",
                    "throughput_vps",
                    "mean_total_vehicle",
                    "att_s",
                    "att_n",
                    "format_success_rate",
                    "parse_success_rate",
                    "non_empty_action_rate",
                    "fallback_rate",
                    "apply_success_rate",
                    "effectiveness_rate",
                    "apply_success_rate_llm",
                    "effectiveness_rate_llm",
                    "llm_triggers",
                    "llm_timeouts",
                    "format_success",
                    "parse_success",
                    "decisions",
                    "non_empty_decisions",
                    "fallback_decisions",
                    "apply_attempts",
                    "apply_successes",
                    "effectiveness_attempts",
                    "effectiveness_successes",
                    "llm_apply_attempts",
                    "llm_apply_successes",
                    "llm_effectiveness_attempts",
                    "llm_effectiveness_successes",
                    "arrived_total",
                    "departed_total",
                    "episode_elapsed_s",
                ]
            )

    def log_episode(
        self,
        *,
        run_id: str,
        model_name: str,
        scenario_id: str,
        seed: int,
        tls_id: str,
        throughput_vps: float,
        mean_total_vehicle: float,
        att_s: float,
        att_n: int,
        format_success_rate: float,
        parse_success_rate: float,
        non_empty_action_rate: float,
        fallback_rate: float,
        apply_success_rate: float,
        effectiveness_rate: float,
        apply_success_rate_llm: float,
        effectiveness_rate_llm: float,
        llm_triggers: int,
        llm_timeouts: int,
        format_success: int,
        parse_success: int,
        decisions: int,
        non_empty_decisions: int,
        fallback_decisions: int,
        apply_attempts: int,
        apply_successes: int,
        effectiveness_attempts: int,
        effectiveness_successes: int,
        llm_apply_attempts: int,
        llm_apply_successes: int,
        llm_effectiveness_attempts: int,
        llm_effectiveness_successes: int,
        arrived_total: int,
        departed_total: int,
        episode_elapsed_s: float,
    ) -> None:
        ts = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
        self._writer.writerow(
            [
                ts,
                str(run_id),
                str(model_name),
                str(scenario_id),
                int(seed),
                str(tls_id),
                float(throughput_vps),
                float(mean_total_vehicle),
                float(att_s),
                int(att_n),
                float(format_success_rate),
                float(parse_success_rate),
                float(non_empty_action_rate),
                float(fallback_rate),
                float(apply_success_rate),
                float(effectiveness_rate),
                float(apply_success_rate_llm),
                float(effectiveness_rate_llm),
                int(llm_triggers),
                int(llm_timeouts),
                int(format_success),
                int(parse_success),
                int(decisions),
                int(non_empty_decisions),
                int(fallback_decisions),
                int(apply_attempts),
                int(apply_successes),
                int(effectiveness_attempts),
                int(effectiveness_successes),
                int(llm_apply_attempts),
                int(llm_apply_successes),
                int(llm_effectiveness_attempts),
                int(llm_effectiveness_successes),
                int(arrived_total),
                int(departed_total),
                float(episode_elapsed_s),
            ]
        )
        self._rows_since_flush += 1
        if self._rows_since_flush >= self.flush_every:
            self._fp.flush()
            self._rows_since_flush = 0

    def close(self) -> None:
        try:
            self._fp.flush()
        finally:
            self._fp.close()
