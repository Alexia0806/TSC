from __future__ import annotations

from dataclasses import dataclass
from typing import Any


LANE_LENGTH_M = 100.0
AVG_VEHICLE_LENGTH_M = 5.0

CI_W_SAT = 0.4
CI_W_QUEUE = 0.3
CI_W_DELAY = 0.3
CI_QUEUE_NORM = 50.0
CI_DELAY_NORM = 60.0


@dataclass
class TlsEpisodeMetrics:
    average_saturation: float
    average_queue_length: float
    max_saturation: float
    max_queue_length: float
    mean_congestion_index: float

    def as_dict(self) -> dict[str, float]:
        return {
            "average_saturation": float(self.average_saturation),
            "average_queue_length": float(self.average_queue_length),
            "max_saturation": float(self.max_saturation),
            "max_queue_length": float(self.max_queue_length),
            "mean_congestion_index": float(self.mean_congestion_index),
        }


def _clip(value: float, hi: float) -> float:
    return min(max(value, 0.0), hi)


def compute_ci(average_saturation: float, average_queue_length: float, average_delay: float) -> float:
    sat_term = _clip(average_saturation, 1.0)
    queue_term = _clip(average_queue_length / CI_QUEUE_NORM, 1.0)
    delay_term = _clip(average_delay / CI_DELAY_NORM, 1.0)
    return CI_W_SAT * sat_term + CI_W_QUEUE * queue_term + CI_W_DELAY * delay_term


class TlsMetricsCollector:
    def __init__(self, *, window_seconds: int):
        self.window_seconds = max(1, int(window_seconds))

        self._total_steps = 0
        self._sum_avg_s = 0.0
        self._sum_avg_q = 0.0
        self._max_avg_s = 0.0
        self._max_avg_q = 0.0

        self._window_steps = 0
        self._window_sum_avg_s = 0.0
        self._window_sum_avg_q = 0.0
        self._window_sum_avg_delay = 0.0
        self._window_max_avg_s = 0.0
        self._window_max_avg_q = 0.0
        self._window_cis: list[float] = []

    def add_step(self, *, avg_saturation: float, avg_queue_m: float, avg_delay_s: float) -> None:
        avg_saturation = float(avg_saturation)
        avg_queue_m = float(avg_queue_m)
        avg_delay_s = float(avg_delay_s)

        self._total_steps += 1
        self._sum_avg_s += avg_saturation
        self._sum_avg_q += avg_queue_m
        self._max_avg_s = max(self._max_avg_s, avg_saturation)
        self._max_avg_q = max(self._max_avg_q, avg_queue_m)

        self._window_steps += 1
        self._window_sum_avg_s += avg_saturation
        self._window_sum_avg_q += avg_queue_m
        self._window_sum_avg_delay += avg_delay_s
        self._window_max_avg_s = max(self._window_max_avg_s, avg_saturation)
        self._window_max_avg_q = max(self._window_max_avg_q, avg_queue_m)

        if self._window_steps >= self.window_seconds:
            self._flush_window()

    def _flush_window(self) -> None:
        if self._window_steps <= 0:
            return
        avg_s = self._window_sum_avg_s / self._window_steps
        avg_q = self._window_sum_avg_q / self._window_steps
        avg_d = self._window_sum_avg_delay / self._window_steps
        self._window_cis.append(compute_ci(avg_s, avg_q, avg_d))

        self._window_steps = 0
        self._window_sum_avg_s = 0.0
        self._window_sum_avg_q = 0.0
        self._window_sum_avg_delay = 0.0
        self._window_max_avg_s = 0.0
        self._window_max_avg_q = 0.0

    def snapshot(self, *, include_partial_window: bool = True) -> TlsEpisodeMetrics:
        if self._total_steps <= 0:
            return TlsEpisodeMetrics(
                average_saturation=0.0,
                average_queue_length=0.0,
                max_saturation=0.0,
                max_queue_length=0.0,
                mean_congestion_index=0.0,
            )
        avg_s = self._sum_avg_s / self._total_steps
        avg_q = self._sum_avg_q / self._total_steps
        mean_ci = 0.0
        cis = list(self._window_cis)
        if include_partial_window and self._window_steps > 0:
            avg_win_s = self._window_sum_avg_s / self._window_steps
            avg_win_q = self._window_sum_avg_q / self._window_steps
            avg_win_d = self._window_sum_avg_delay / self._window_steps
            cis.append(compute_ci(avg_win_s, avg_win_q, avg_win_d))
        if cis:
            mean_ci = sum(cis) / len(cis)
        return TlsEpisodeMetrics(
            average_saturation=avg_s,
            average_queue_length=avg_q,
            max_saturation=self._max_avg_s,
            max_queue_length=self._max_avg_q,
            mean_congestion_index=mean_ci,
        )

    def finish(self) -> TlsEpisodeMetrics:
        self._flush_window()
        if self._total_steps <= 0:
            return TlsEpisodeMetrics(
                average_saturation=0.0,
                average_queue_length=0.0,
                max_saturation=0.0,
                max_queue_length=0.0,
                mean_congestion_index=0.0,
            )
        mean_ci = sum(self._window_cis) / len(self._window_cis) if self._window_cis else 0.0
        return TlsEpisodeMetrics(
            average_saturation=self._sum_avg_s / self._total_steps,
            average_queue_length=self._sum_avg_q / self._total_steps,
            max_saturation=self._max_avg_s,
            max_queue_length=self._max_avg_q,
            mean_congestion_index=mean_ci,
        )

    def debug_state(self) -> dict[str, Any]:
        return {
            "total_steps": self._total_steps,
            "window_steps": self._window_steps,
            "window_cis": len(self._window_cis),
        }
