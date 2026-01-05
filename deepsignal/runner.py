from __future__ import annotations

import csv
import json
import math
import os
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Iterable

from loguru import logger

from deepsignal.config import (
    ModelsConfig,
    ScenarioSpec,
    ScenariosConfig,
    load_models_config,
    load_scenarios_config,
    save_scenarios_config,
)
from deepsignal.controllers import (
    FixedTimeController,
    LLMControllerAdapter,
    LMStudioModel,
    MaxPressureController,
    PhaseDurationPromptController,
)
from deepsignal.control_logger import ControlMetricsLogger
from deepsignal.metrics import (
    AVG_VEHICLE_LENGTH_M,
    CI_DELAY_NORM,
    CI_QUEUE_NORM,
    CI_W_DELAY,
    CI_W_QUEUE,
    CI_W_SAT,
    LANE_LENGTH_M,
    SAT_FLOW_VPHPL,
    SAT_LOSS_TIME_S,
    SAT_X_CLIP,
    TlsEpisodeMetrics,
    compute_ci,
)
from deepsignal.net_utils import collect_tls_locations, export_tls_locations, resolve_net_path
from deepsignal.result_logger import EpisodeMetricsLogger
from deepsignal.session import SumoSession
from deepsignal.step_logger import StepMetricsLogger
from deepsignal.traffic_logger import TrafficStepLogger
from deepsignal.utils import ensure_dir, make_run_id, utc_now_iso


def _iter_seeds(seeds: str | Iterable[int]) -> list[int]:
    if isinstance(seeds, str):
        parts = [p.strip() for p in seeds.split(",") if p.strip()]
        return [int(p) for p in parts]
    return [int(s) for s in seeds]


def _model_label(model) -> str:  # noqa: ANN001
    if getattr(model, "provider", None) == "lmstudio":
        name = str(getattr(model, "name", "") or "").strip()
        model_id = str(getattr(model, "model_id", "") or "").strip()
        if name and model_id and name != model_id:
            return f"{name} ({model_id})"
        return model_id or name
    if getattr(model, "provider", None) == "baseline":
        name = str(getattr(model, "name", "") or "").strip()
        algo = str(getattr(model, "algo", "") or "").strip()
        if name and algo and name != algo:
            return f"{name} ({algo})"
        return name or algo
    return str(getattr(model, "name", "") or "").strip()


def _safe_component(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return "unknown"
    out = []
    for ch in value:
        if ch.isalnum() or ch in {"-", "_", "."}:
            out.append(ch)
        else:
            out.append("_")
    return "".join(out).strip("_") or "unknown"


def _print_tls_locations_summary(scenarios_payload: list[dict[str, Any]]) -> None:
    for scenario in scenarios_payload:
        scenario_id = scenario.get("scenario_id", "")
        net_path = scenario.get("net_path", "")
        print(f"[tls_locations] scenario={scenario_id} net={net_path}")
        for tls_id, entries in (scenario.get("tls_locations") or {}).items():
            if not entries:
                print(f"  - tls_id={tls_id} junction=NOT_FOUND")
                continue
            for entry in entries:
                junction_id = entry.get("junction_id", "")
                j_type = entry.get("type", "")
                x = entry.get("x")
                y = entry.get("y")
                inc_count = entry.get("inc_lanes_count", 0)
                print(f"  - tls_id={tls_id} junction={junction_id} type={j_type} x={x} y={y} incLanes={inc_count}")


def select_targets(
    *,
    scenarios_path: str | Path,
    scenario_ids: list[str] | None = None,
    seed: int = 0,
    overwrite: bool = False,
) -> None:
    cfg = load_scenarios_config(scenarios_path)
    root = Path(cfg.scenarios_root)
    scenario_filter = set(scenario_ids or [])

    for scenario in cfg.scenarios:
        if scenario_filter and scenario.id not in scenario_filter:
            continue
        if scenario.tls_targets and not overwrite:
            continue

        selection_seconds = int(scenario.warmup_seconds)
        scenario_for_start = ScenarioSpec(
            id=scenario.id,
            sumocfg=scenario.sumocfg,
            split=scenario.split,
            tls_targets=[],
            tls_others_policy=scenario.tls_others_policy,
            warmup_seconds=0,
            episode_seconds=scenario.episode_seconds,
            decision_interval=scenario.decision_interval,
            metric_window_seconds=scenario.metric_window_seconds,
            step_length=scenario.step_length,
        )
        data_root = Path(os.getenv("DEEPSIGNAL_RUNS_ROOT", str(Path(".sumo-data") / "runs"))).parent
        sumo_outputs_dir = ensure_dir(data_root / "tmp" / "select_targets" / scenario.id / str(seed))
        session = SumoSession(
            scenario=scenario_for_start,
            scenarios_root=root,
            seed=seed,
            gui=False,
            output_dir=sumo_outputs_dir,
        )
        try:
            session.start()
            tls_ids = list(session.conn.trafficlight.getIDList())
            if not tls_ids:
                logger.warning("no tls ids found for scenario {}", scenario.id)
                continue

            tls_lanes: dict[str, list[str]] = {}
            for tls_id in tls_ids:
                controlled = session.conn.trafficlight.getControlledLinks(tls_id)
                incoming: set[str] = set()
                for group in controlled:
                    for link in group:
                        if link and link[0]:
                            incoming.add(link[0])
                if not incoming:
                    continue
                tls_lanes[tls_id] = sorted(incoming)

            scores: dict[str, dict[str, float]] = {
                tls_id: {"s": 0.0, "q": 0.0, "d": 0.0, "t": 0.0} for tls_id in tls_lanes
            }

            selection_steps = max(1, int(math.ceil(selection_seconds / float(scenario.step_length or 1.0))))
            for _ in range(selection_steps):
                session.conn.simulationStep()
                try:
                    if int(session.conn.simulation.getMinExpectedNumber()) <= 0:
                        break
                except Exception:
                    pass
                for tls_id in scores:
                    lanes = tls_lanes.get(tls_id, [])
                    sats = []
                    queues = []
                    delays = []
                    for lane_id in lanes:
                        n = int(session.conn.lane.getLastStepVehicleNumber(lane_id))
                        h = int(session.conn.lane.getLastStepHaltingNumber(lane_id))
                        sats.append(min((n * AVG_VEHICLE_LENGTH_M) / LANE_LENGTH_M, 1.0))
                        queues.append(h * AVG_VEHICLE_LENGTH_M)
                        try:
                            delays.append(float(session.conn.lane.getLastStepMeanWaitingTime(lane_id)))
                        except Exception:
                            delays.append(0.0)
                    scores[tls_id]["s"] += sum(sats) / len(sats) if sats else 0.0
                    scores[tls_id]["q"] += sum(queues) / len(queues) if queues else 0.0
                    scores[tls_id]["d"] += sum(delays) / len(delays) if delays else 0.0
                    scores[tls_id]["t"] += 1.0

            ranked: list[tuple[float, str]] = []
            for tls_id, agg in scores.items():
                t = agg["t"] or 1.0
                avg_s = agg["s"] / t
                avg_q = agg["q"] / t
                avg_d = agg["d"] / t
                ranked.append((compute_ci(avg_s, avg_q, avg_d), tls_id))
            ranked.sort(reverse=True, key=lambda x: x[0])
            scenario.tls_targets = [tls for _, tls in ranked[:3]]
            logger.info("scenario {} selected tls_targets={}", scenario.id, scenario.tls_targets)
        finally:
            session.close()

    save_scenarios_config(scenarios_path, cfg)


@dataclass
class EpisodeControlStats:
    decisions: int = 0
    non_empty_decisions: int = 0
    llm_triggers: int = 0
    llm_timeouts: int = 0
    llm_think_time_s: float = 0.0
    parse_success: int = 0
    fallback_decisions: int = 0
    apply_attempts: int = 0
    apply_successes: int = 0
    effectiveness_attempts: int = 0
    effectiveness_successes: int = 0
    llm_apply_attempts: int = 0
    llm_apply_successes: int = 0
    llm_effectiveness_attempts: int = 0
    llm_effectiveness_successes: int = 0


def run_benchmark(
    *,
    scenarios_path: str | Path,
    models_path: str | Path,
    seeds: str | Iterable[int],
    run_id: str | None = None,
    runs_root: str | Path = ".sumo-data/runs",
    gui: bool = False,
    save_by_seed: bool = False,
) -> Path:
    scenario_cfg = load_scenarios_config(scenarios_path)
    model_cfg = load_models_config(models_path)
    seed_list = _iter_seeds(seeds)

    if run_id is None:
        run_id = make_run_id("benchmark")
    out_dir = ensure_dir(Path(runs_root) / run_id / "metrics")

    metrics_log_dir = str(os.getenv("DEEPSIGNAL_METRICS_LOG_DIR", "") or "").strip()
    if not metrics_log_dir:
        metrics_log_dir = str(Path(runs_root).parent / "logs")
    metrics_logger: EpisodeMetricsLogger | None = None
    if metrics_log_dir:
        try:
            metrics_logger = EpisodeMetricsLogger(ensure_dir(Path(metrics_log_dir)) / f"{run_id}.csv")
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to init metrics logger in {}: {}", metrics_log_dir, exc)
            metrics_logger = None

    enable_step_log = str(os.getenv("DEEPSIGNAL_STEP_LOG", "0") or "").strip().lower() in {"1", "true", "yes", "y"}

    control_logger: ControlMetricsLogger | None = None
    try:
        control_logger = ControlMetricsLogger(out_dir / "control_metrics.csv")
    except Exception as exc:  # noqa: BLE001
        logger.warning("failed to init control metrics logger in {}: {}", out_dir, exc)
        control_logger = None

    traffic_step_logger: TrafficStepLogger | None = None
    try:
        traffic_step_logger = TrafficStepLogger(out_dir / "traffic_step.csv")
    except Exception as exc:  # noqa: BLE001
        logger.warning("failed to init traffic step logger in {}: {}", out_dir, exc)
        traffic_step_logger = None

    manifest = _build_manifest(run_id, scenario_cfg, model_cfg, seed_list)
    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    scenario_by_id = scenario_cfg.by_id()
    results: dict[str, dict[str, dict[str, Any]]] = {}
    timing_rows: list[dict[str, Any]] = []

    scenarios_root = Path(scenario_cfg.scenarios_root)
    tls_location_payload: list[dict[str, Any]] = []
    for scenario in scenario_cfg.scenarios:
        if not scenario.tls_targets:
            continue
        sumocfg_path = (scenarios_root / scenario.sumocfg).resolve()
        try:
            net_path = resolve_net_path(sumocfg_path)
            tls_locations = collect_tls_locations(net_path, scenario.tls_targets)
            missing_tls = [tls_id for tls_id, entries in tls_locations.items() if not entries]
            if missing_tls:
                logger.warning("scenario {} missing tls junctions in {}: {}", scenario.id, net_path, missing_tls)
            error: str | None = None
        except Exception as exc:  # noqa: BLE001
            net_path = Path("")
            tls_locations = {str(tls_id): [] for tls_id in scenario.tls_targets}
            missing_tls = list(scenario.tls_targets)
            error = f"{type(exc).__name__}: {exc}"
            logger.warning("scenario {} failed to parse net for tls_locations: {}", scenario.id, error)
        tls_location_payload.append(
            {
                "scenario_id": scenario.id,
                "sumocfg": scenario.sumocfg,
                "net_path": str(net_path) if str(net_path) else "",
                "tls_targets": list(scenario.tls_targets),
                "tls_locations": tls_locations,
                **({"missing_tls": missing_tls} if missing_tls else {}),
                **({"error": error} if error else {}),
            }
        )
    if tls_location_payload:
        export_tls_locations(
            run_id=run_id,
            scenarios_root=scenarios_root,
            runs_root=Path(runs_root),
            scenarios=tls_location_payload,
        )
        _print_tls_locations_summary(tls_location_payload)

    total_episodes = len(model_cfg.models) * sum(len(s.tls_targets or []) for s in scenario_cfg.scenarios) * len(seed_list)
    completed_episodes = 0

    try:
        for model in model_cfg.models:
            model_label = _model_label(model)
            model_dir = _safe_component(model_label)
            model_results: dict[str, dict[str, Any]] = {}
            for scenario in scenario_cfg.scenarios:
                if not scenario.tls_targets:
                    raise ValueError(
                        f"scenario[{scenario.id}] tls_targets must be set before running benchmark; run select_targets first"
                    )

                by_seed: dict[str, dict[str, Any]] = {}
                for seed in seed_list:
                    seed_metrics: dict[str, Any] = {}
                    for tls_id in scenario.tls_targets:
                        step_logger = None
                        tls_dir = _safe_component(str(tls_id))
                        if enable_step_log:
                            log_dir = Path(runs_root) / run_id / "logs" / model_dir / scenario.id / tls_dir / str(seed)
                            log_path = log_dir / "step_metrics.csv"
                            step_logger = StepMetricsLogger(
                                log_path,
                                model_name=model_label,
                                scenario_id=scenario.id,
                                seed=seed,
                            )

                        scenario_one_tls = replace(scenario_by_id[scenario.id], tls_targets=[str(tls_id)])
                        sumo_outputs_dir = ensure_dir(
                            Path(runs_root)
                            / run_id
                            / "sumo-outputs"
                            / model_dir
                            / scenario.id
                            / tls_dir
                            / str(seed)
                        )
                        session = SumoSession(
                            scenario=scenario_one_tls,
                            scenarios_root=scenarios_root,
                            seed=seed,
                            gui=gui,
                            step_logger=step_logger,
                            traffic_logger=traffic_step_logger,
                            traffic_run_id=run_id,
                            traffic_model_name=model_label,
                            traffic_tls_id=str(tls_id),
                            output_dir=sumo_outputs_dir,
                        )
                        wall_start = time.monotonic()
                        episode_stats = EpisodeControlStats()
                        episode_completed = False
                        try:
                            session.start()
                            controller = _make_controller(model_cfg, model, fallback=FixedTimeController())
                            print(
                                f"[progress] {completed_episodes}/{total_episodes} episodes | "
                                f"model={model_label} scenario={scenario.id} tls={tls_id} seed={seed}"
                            )
                            done_count = completed_episodes

                            def _progress() -> None:
                                print(
                                    f"[progress] {done_count}/{total_episodes} episodes | "
                                    f"model={model_label} scenario={scenario.id} tls={tls_id} seed={seed} "
                                    f"episode={session.episode_elapsed_s:.0f}/{session.scenario.episode_seconds:.0f}s"
                                )

                            _run_episode(
                                session,
                                controller,
                                progress_cb=_progress,
                                stats=episode_stats,
                            )
                            episode_completed = True
                            tls_metrics = session.get_metrics()
                            for tls_metrics_id, metrics in tls_metrics.items():
                                seed_metrics[str(tls_metrics_id)] = metrics.as_dict()
                            if metrics_logger is not None:
                                try:
                                    metrics_logger.log_episode(
                                        run_id=run_id,
                                        model_name=model_label,
                                        scenario_id=scenario.id,
                                        seed=seed,
                                        tls_metrics=tls_metrics,
                                    )
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning("failed to write episode metrics log: {}", exc)

                            if control_logger is not None:
                                try:
                                    parse_success_rate = (
                                        float(episode_stats.parse_success) / float(episode_stats.llm_triggers)
                                        if episode_stats.llm_triggers > 0
                                        else 0.0
                                    )
                                    non_empty_action_rate = (
                                        float(episode_stats.non_empty_decisions) / float(episode_stats.decisions)
                                        if episode_stats.decisions > 0
                                        else 0.0
                                    )
                                    fallback_rate = (
                                        float(episode_stats.fallback_decisions) / float(episode_stats.decisions)
                                        if episode_stats.decisions > 0
                                        else 0.0
                                    )
                                    apply_success_rate = (
                                        float(episode_stats.apply_successes) / float(episode_stats.apply_attempts)
                                        if episode_stats.apply_attempts > 0
                                        else 0.0
                                    )
                                    effectiveness_rate = (
                                        float(episode_stats.effectiveness_successes)
                                        / float(episode_stats.effectiveness_attempts)
                                        if episode_stats.effectiveness_attempts > 0
                                        else 0.0
                                    )
                                    apply_success_rate_llm = (
                                        float(episode_stats.llm_apply_successes) / float(episode_stats.llm_apply_attempts)
                                        if episode_stats.llm_apply_attempts > 0
                                        else 0.0
                                    )
                                    effectiveness_rate_llm = (
                                        float(episode_stats.llm_effectiveness_successes)
                                        / float(episode_stats.llm_effectiveness_attempts)
                                        if episode_stats.llm_effectiveness_attempts > 0
                                        else 0.0
                                    )

                                    control_logger.log_episode(
                                        run_id=run_id,
                                        model_name=model_label,
                                        scenario_id=scenario.id,
                                        seed=seed,
                                        tls_id=str(tls_id),
                                        throughput_vps=float(session.episode_throughput_vps),
                                        mean_total_vehicle=float(session.episode_mean_running_vehicles),
                                        parse_success_rate=float(parse_success_rate),
                                        non_empty_action_rate=float(non_empty_action_rate),
                                        fallback_rate=float(fallback_rate),
                                        apply_success_rate=float(apply_success_rate),
                                        effectiveness_rate=float(effectiveness_rate),
                                        apply_success_rate_llm=float(apply_success_rate_llm),
                                        effectiveness_rate_llm=float(effectiveness_rate_llm),
                                        llm_triggers=int(episode_stats.llm_triggers),
                                        llm_timeouts=int(episode_stats.llm_timeouts),
                                        parse_success=int(episode_stats.parse_success),
                                        decisions=int(episode_stats.decisions),
                                        non_empty_decisions=int(episode_stats.non_empty_decisions),
                                        fallback_decisions=int(episode_stats.fallback_decisions),
                                        apply_attempts=int(episode_stats.apply_attempts),
                                        apply_successes=int(episode_stats.apply_successes),
                                        effectiveness_attempts=int(episode_stats.effectiveness_attempts),
                                        effectiveness_successes=int(episode_stats.effectiveness_successes),
                                        llm_apply_attempts=int(episode_stats.llm_apply_attempts),
                                        llm_apply_successes=int(episode_stats.llm_apply_successes),
                                        llm_effectiveness_attempts=int(episode_stats.llm_effectiveness_attempts),
                                        llm_effectiveness_successes=int(episode_stats.llm_effectiveness_successes),
                                        arrived_total=int(session.episode_arrived_total),
                                        departed_total=int(session.episode_departed_total),
                                        episode_elapsed_s=float(session.episode_elapsed_s),
                                    )
                                except Exception as exc:  # noqa: BLE001
                                    logger.warning("failed to write control metrics log: {}", exc)
                        finally:
                            session.close()
                            wall_s = time.monotonic() - wall_start
                            if episode_completed:
                                try:
                                    timing_rows.append(
                                        {
                                            "model": model_label,
                                            "scenario_id": scenario.id,
                                            "tls_id": str(tls_id),
                                            "seed": int(seed),
                                            "llm_think_time_s": float(episode_stats.llm_think_time_s),
                                            "wall_time_s": float(wall_s),
                                        }
                                    )
                                except Exception:
                                    pass
                        completed_episodes += 1

                    by_seed[str(seed)] = seed_metrics

                aggregated = _aggregate_tls_metrics(by_seed)
                if save_by_seed:
                    aggregated["by_seed"] = by_seed
                model_results[scenario.id] = aggregated
            results[model_label] = model_results
    finally:
        if metrics_logger is not None:
            try:
                metrics_logger.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("failed to close metrics logger: {}", exc)
        if control_logger is not None:
            try:
                control_logger.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("failed to close control metrics logger: {}", exc)
        if traffic_step_logger is not None:
            try:
                traffic_step_logger.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("failed to close traffic step logger: {}", exc)

    (out_dir / "scenario_tls_metrics.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    _write_model_comparison(out_dir, results, model_cfg)

    if timing_rows:
        timing_csv_path = out_dir / "timing.csv"
        try:
            with timing_csv_path.open("w", newline="", encoding="utf-8") as fp:
                writer = csv.writer(fp)
                writer.writerow(["run_id", "model", "scenario_id", "tls_id", "seed", "llm_think_time_s", "wall_time_s"])
                for row in timing_rows:
                    writer.writerow(
                        [
                            str(run_id),
                            str(row.get("model", "")),
                            str(row.get("scenario_id", "")),
                            str(row.get("tls_id", "")),
                            int(row.get("seed", 0) or 0),
                            float(row.get("llm_think_time_s", 0.0) or 0.0),
                            float(row.get("wall_time_s", 0.0) or 0.0),
                        ]
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to write timing.csv in {}: {}", out_dir, exc)

        timing_md_path = out_dir / "timing.md"
        try:
            lines = [
                "[timing] per-episode durations (this run only)",
                "| model | scenario | tls | seed | llm_think_s | wall_s |",
                "|---|---|---|---:|---:|---:|",
            ]
            for row in timing_rows:
                lines.append(
                    f"| {row.get('model','')} | {row.get('scenario_id','')} | {row.get('tls_id','')} | "
                    f"{int(row.get('seed', 0))} | {float(row.get('llm_think_time_s', 0.0)):.3f} | "
                    f"{float(row.get('wall_time_s', 0.0)):.3f} |"
                )
            timing_md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to write timing.md in {}: {}", out_dir, exc)

        print("\n[timing] per-episode durations (this run only)")
        print("| model | scenario | tls | seed | llm_think_s | wall_s |")
        print("|---|---|---|---:|---:|---:|")
        for row in timing_rows:
            try:
                print(
                    f"| {row.get('model','')} | {row.get('scenario_id','')} | {row.get('tls_id','')} | "
                    f"{int(row.get('seed', 0))} | {float(row.get('llm_think_time_s', 0.0)):.3f} | "
                    f"{float(row.get('wall_time_s', 0.0)):.3f} |"
                )
            except Exception:
                continue
    return out_dir


def _make_controller(model_cfg: ModelsConfig, model, *, fallback):  # noqa: ANN001
    if model.provider == "baseline":
        if model.algo == "max_pressure":
            return MaxPressureController()
        raise ValueError(f"unknown baseline algo: {model.algo}")
    if model.provider == "lmstudio":
        params = model.params or {}
        prompt_style = str(params.get("prompt_style") or "").strip().lower()
        lm_model = LMStudioModel(
            base_url=model_cfg.lmstudio.base_url,
            model_id=model.model_id,
            temperature=float(params.get("temperature", 0.0)),
            max_tokens=int(params.get("max_tokens", 256)),
            timeout_s=float(params.get("timeout_s", 180.0)),
        )
        if prompt_style in {"cn_phase_duration_v1", "phase_duration_cn"}:
            return PhaseDurationPromptController(lm_model, fallback=fallback)
        return LLMControllerAdapter(lm_model, fallback=fallback)
    return fallback


def _run_episode(
    session: SumoSession,
    controller,
    *,
    progress_cb=None,
    stats: EpisodeControlStats | None = None,
) -> None:  # noqa: ANN001
    while True:
        action = controller.decide(session)
        if stats is not None:
            stats.decisions += 1

        meta = action.get("decision_meta") if isinstance(action, dict) else None
        parse_success = 0
        if isinstance(meta, dict) and stats is not None:
            try:
                stats.llm_triggers += int(meta.get("llm_triggers") or 0)
            except Exception:
                pass
            try:
                stats.llm_timeouts += int(meta.get("llm_timeouts") or 0)
            except Exception:
                pass
            try:
                stats.llm_think_time_s += float(meta.get("llm_think_time_s") or 0.0)
            except Exception:
                pass
            try:
                parse_success = int(meta.get("parse_success") or 0)
                stats.parse_success += parse_success
            except Exception:
                pass

        actions = action.get("actions") if isinstance(action, dict) else None
        has_actions = isinstance(actions, list) and len(actions) > 0
        fallback_used = bool((meta or {}).get("fallback_used")) if isinstance(meta, dict) else False
        llm_only_actions = has_actions and parse_success > 0 and not fallback_used
        if stats is not None:
            if has_actions:
                stats.non_empty_decisions += 1
            if fallback_used:
                stats.fallback_decisions += 1

        if has_actions:
            if stats is not None:
                stats.apply_attempts += 1
                if llm_only_actions:
                    stats.llm_apply_attempts += 1
            pre_state: dict[str, dict[str, float | int | None]] = {}
            for raw in actions:
                if not isinstance(raw, dict):
                    continue
                tls_id = str(raw.get("tls_id") or "").strip()
                if not tls_id:
                    continue
                if tls_id in pre_state:
                    continue
                info: dict[str, float | int | None] = {"phase": None, "remaining": None}
                try:
                    info["phase"] = int(session.conn.trafficlight.getPhase(tls_id))
                except Exception:
                    pass
                try:
                    now = float(session.conn.simulation.getTime())
                    info["remaining"] = float(session.conn.trafficlight.getNextSwitch(tls_id) - now)
                except Exception:
                    pass
                pre_state[tls_id] = info
            try:
                session.apply_action(action)
                if stats is not None:
                    stats.apply_successes += 1
                    if llm_only_actions:
                        stats.llm_apply_successes += 1
                    for raw in actions:
                        if not isinstance(raw, dict):
                            continue
                        action_type = str(raw.get("action_type") or "")
                        tls_id = str(raw.get("tls_id") or "").strip()
                        if not tls_id:
                            continue
                        if action_type == "phase_select":
                            try:
                                expected_phase = int(raw.get("phase_id"))
                            except Exception:
                                continue
                            stats.effectiveness_attempts += 1
                            if llm_only_actions:
                                stats.llm_effectiveness_attempts += 1
                            try:
                                current_phase = int(session.conn.trafficlight.getPhase(tls_id))
                                if current_phase == expected_phase:
                                    stats.effectiveness_successes += 1
                                    if llm_only_actions:
                                        stats.llm_effectiveness_successes += 1
                            except Exception:
                                pass
                        elif action_type == "phase_extend":
                            try:
                                extend_s = float(raw.get("extend_s") or 0.0)
                            except Exception:
                                continue
                            if extend_s <= 0:
                                continue
                            remaining_before = pre_state.get(tls_id, {}).get("remaining")
                            if remaining_before is None:
                                continue
                            try:
                                remaining_before = float(remaining_before)
                            except Exception:
                                continue
                            stats.effectiveness_attempts += 1
                            if llm_only_actions:
                                stats.llm_effectiveness_attempts += 1
                            try:
                                now = float(session.conn.simulation.getTime())
                                remaining_after = float(session.conn.trafficlight.getNextSwitch(tls_id) - now)
                                if remaining_after + 1e-6 >= remaining_before + extend_s:
                                    stats.effectiveness_successes += 1
                                    if llm_only_actions:
                                        stats.llm_effectiveness_successes += 1
                            except Exception:
                                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("apply_action failed, skipping action: {}", exc)
        state = session.step(int(session.scenario.decision_interval))
        if progress_cb is not None:
            try:
                progress_cb()
            except Exception as exc:  # noqa: BLE001
                logger.warning("progress callback failed: {}", exc)
        if state.done:
            return


def _aggregate_tls_metrics(by_seed: dict[str, dict[str, Any]]) -> dict[str, Any]:
    per_tls: dict[str, list[dict[str, float]]] = {}
    for seed_metrics in by_seed.values():
        for tls_id, m in seed_metrics.items():
            per_tls.setdefault(tls_id, []).append(m)

    out: dict[str, Any] = {}
    for tls_id, metrics_list in per_tls.items():
        if not metrics_list:
            continue
        fields = ["average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"]
        agg = {}
        for f in fields:
            agg[f] = sum(float(m.get(f, 0.0)) for m in metrics_list) / len(metrics_list)
        out[tls_id] = agg
    return out


def _build_manifest(run_id: str, scenario_cfg: ScenariosConfig, model_cfg: ModelsConfig, seeds: list[int]) -> dict[str, Any]:
    models = []
    for m in model_cfg.models:
        d = asdict(m)
        if m.provider == "lmstudio":
            d["base_url"] = model_cfg.lmstudio.base_url
        models.append(d)
    return {
        "run_id": run_id,
        "generated_at": utc_now_iso(),
        "scenarios_root": scenario_cfg.scenarios_root,
        "seeds": seeds,
        "metrics": {
            "lane_length_m": LANE_LENGTH_M,
            "avg_vehicle_length_m": AVG_VEHICLE_LENGTH_M,
            "ci": {
                "w_saturation": CI_W_SAT,
                "w_queue": CI_W_QUEUE,
                "w_delay": CI_W_DELAY,
                "queue_norm": CI_QUEUE_NORM,
                "delay_norm": CI_DELAY_NORM,
            },
            "saturation": {
                "flow_vphpl": SAT_FLOW_VPHPL,
                "loss_time_s": SAT_LOSS_TIME_S,
                "x_clip": SAT_X_CLIP,
            },
        },
        "models": models,
        "scenarios": [asdict(s) for s in scenario_cfg.scenarios],
    }


def _write_model_comparison(out_dir: Path, results: dict[str, dict[str, dict[str, Any]]], model_cfg: ModelsConfig) -> None:
    tls_weights: dict[str, dict[str, float]] = {}
    meta_path = out_dir.parent / "metadata" / "tls_locations.json"
    if meta_path.exists():
        try:
            payload = json.loads(meta_path.read_text(encoding="utf-8")) or {}
            for scenario in payload.get("scenarios") or []:
                scenario_id = str((scenario or {}).get("scenario_id") or "").strip()
                if not scenario_id:
                    continue
                tls_locations = (scenario or {}).get("tls_locations") or {}
                if not isinstance(tls_locations, dict):
                    continue
                for tls_id, entries in tls_locations.items():
                    weight = 0.0
                    if isinstance(entries, list):
                        for entry in entries:
                            if not isinstance(entry, dict):
                                continue
                            try:
                                weight += float(entry.get("inc_lanes_count") or 0.0)
                            except Exception:  # noqa: BLE001
                                continue
                    if weight <= 0:
                        weight = 1.0
                    tls_weights.setdefault(scenario_id, {})[str(tls_id)] = float(weight)
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to load tls_locations weights from {}: {}", meta_path, exc)
            tls_weights = {}

    highlight_models = {_model_label(m) for m in model_cfg.models if getattr(m, "highlight", False)}
    fields = ["average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"]
    summary: list[tuple[float, str, dict[str, float]]] = []
    summary_weighted: list[tuple[float, str, dict[str, float]]] = []
    for model_name, scenarios in results.items():
        n = 0
        sums = {f: 0.0 for f in fields}
        sum_w = 0.0
        sums_w = {f: 0.0 for f in fields}
        for scenario_id, scenario in scenarios.items():
            if not isinstance(scenario, dict):
                continue
            for tls_id, metrics in scenario.items():
                if tls_id == "by_seed":
                    continue
                if not isinstance(metrics, dict):
                    continue
                for f in fields:
                    sums[f] += float(metrics.get(f, 0.0))
                n += 1

                weight = float(tls_weights.get(str(scenario_id), {}).get(str(tls_id), 1.0))
                if weight <= 0:
                    weight = 1.0
                for f in fields:
                    sums_w[f] += float(metrics.get(f, 0.0)) * weight
                sum_w += weight

        if n <= 0:
            continue
        agg = {f: sums[f] / n for f in fields}
        summary.append((agg["mean_congestion_index"], model_name, agg))
        if sum_w > 0:
            agg_w = {f: sums_w[f] / sum_w for f in fields}
            summary_weighted.append((agg_w["mean_congestion_index"], model_name, agg_w))

    summary.sort(key=lambda x: x[0])
    summary_weighted.sort(key=lambda x: x[0])

    md_lines = ["| model | avg_saturation | avg_queue | max_saturation | max_queue | mean_CI |", "|---|---:|---:|---:|---:|---:|"]
    for _, model_name, agg in summary:
        display_name = f"**{model_name}**" if model_name in highlight_models else model_name
        md_lines.append(
            f"| {display_name} | {agg['average_saturation']:.4f} | {agg['average_queue_length']:.4f} | "
            f"{agg['max_saturation']:.4f} | {agg['max_queue_length']:.4f} | {agg['mean_congestion_index']:.4f} |"
        )
    (out_dir / "model_comparison.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    with (out_dir / "model_comparison.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["model", "average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"])
        for _, model_name, agg in summary:
            writer.writerow([model_name] + [f"{agg[k]:.4f}" for k in ["average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"]])

    if summary_weighted:
        md_lines = [
            "<!-- Weighted by inc_lanes_count from metadata/tls_locations.json -->",
            "| model | avg_saturation | avg_queue | max_saturation | max_queue | mean_CI |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for _, model_name, agg in summary_weighted:
            display_name = f"**{model_name}**" if model_name in highlight_models else model_name
            md_lines.append(
                f"| {display_name} | {agg['average_saturation']:.4f} | {agg['average_queue_length']:.4f} | "
                f"{agg['max_saturation']:.4f} | {agg['max_queue_length']:.4f} | {agg['mean_congestion_index']:.4f} |"
            )
        (out_dir / "model_comparison_weighted.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        with (out_dir / "model_comparison_weighted.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["model", "average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"])
            for _, model_name, agg in summary_weighted:
                writer.writerow(
                    [model_name]
                    + [
                        f"{agg[k]:.4f}"
                        for k in ["average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"]
                    ]
                )
