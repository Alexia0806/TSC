from __future__ import annotations

import csv
import json
import math
import os
from dataclasses import asdict, replace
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
from deepsignal.controllers import LLMControllerAdapter, LMStudioModel, MaxPressureController, PhaseDurationPromptController
from deepsignal.metrics import (
    AVG_VEHICLE_LENGTH_M,
    CI_DELAY_NORM,
    CI_QUEUE_NORM,
    CI_W_DELAY,
    CI_W_QUEUE,
    CI_W_SAT,
    LANE_LENGTH_M,
    TlsEpisodeMetrics,
    compute_ci,
)
from deepsignal.net_utils import collect_tls_locations, export_tls_locations, resolve_net_path
from deepsignal.result_logger import EpisodeMetricsLogger
from deepsignal.session import SumoSession
from deepsignal.step_logger import StepMetricsLogger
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

    manifest = _build_manifest(run_id, scenario_cfg, model_cfg, seed_list)
    (out_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    scenario_by_id = scenario_cfg.by_id()
    results: dict[str, dict[str, dict[str, Any]]] = {}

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
                            output_dir=sumo_outputs_dir,
                        )
                        try:
                            session.start()
                            controller = _make_controller(model_cfg, model, fallback=MaxPressureController())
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
                            )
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
                        finally:
                            session.close()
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

    (out_dir / "scenario_tls_metrics.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    _write_model_comparison(out_dir, results, model_cfg)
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


def _run_episode(session: SumoSession, controller, *, progress_cb=None) -> None:  # noqa: ANN001
    while True:
        action = controller.decide(session)
        try:
            session.apply_action(action)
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
        },
        "models": models,
        "scenarios": [asdict(s) for s in scenario_cfg.scenarios],
    }


def _write_model_comparison(out_dir: Path, results: dict[str, dict[str, dict[str, Any]]], model_cfg: ModelsConfig) -> None:
    highlight_models = {_model_label(m) for m in model_cfg.models if getattr(m, "highlight", False)}
    summary: list[tuple[float, str, dict[str, float]]] = []
    for model_name, scenarios in results.items():
        rows = []
        for scenario in scenarios.values():
            for tls_id, metrics in scenario.items():
                if tls_id == "by_seed":
                    continue
                if isinstance(metrics, dict):
                    rows.append(metrics)
        if not rows:
            continue
        fields = ["average_saturation", "average_queue_length", "max_saturation", "max_queue_length", "mean_congestion_index"]
        agg = {f: sum(float(r.get(f, 0.0)) for r in rows) / len(rows) for f in fields}
        summary.append((agg["mean_congestion_index"], model_name, agg))

    summary.sort(key=lambda x: x[0])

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
