from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


DEFAULT_SCENARIOS_ROOT = "sumo-scenarios-main"
DEFAULT_WARMUP_SECONDS = 200
DEFAULT_EPISODE_SECONDS = 1800
DEFAULT_DECISION_INTERVAL = 10
DEFAULT_METRIC_WINDOW_SECONDS = 60
DEFAULT_STEP_LENGTH = 1.0


@dataclass
class ScenarioSpec:
    id: str
    sumocfg: str
    split: str | None = None
    tls_targets: list[str] = field(default_factory=list)
    tls_others_policy: str = "keep_sumo"
    warmup_seconds: int = DEFAULT_WARMUP_SECONDS
    episode_seconds: int = DEFAULT_EPISODE_SECONDS
    decision_interval: int = DEFAULT_DECISION_INTERVAL
    metric_window_seconds: int = DEFAULT_METRIC_WINDOW_SECONDS
    step_length: float = DEFAULT_STEP_LENGTH

    def validate(self) -> None:
        if not self.id:
            raise ValueError("scenario.id must be non-empty")
        if not self.sumocfg:
            raise ValueError(f"scenario[{self.id}].sumocfg must be non-empty")
        if self.tls_others_policy not in {"keep_sumo", "fixed"}:
            raise ValueError(
                f"scenario[{self.id}].tls_others_policy must be keep_sumo or fixed (got {self.tls_others_policy})"
            )


@dataclass
class ScenariosConfig:
    scenarios_root: str = DEFAULT_SCENARIOS_ROOT
    scenarios: list[ScenarioSpec] = field(default_factory=list)

    def by_id(self) -> dict[str, ScenarioSpec]:
        mapping: dict[str, ScenarioSpec] = {}
        for scenario in self.scenarios:
            if scenario.id in mapping:
                raise ValueError(f"duplicate scenario id: {scenario.id}")
            mapping[scenario.id] = scenario
        return mapping


@dataclass
class LMStudioConfig:
    base_url: str = "http://host.docker.internal:12345/v1"


@dataclass
class ModelSpec:
    name: str
    provider: str
    model_id: str | None = None
    algo: str | None = None
    highlight: bool = False
    skip_warmup: bool = False
    params: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not self.name:
            raise ValueError("model.name must be non-empty (or omit it and let it default from model_id/algo)")
        if self.provider not in {"lmstudio", "baseline", "local_safetensors"}:
            raise ValueError(f"model[{self.name}].provider must be lmstudio, baseline, or local_safetensors (got {self.provider})")
        if self.provider == "lmstudio" and not self.model_id:
            raise ValueError(f"model[{self.name}].model_id is required for provider=lmstudio")
        if self.provider == "baseline" and not self.algo:
            raise ValueError(f"model[{self.name}].algo is required for provider=baseline")
        if self.provider == "local_safetensors" and not self.model_id:
            raise ValueError(f"model[{self.name}].model_id is required for provider=local_safetensors (as path)")


@dataclass
class ModelsConfig:
    lmstudio: LMStudioConfig = field(default_factory=LMStudioConfig)
    models: list[ModelSpec] = field(default_factory=list)


def load_scenarios_config(path: str | Path) -> ScenariosConfig:
    resolved = Path(path)
    data = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    root = str(data.get("scenarios_root") or DEFAULT_SCENARIOS_ROOT)
    scenarios: list[ScenarioSpec] = []
    for raw in data.get("scenarios") or []:
        warmup_seconds_raw = raw.get("warmup_seconds")
        episode_seconds_raw = raw.get("episode_seconds")
        decision_interval_raw = raw.get("decision_interval")
        metric_window_seconds_raw = raw.get("metric_window_seconds")
        step_length_raw = raw.get("step_length")
        spec = ScenarioSpec(
            id=str(raw.get("id") or "").strip(),
            sumocfg=str(raw.get("sumocfg") or "").strip(),
            split=(str(raw.get("split")).strip() if raw.get("split") is not None else None),
            tls_targets=list(raw.get("tls_targets") or []),
            tls_others_policy=str(raw.get("tls_others_policy") or "keep_sumo"),
            warmup_seconds=int(warmup_seconds_raw if warmup_seconds_raw is not None else DEFAULT_WARMUP_SECONDS),
            episode_seconds=int(episode_seconds_raw if episode_seconds_raw is not None else DEFAULT_EPISODE_SECONDS),
            decision_interval=int(decision_interval_raw if decision_interval_raw is not None else DEFAULT_DECISION_INTERVAL),
            metric_window_seconds=int(
                metric_window_seconds_raw if metric_window_seconds_raw is not None else DEFAULT_METRIC_WINDOW_SECONDS
            ),
            step_length=float(step_length_raw if step_length_raw is not None else DEFAULT_STEP_LENGTH),
        )
        spec.validate()
        scenarios.append(spec)
    cfg = ScenariosConfig(scenarios_root=root, scenarios=scenarios)
    cfg.by_id()
    return cfg


def save_scenarios_config(path: str | Path, cfg: ScenariosConfig) -> None:
    out = {
        "scenarios_root": cfg.scenarios_root,
        "scenarios": [
            {
                "id": s.id,
                "sumocfg": s.sumocfg,
                **({"split": s.split} if s.split is not None else {}),
                "tls_targets": list(s.tls_targets),
                "tls_others_policy": s.tls_others_policy,
                "warmup_seconds": int(s.warmup_seconds),
                "episode_seconds": int(s.episode_seconds),
                "decision_interval": int(s.decision_interval),
                "metric_window_seconds": int(s.metric_window_seconds),
                "step_length": float(s.step_length),
            }
            for s in cfg.scenarios
        ],
    }
    Path(path).write_text(yaml.safe_dump(out, sort_keys=False, allow_unicode=True), encoding="utf-8")


def load_models_config(path: str | Path) -> ModelsConfig:
    resolved = Path(path)
    data = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    lmstudio = data.get("lmstudio") or {}
    lmstudio_cfg = LMStudioConfig(base_url=str(lmstudio.get("base_url") or LMStudioConfig.base_url))

    models: list[ModelSpec] = []
    for raw in data.get("models") or []:
        provider = str(raw.get("provider") or "").strip()
        model_id = (str(raw.get("model_id")).strip() if raw.get("model_id") is not None else None)
        algo = (str(raw.get("algo")).strip() if raw.get("algo") is not None else None)
        name = str(raw.get("name") or "").strip()
        if not name:
            if provider == "lmstudio" and model_id:
                name = model_id
            elif provider == "baseline" and algo:
                name = algo
        spec = ModelSpec(
            name=name,
            provider=provider,
            model_id=model_id,
            algo=algo,
            highlight=bool(raw.get("highlight") or False),
            skip_warmup=bool(raw.get("skip_warmup") or False),
            params=dict(raw.get("params") or {}),
        )
        spec.validate()
        models.append(spec)
    return ModelsConfig(lmstudio=lmstudio_cfg, models=models)
