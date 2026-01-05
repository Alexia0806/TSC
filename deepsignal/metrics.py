from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any


LANE_LENGTH_M = 100.0
AVG_VEHICLE_LENGTH_M = 5.0

CI_W_SAT = 0.4
CI_W_QUEUE = 0.3
CI_W_DELAY = 0.3
CI_QUEUE_NORM = 50.0
CI_DELAY_NORM = 60.0

# Saturation (degree of saturation) parameters.
# - Uses lane-level arrivals and effective green time to estimate X = v / (s * g/C).
# - v is derived from arrivals in the window; s is a per-lane saturation flow (veh/h/ln).
# - By default, loss time is 0s (method B allows it to be configured).
SAT_FLOW_VPHPL = float(os.getenv("DEEPSIGNAL_SAT_FLOW_VPHPL", "1800") or 1800.0)
SAT_LOSS_TIME_S = float(os.getenv("DEEPSIGNAL_SAT_LOSS_TIME_S", "0") or 0.0)
SAT_X_CLIP = float(os.getenv("DEEPSIGNAL_SAT_X_CLIP", "2.0") or 2.0)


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
    def __init__(self, *, window_seconds: int, step_length_s: float = 1.0, sat_lane_ids: list[str] | None = None):
        self.window_seconds = max(1, int(window_seconds))
        self.step_length_s = float(step_length_s) if step_length_s else 1.0
        self.sat_lane_ids = [str(x).strip() for x in (sat_lane_ids or []) if str(x).strip()]

        self._total_steps = 0
        self._sum_avg_q = 0.0
        self._max_avg_q = 0.0

        self._window_steps = 0
        self._window_sum_avg_q = 0.0
        self._window_sum_avg_delay = 0.0
        self._window_max_avg_q = 0.0
        self._window_cis: list[float] = []

        self._sat_weighted_sum = 0.0
        self._sat_weight_s = 0.0
        self._sat_max = 0.0

        self._sat_window_arrivals: dict[str, int] = {lane: 0 for lane in self.sat_lane_ids}
        self._sat_window_green_s: dict[str, float] = {lane: 0.0 for lane in self.sat_lane_ids}
        self._sat_window_green_starts: dict[str, int] = {lane: 0 for lane in self.sat_lane_ids}
        self._sat_window_is_green: dict[str, bool] = {lane: False for lane in self.sat_lane_ids}

    def add_step(
        self,
        *,
        avg_queue_m: float,
        avg_delay_s: float,
        entered_by_lane: dict[str, int] | None = None,
        green_lanes: set[str] | None = None,
    ) -> None:
        avg_queue_m = float(avg_queue_m)
        avg_delay_s = float(avg_delay_s)
        entered_by_lane = entered_by_lane or {}
        green_lanes = green_lanes or set()

        self._total_steps += 1
        self._sum_avg_q += avg_queue_m
        self._max_avg_q = max(self._max_avg_q, avg_queue_m)

        self._window_steps += 1
        self._window_sum_avg_q += avg_queue_m
        self._window_sum_avg_delay += avg_delay_s
        self._window_max_avg_q = max(self._window_max_avg_q, avg_queue_m)

        if self.sat_lane_ids:
            for lane_id in self.sat_lane_ids:
                entered = int(entered_by_lane.get(lane_id, 0) or 0)
                if entered:
                    self._sat_window_arrivals[lane_id] = int(self._sat_window_arrivals.get(lane_id, 0)) + entered

                is_green = lane_id in green_lanes
                if is_green:
                    self._sat_window_green_s[lane_id] = float(self._sat_window_green_s.get(lane_id, 0.0)) + float(
                        self.step_length_s
                    )

                prev_green = bool(self._sat_window_is_green.get(lane_id, False))
                if is_green and not prev_green:
                    self._sat_window_green_starts[lane_id] = int(self._sat_window_green_starts.get(lane_id, 0)) + 1
                self._sat_window_is_green[lane_id] = bool(is_green)

        if self._window_steps >= self.window_seconds:
            self._flush_window()

    def _compute_window_saturation(self) -> tuple[float, float, int, float]:
        if not self.sat_lane_ids:
            return 0.0, 0.0, 0, 0.0

        arrived_by_lane = self._sat_window_arrivals
        green_s_by_lane = self._sat_window_green_s
        starts_by_lane = self._sat_window_green_starts

        total_arrivals = sum(int(arrived_by_lane.get(lane, 0) or 0) for lane in self.sat_lane_ids)
        cycle_target_s = float(self.window_seconds) * float(self.step_length_s)
        green_ratio_sum = 0.0
        if cycle_target_s > 0:
            for lane_id in self.sat_lane_ids:
                green_s = float(green_s_by_lane.get(lane_id, 0.0) or 0.0)
                starts = int(starts_by_lane.get(lane_id, 0) or 0)
                effective_green_s = max(0.0, green_s - float(SAT_LOSS_TIME_S) * float(starts))
                green_ratio_sum += effective_green_s / cycle_target_s
        green_ratio_mean = green_ratio_sum / float(len(self.sat_lane_ids)) if self.sat_lane_ids else 0.0

        if total_arrivals <= 0:
            return 0.0, 0.0, 0, float(green_ratio_mean)

        x_weighted = 0.0
        x_max_lane = 0.0
        for lane_id in self.sat_lane_ids:
            arrivals = int(arrived_by_lane.get(lane_id, 0) or 0)
            if arrivals <= 0:
                continue

            green_s = float(green_s_by_lane.get(lane_id, 0.0) or 0.0)
            starts = int(starts_by_lane.get(lane_id, 0) or 0)
            effective_green_s = max(0.0, green_s - float(SAT_LOSS_TIME_S) * float(starts))

            if effective_green_s <= 0:
                x_lane = float(SAT_X_CLIP) if SAT_X_CLIP > 0 else 0.0
            else:
                sat_flow = float(SAT_FLOW_VPHPL) if SAT_FLOW_VPHPL > 0 else 1800.0
                x_lane = (float(arrivals) * 3600.0) / (sat_flow * effective_green_s)

            if SAT_X_CLIP > 0:
                x_lane = min(x_lane, float(SAT_X_CLIP))
            x_max_lane = max(x_max_lane, x_lane)

            w = float(arrivals) / float(total_arrivals)
            x_weighted += w * x_lane

        return float(x_weighted), float(x_max_lane), int(total_arrivals), float(green_ratio_mean)

    def _flush_window(self) -> None:
        if self._window_steps <= 0:
            return
        avg_q = self._window_sum_avg_q / self._window_steps
        avg_d = self._window_sum_avg_delay / self._window_steps
        sat_x, _, _, _ = self._compute_window_saturation()
        self._window_cis.append(compute_ci(sat_x, avg_q, avg_d))
        window_duration_s = float(self._window_steps) * float(self.step_length_s)
        if window_duration_s > 0:
            self._sat_weighted_sum += sat_x * window_duration_s
            self._sat_weight_s += window_duration_s
            self._sat_max = max(self._sat_max, sat_x)

        self._window_steps = 0
        self._window_sum_avg_q = 0.0
        self._window_sum_avg_delay = 0.0
        self._window_max_avg_q = 0.0
        for lane_id in self.sat_lane_ids:
            self._sat_window_arrivals[lane_id] = 0
            self._sat_window_green_s[lane_id] = 0.0
            self._sat_window_green_starts[lane_id] = 0
            self._sat_window_is_green[lane_id] = False

    def snapshot(self, *, include_partial_window: bool = True) -> TlsEpisodeMetrics:
        if self._total_steps <= 0:
            return TlsEpisodeMetrics(
                average_saturation=0.0,
                average_queue_length=0.0,
                max_saturation=0.0,
                max_queue_length=0.0,
                mean_congestion_index=0.0,
            )
        avg_q = self._sum_avg_q / self._total_steps
        cis = list(self._window_cis)
        sat_weighted_sum = float(self._sat_weighted_sum)
        sat_weight_s = float(self._sat_weight_s)
        max_sat = float(self._sat_max)
        if include_partial_window and self._window_steps > 0:
            avg_win_q = self._window_sum_avg_q / self._window_steps
            avg_win_d = self._window_sum_avg_delay / self._window_steps
            sat_x, _, _, _ = self._compute_window_saturation()
            cis.append(compute_ci(sat_x, avg_win_q, avg_win_d))

            window_duration_s = float(self._window_steps) * float(self.step_length_s)
            if window_duration_s > 0:
                sat_weighted_sum += sat_x * window_duration_s
                sat_weight_s += window_duration_s
                max_sat = max(max_sat, sat_x)

        average_saturation = sat_weighted_sum / sat_weight_s if sat_weight_s > 0 else 0.0
        mean_ci = sum(cis) / len(cis) if cis else 0.0
        return TlsEpisodeMetrics(
            average_saturation=float(average_saturation),
            average_queue_length=avg_q,
            max_saturation=float(max_sat),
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
        average_saturation = self._sat_weighted_sum / self._sat_weight_s if self._sat_weight_s > 0 else 0.0
        return TlsEpisodeMetrics(
            average_saturation=float(average_saturation),
            average_queue_length=self._sum_avg_q / self._total_steps,
            max_saturation=float(self._sat_max),
            max_queue_length=self._max_avg_q,
            mean_congestion_index=mean_ci,
        )

    def saturation_snapshot(self) -> dict[str, float]:
        cycle_target_s = float(self.window_seconds) * float(self.step_length_s)
        cycle_elapsed_s = float(self._window_steps) * float(self.step_length_s)
        sat_x, sat_x_max_lane, arrivals_total, green_ratio_mean = self._compute_window_saturation()
        flow_vph = (float(arrivals_total) * 3600.0 / cycle_target_s) if cycle_target_s > 0 else 0.0
        return {
            "sat_cycle_target_s": float(cycle_target_s),
            "sat_cycle_elapsed_s": float(cycle_elapsed_s),
            "sat_arrived_total": float(arrivals_total),
            "sat_flow_vph": float(flow_vph),
            "sat_green_ratio_mean": float(green_ratio_mean),
            "sat_x_int": float(sat_x),
            "sat_x_max_lane": float(sat_x_max_lane),
        }

    def debug_state(self) -> dict[str, Any]:
        return {
            "total_steps": self._total_steps,
            "window_steps": self._window_steps,
            "window_cis": len(self._window_cis),
        }
