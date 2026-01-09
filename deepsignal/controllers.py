from __future__ import annotations

import os
import time
import json
import re
from dataclasses import dataclass
from typing import Any

import requests
from loguru import logger

from deepsignal.utils import extract_first_json_object, get_tls_program_logics


def _build_tls_actions_json_schema(*, allowed_tls_ids: list[str]) -> dict[str, Any]:
    tls_enum = [str(x).strip() for x in allowed_tls_ids if str(x).strip()]
    item: dict[str, Any] = {
        "type": "object",
        "properties": {
            "tls_id": {"type": "string", **({"enum": tls_enum} if tls_enum else {})},
            "action_type": {"type": "string", "enum": ["phase_select", "phase_extend"]},
            "phase_id": {"type": "integer"},
            "duration_s": {"type": "number"},
            "extend_s": {"type": "number"},
        },
        "required": ["tls_id", "action_type"],
        "additionalProperties": False,
    }

    return {
        "type": "object",
        "properties": {"actions": {"type": "array", "items": item, "maxItems": 1}},
        "required": ["actions"],
        "additionalProperties": False,
    }


class Controller:
    def decide(self, session) -> dict[str, Any]:  # noqa: ANN001
        raise NotImplementedError


class MaxPressureController(Controller):
    def decide(self, session) -> dict[str, Any]:  # noqa: ANN001
        actions: list[dict[str, Any]] = []
        decision_duration = int(session.scenario.decision_interval)
        conn = session.conn
        for tls_id in session.scenario.tls_targets:
            try:
                logic = get_tls_program_logics(conn.trafficlight, tls_id)[0]
                phases = list(logic.phases)
                controlled = conn.trafficlight.getControlledLinks(tls_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("max_pressure: failed to read tls {} definition: {}", tls_id, exc)
                continue

            best_phase = None
            best_pressure = None
            for phase_index, phase in enumerate(phases):
                state = getattr(phase, "state", "")
                incoming = 0.0
                outgoing = 0.0
                has_green = False
                for link_index, group in enumerate(controlled):
                    if link_index >= len(state):
                        continue
                    if state[link_index] not in {"G", "g"}:
                        continue
                    has_green = True
                    for link in group:
                        if not link:
                            continue
                        from_lane, to_lane = link[0], link[1]
                        if from_lane:
                            incoming += float(conn.lane.getLastStepVehicleNumber(from_lane))
                        if to_lane:
                            outgoing += float(conn.lane.getLastStepVehicleNumber(to_lane))
                if not has_green:
                    continue
                pressure = incoming - outgoing
                if best_pressure is None or pressure > best_pressure:
                    best_pressure = pressure
                    best_phase = phase_index

            if best_phase is None:
                continue
            actions.append(
                {
                    "tls_id": tls_id,
                    "action_type": "phase_select",
                    "phase_id": int(best_phase),
                    "duration_s": int(decision_duration),
                }
            )

        return {"actions": actions}


class FixedTimeController(Controller):
    """
    Fallback controller that keeps SUMO's original fixed-time signal plan.

    Implementation: emit no actions (i.e., relinquish external control for this decision tick).
    """

    def decide(self, session) -> dict[str, Any]:  # noqa: ANN001
        return {"actions": []}


@dataclass
class LMStudioModel:
    base_url: str
    model_id: str
    temperature: float = 0.0
    max_tokens: int = 256
    timeout_s: float = 180.0


@dataclass
class LocalSafetensorsModel:
    model_path: str
    temperature: float = 0.0
    max_tokens: int = 256
    device: str = "mps"  # Default to Apple Silicon GPU


class LocalLLMManager:
    _instance = None
    _model = None
    _tokenizer = None
    _current_path = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def generate(self, model_config: LocalSafetensorsModel, messages: list[dict[str, str]], json_schema: dict | None = None) -> str:
        # Lazy import
        from transformers import AutoModelForCausalLM, AutoTokenizer
        import torch

        if self._model is None or self._current_path != model_config.model_path:
            logger.info(f"Loading local model from {model_config.model_path}...")
            self._tokenizer = AutoTokenizer.from_pretrained(model_config.model_path)
            self._model = AutoModelForCausalLM.from_pretrained(
                model_config.model_path,
                device_map=model_config.device,
                torch_dtype=torch.float16,
                use_safetensors=True
            )
            self._current_path = model_config.model_path
            logger.info("Model loaded successfully.")

        # Prepare prompt
        try:
            prompt = self._tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        except Exception:
            # Fallback if chat template is not available
            prompt = ""
            for msg in messages:
                role = msg.get("role", "")
                content = msg.get("content", "")
                if role == "system":
                    prompt += f"System: {content}\n"
                elif role == "user":
                    prompt += f"User: {content}\n"
                elif role == "assistant":
                    prompt += f"Assistant: {content}\n"
            prompt += "Assistant: "

        inputs = self._tokenizer(prompt, return_tensors="pt").to(model_config.device)
        
        # Generation args
        gen_kwargs = {
            "max_new_tokens": model_config.max_tokens,
            "do_sample": model_config.temperature > 0,
            "pad_token_id": self._tokenizer.eos_token_id,
        }
        if model_config.temperature > 0:
            gen_kwargs["temperature"] = model_config.temperature

        with torch.no_grad():
            outputs = self._model.generate(**inputs, **gen_kwargs)
        
        response = self._tokenizer.decode(outputs[0][inputs.input_ids.shape[1]:], skip_special_tokens=True)
        # Strip markdown fences if present
        response = response.strip()
        if response.startswith("```"):
            response = response.split("\n", 1)[-1]
            if response.endswith("```"):
                response = response.rsplit("```", 1)[0]
        return response.strip()



class LLMControllerAdapter(Controller):
    def __init__(self, model: LMStudioModel | LocalSafetensorsModel, *, fallback: Controller | None = None):
        self.model = model
        self.fallback = fallback
        self._cursor = 0

    def decide(self, session) -> dict[str, Any]:  # noqa: ANN001
        llm_triggers = 0
        llm_timeouts = 0
        format_success = 0
        parse_success = 0
        fallback_used = False
        think_time_s = 0.0

        state = session.get_state()
        scenario = getattr(session, "scenario", None)
        allowed_tls_ids = [str(x) for x in (getattr(scenario, "tls_targets", None) or [])]
        if not allowed_tls_ids:
            return {
                "actions": [],
                "decision_meta": {
                    "controller": "llm_json_schema",
                    "llm_triggers": llm_triggers,
                    "llm_timeouts": llm_timeouts,
                    "format_success": format_success,
                    "parse_success": parse_success,
                    "fallback_used": fallback_used,
                    "llm_think_time_s": think_time_s,
                },
            }
        target_tls_id = self._pick_tls_id(allowed_tls_ids)
        allowed_tls_ids = [target_tls_id] if target_tls_id else []
        prompt = self._build_prompt(state, allowed_tls_ids=allowed_tls_ids)
        
        messages = [
            {
                "role": "system",
                "content": "You are a traffic signal controller. Output STRICT JSON only. No extra text.",
            },
            {"role": "user", "content": prompt},
        ]
        
        json_schema = None
        if isinstance(self.model, LMStudioModel):
             json_schema = {
                "name": "tls_actions",
                "schema": _build_tls_actions_json_schema(allowed_tls_ids=allowed_tls_ids),
                "strict": True,
            }

        think_timeout_s = float(os.getenv("DEEPSIGNAL_LLM_THINK_TIMEOUT_S", "15") or 15)
        # For local model, we don't strictly enforce timeout in the same way yet, or use the config
        timeout_s = min(float(self.model.timeout_s), think_timeout_s) if getattr(self.model, "timeout_s", None) else think_timeout_s

        for attempt in range(2):
            llm_triggers += 1
            start = time.monotonic()
            content = ""
            try:
                if isinstance(self.model, LocalSafetensorsModel):
                    content = LocalLLMManager.get_instance().generate(self.model, messages)
                else:
                    payload = {
                        "model": self.model.model_id,
                        "temperature": float(self.model.temperature),
                        "max_tokens": int(self.model.max_tokens),
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": json_schema,
                        },
                        "messages": messages,
                    }
                    url = self.model.base_url.rstrip("/") + "/chat/completions"
                    resp = requests.post(url, json=payload, timeout=timeout_s)
                    resp.raise_for_status()
                    data = resp.json()
                    content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            except requests.exceptions.Timeout:
                think_time_s += time.monotonic() - start
                llm_timeouts += 1
                fallback_used = True
                if self.fallback is not None:
                    try:
                        self.fallback.decide(session)
                    except Exception:  # noqa: BLE001
                        pass
                return {
                    "actions": [],
                    "decision_meta": {
                        "controller": "llm_json_schema",
                        "llm_triggers": llm_triggers,
                        "llm_timeouts": llm_timeouts,
                        "format_success": format_success,
                        "parse_success": parse_success,
                        "fallback_used": fallback_used,
                        "timeout": True,
                        "llm_think_time_s": think_time_s,
                    },
                }
            except Exception as exc:  # noqa: BLE001
                think_time_s += time.monotonic() - start
                logger.warning("LLM request failed (attempt {}): {}", attempt + 1, exc)
                continue
            think_time_s += time.monotonic() - start

            json_text = extract_first_json_object(content) or content
            try:
                parsed = json.loads(json_text)
                if isinstance(parsed, dict) and isinstance(parsed.get("actions"), list):
                    format_success += 1
                sanitized = self._sanitize_actions(parsed, allowed_tls_ids=allowed_tls_ids, max_actions=1)
                if sanitized is not None and sanitized.get("actions"):
                    parse_success += 1
                    return {
                        **sanitized,
                        "decision_meta": {
                            "controller": "llm_json_schema",
                            "llm_triggers": llm_triggers,
                            "llm_timeouts": llm_timeouts,
                            "format_success": format_success,
                            "parse_success": parse_success,
                            "fallback_used": fallback_used,
                            "llm_think_time_s": think_time_s,
                        },
                    }
            except Exception:  # noqa: BLE001
                pass
            logger.warning("LLM output not valid JSON (attempt {}): {}", attempt + 1, content[:2000])
        fallback_used = True
        if self.fallback is not None:
            try:
                raw = self.fallback.decide(session)
            except Exception:  # noqa: BLE001
                raw = {}
            sanitized = self._sanitize_actions(raw, allowed_tls_ids=allowed_tls_ids, max_actions=1)
            if sanitized is not None:
                return {
                    **sanitized,
                    "decision_meta": {
                        "controller": "llm_json_schema",
                        "llm_triggers": llm_triggers,
                        "llm_timeouts": llm_timeouts,
                        "format_success": format_success,
                        "parse_success": parse_success,
                        "fallback_used": fallback_used,
                        "llm_think_time_s": think_time_s,
                    },
                }
        return {
            "actions": [],
            "decision_meta": {
                "controller": "llm_json_schema",
                "llm_triggers": llm_triggers,
                "llm_timeouts": llm_timeouts,
                "format_success": format_success,
                "parse_success": parse_success,
                "fallback_used": fallback_used,
                "llm_think_time_s": think_time_s,
            },
        }

    @staticmethod
    def _sanitize_actions(parsed: Any, *, allowed_tls_ids: list[str], max_actions: int) -> dict[str, Any] | None:
        if not isinstance(parsed, dict):
            return None
        actions = parsed.get("actions")
        if not isinstance(actions, list):
            return None
        allowed = {str(x) for x in allowed_tls_ids if str(x).strip()}
        out_actions: list[dict[str, Any]] = []
        for raw in actions:
            if not isinstance(raw, dict):
                continue
            tls_id = str(raw.get("tls_id") or "").strip()
            if allowed and tls_id not in allowed:
                continue
            action_type = str(raw.get("action_type") or "").strip()
            if action_type not in {"phase_select", "phase_extend"}:
                continue
            clean: dict[str, Any] = {"tls_id": tls_id, "action_type": action_type}
            if action_type == "phase_select":
                if raw.get("phase_id") is None:
                    continue
                try:
                    clean["phase_id"] = int(raw.get("phase_id"))
                except Exception:  # noqa: BLE001
                    continue
                try:
                    clean["duration_s"] = int(float(raw.get("duration_s", 0)))
                except Exception:  # noqa: BLE001
                    clean["duration_s"] = 0
            else:
                try:
                    clean["extend_s"] = float(raw.get("extend_s", 0))
                except Exception:  # noqa: BLE001
                    clean["extend_s"] = 0.0
            out_actions.append(clean)
            if max_actions and len(out_actions) >= int(max_actions):
                break
        return {"actions": out_actions}

    def _pick_tls_id(self, allowed_tls_ids: list[str]) -> str | None:
        if not allowed_tls_ids:
            return None
        index = self._cursor % len(allowed_tls_ids)
        self._cursor += 1
        return str(allowed_tls_ids[index])

    @staticmethod
    def _build_prompt(state: dict[str, Any], *, allowed_tls_ids: list[str]) -> str:
        tls = state.get("tls") or {}
        allowed = [str(x) for x in allowed_tls_ids if str(x).strip()]
        if allowed:
            tls = {k: v for k, v in tls.items() if str(k) in set(allowed)}
        lines = [
            "Return JSON with a single action: {\"actions\": [{\"tls_id\":...,\"action_type\":\"phase_select\",\"phase_id\":int,\"duration_s\":int}]}",
            f"Only use tls_id from this list: {json.dumps(allowed, ensure_ascii=False)}",
            "State:",
        ]
        for tls_id, info in tls.items():
            avg_saturation = float(info.get("avg_saturation") or 0.0)
            avg_queue_m = float(info.get("avg_queue_m") or 0.0)
            avg_delay_s = float(info.get("avg_delay_s") or 0.0)
            avg_halting_in_range = float(info.get("avg_halting_in_range") or 0.0)
            lines.append(
                f"- {tls_id}: phase={info.get('phase')} avg_saturation={avg_saturation:.4f} "
                f"avg_queue_m={avg_queue_m:.2f} avg_halting_in_range={avg_halting_in_range:.2f} avg_delay_s={avg_delay_s:.2f}"
            )
        return "\n".join(lines)


CN_PHASE_DURATION_SYSTEM_PROMPT = """你是一位交通信号控制专家。你的目标是尽可能降低排队车辆数与延误、提升通行效率。
根据给定的交通场景和交通状态，选择下一个信号相位及其持续时间。
你必须直接回答且只输出一行，格式必须是：下一个信号相位：{数字}，持续时间：{秒数}秒
其中数字是相位索引（从0开始）。持续时间必须是正整数秒。"""


_PHASE_RE = re.compile(r"(?:下一个信号相位|下一个相位|下一信号相位)\s*[:：]\s*(\d+)")
_DURATION_RE = re.compile(r"(?:持续时间|持续)\s*[:：]\s*([0-9]+(?:\\.[0-9]+)?)\s*秒")


def _parse_cn_phase_duration(text: str) -> tuple[int, int] | None:
    if not text:
        return None
    phase_m = _PHASE_RE.search(text)
    dur_m = _DURATION_RE.search(text)
    if not phase_m or not dur_m:
        return None
    try:
        phase_id = int(phase_m.group(1))
        duration_s = int(round(float(dur_m.group(1))))
    except Exception:  # noqa: BLE001
        return None
    return phase_id, duration_s


class PhaseDurationPromptController(Controller):
    def __init__(self, model: LMStudioModel | LocalSafetensorsModel, *, fallback: Controller | None = None):
        self.model = model
        self.fallback = fallback
        # Track per-tls phase decisions so we only call LLM once per phase and apply at phase end.
        self._pending_actions: dict[str, dict[str, Any]] = {}
        self._last_phase_called: dict[str, int] = {}

    def decide(self, session) -> dict[str, Any]:  # noqa: ANN001
        llm_triggers = 0
        llm_timeouts = 0
        format_success = 0
        parse_success = 0
        fallback_used = False
        think_time_s = 0.0

        now = float(session.conn.simulation.getTime())
        targets = [str(x) for x in session.scenario.tls_targets if str(x).strip()]
        if not targets:
            return {
                "actions": [],
                "decision_meta": {
                    "controller": "cn_phase_duration_v1",
                    "llm_triggers": llm_triggers,
                    "llm_timeouts": llm_timeouts,
                    "format_success": format_success,
                    "parse_success": parse_success,
                    "fallback_used": fallback_used,
                    "llm_think_time_s": think_time_s,
                },
            }
        decision_interval_s = float(session.scenario.decision_interval)
        decision_interval_s = decision_interval_s if decision_interval_s > 0 else 1.0
        trigger_window_s = 10.0
        min_phase_duration_s = 10

        def _round_duration(duration_s: int) -> int:
            step = int(round(decision_interval_s))
            step = step if step > 0 else 1
            return max(step, int(round(duration_s / step)) * step)

        fallback_actions: dict[str, dict[str, Any]] | None = None

        def _fallback_action(tls_id: str) -> dict[str, Any] | None:
            nonlocal fallback_actions
            if self.fallback is None:
                return None
            if fallback_actions is None:
                fallback_actions = {}
                try:
                    raw = self.fallback.decide(session) or {}
                    for action in raw.get("actions") or []:
                        if not isinstance(action, dict):
                            continue
                        k = str(action.get("tls_id") or "").strip()
                        if k:
                            fallback_actions[k] = action
                except Exception:  # noqa: BLE001
                    return None
            return fallback_actions.get(tls_id)

        actions: list[dict[str, Any]] = []

        think_timeout_s = float(os.getenv("DEEPSIGNAL_LLM_THINK_TIMEOUT_S", "15") or 15)
        # For local model, we don't strictly enforce timeout in the same way yet, or use the config
        timeout_s = min(float(self.model.timeout_s), think_timeout_s) if getattr(self.model, "timeout_s", None) else think_timeout_s

        for tls_id_str in targets:
            # Apply pending action at phase end (or later) if scheduled.
            pending = self._pending_actions.get(tls_id_str)
            if isinstance(pending, dict):
                apply_at = float(pending.get("apply_at", -1.0))
                if apply_at >= 0.0 and now + 1e-6 >= apply_at:
                    action = pending.get("action")
                    if isinstance(action, dict):
                        actions.append(action)
                    self._pending_actions.pop(tls_id_str, None)
                    continue

            # Only trigger LLM once per phase, near phase end.
            try:
                current_phase = int(session.conn.trafficlight.getPhase(tls_id_str))
            except Exception:  # noqa: BLE001
                current_phase = 0
            try:
                next_switch = float(session.conn.trafficlight.getNextSwitch(tls_id_str))
            except Exception:  # noqa: BLE001
                next_switch = now
            remaining = max(0.0, next_switch - now)
            if remaining <= 0.0:
                continue
            if self._last_phase_called.get(tls_id_str) == current_phase or remaining > trigger_window_s:
                continue

            scenario_desc, state_desc, phase_count, selectable_phases = session.get_tls_prompt_context(tls_id_str)
            if not selectable_phases:
                fallback_used = True
                fallback_action = _fallback_action(tls_id_str)
                if isinstance(fallback_action, dict):
                    self._pending_actions[tls_id_str] = {
                        "apply_at": next_switch,
                        "action": fallback_action,
                    }
                # Even if fallback provides no action (fixed-time), avoid retrying within the same phase.
                self._last_phase_called[tls_id_str] = current_phase
                continue
            user_prompt = (
                f"决策间隔：{int(round(decision_interval_s))}秒\n\n"
                f"交通场景：\n{scenario_desc}\n\n交通状态：\n{state_desc}\n"
            )

            messages = [
                {"role": "system", "content": CN_PHASE_DURATION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]

            try:
                llm_triggers += 1
                start = time.monotonic()
                content = ""
                if isinstance(self.model, LocalSafetensorsModel):
                    content = LocalLLMManager.get_instance().generate(self.model, messages)
                else:
                    url = self.model.base_url.rstrip("/") + "/chat/completions"
                    payload = {
                        "model": self.model.model_id,
                        "temperature": float(self.model.temperature),
                        "max_tokens": int(self.model.max_tokens),
                        "messages": messages,
                    }
                    resp = requests.post(url, json=payload, timeout=timeout_s)
                    resp.raise_for_status()
                    data = resp.json()
                    content = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            except requests.exceptions.Timeout as exc:
                think_time_s += time.monotonic() - start
                llm_timeouts += 1
                logger.warning("LLM timed out for tls {}: {}", tls_id_str, exc)
                fallback_used = True
                fallback_action = _fallback_action(tls_id_str)
                if isinstance(fallback_action, dict):
                    self._pending_actions[tls_id_str] = {
                        "apply_at": next_switch,
                        "action": fallback_action,
                    }
                # Even if fallback provides no action (fixed-time), avoid retrying within the same phase.
                self._last_phase_called[tls_id_str] = current_phase
                continue
            except Exception as exc:  # noqa: BLE001
                think_time_s += time.monotonic() - start
                logger.warning("LLM request failed for tls {}: {}", tls_id_str, exc)
                content = ""
            else:
                think_time_s += time.monotonic() - start

            parsed = _parse_cn_phase_duration(str(content))
            if parsed is not None:
                format_success += 1
            if parsed is None:
                logger.warning(f"PhaseDuration parse failed for tls {tls_id_str}. Content: {content!r}")
                fallback_used = True
                fallback_action = _fallback_action(tls_id_str)
                if isinstance(fallback_action, dict):
                    self._pending_actions[tls_id_str] = {
                        "apply_at": next_switch,
                        "action": fallback_action,
                    }
                # Even if fallback provides no action (fixed-time), avoid retrying within the same phase.
                self._last_phase_called[tls_id_str] = current_phase
                continue

            phase_id, duration_s = parsed
            if phase_count <= 0 or phase_id < 0 or phase_id >= int(phase_count):
                fallback_used = True
                fallback_action = _fallback_action(tls_id_str)
                if isinstance(fallback_action, dict):
                    self._pending_actions[tls_id_str] = {
                        "apply_at": next_switch,
                        "action": fallback_action,
                    }
                # Even if fallback provides no action (fixed-time), avoid retrying within the same phase.
                self._last_phase_called[tls_id_str] = current_phase
                continue
            if phase_id not in set(selectable_phases):
                fallback_used = True
                fallback_action = _fallback_action(tls_id_str)
                if isinstance(fallback_action, dict):
                    self._pending_actions[tls_id_str] = {
                        "apply_at": next_switch,
                        "action": fallback_action,
                    }
                # Even if fallback provides no action (fixed-time), avoid retrying within the same phase.
                self._last_phase_called[tls_id_str] = current_phase
                continue

            duration_s = max(min_phase_duration_s, min(int(duration_s), 90))
            duration_s = _round_duration(duration_s)
            duration_s = max(min_phase_duration_s, duration_s)
            parse_success += 1
            self._pending_actions[tls_id_str] = {
                "apply_at": next_switch,
                "action": {
                    "tls_id": tls_id_str,
                    "action_type": "phase_select",
                    "phase_id": int(phase_id),
                    "duration_s": int(duration_s),
                },
            }
            self._last_phase_called[tls_id_str] = current_phase

        return {
            "actions": actions,
            "decision_meta": {
                "controller": "cn_phase_duration_v1",
                "llm_triggers": llm_triggers,
                "llm_timeouts": llm_timeouts,
                "format_success": format_success,
                "parse_success": parse_success,
                "fallback_used": fallback_used,
                "llm_think_time_s": think_time_s,
            },
        }
