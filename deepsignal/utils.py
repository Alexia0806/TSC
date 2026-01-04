from __future__ import annotations

import json
import random
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def make_run_id(prefix: str = "run") -> str:
    ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"{prefix}_{ts}_{suffix}"


def ensure_dir(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def extract_first_json_object(text: str) -> str | None:
    if not text:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return text[start : end + 1]


def parse_json_maybe(text: str) -> Any:
    snippet = extract_first_json_object(text) or text
    return json.loads(snippet)


def get_tls_program_logics(trafficlight: Any, tls_id: str) -> Any:
    """
    Return traffic light program logics without triggering TraCI deprecation warnings.

    SUMO/TraCI versions differ in naming/aliasing between:
      - getAllProgramLogics
      - getCompleteRedYellowGreenDefinition

    Some versions wrap one of them with a @deprecated decorator (warnings.warn).
    We pick the callable that is *not* a deprecated wrapper when possible.
    """

    def _is_deprecated_wrapper(fn: Any) -> bool:
        return hasattr(fn, "__wrapped__")

    fn_all = getattr(trafficlight, "getAllProgramLogics", None)
    fn_complete = getattr(trafficlight, "getCompleteRedYellowGreenDefinition", None)

    if callable(fn_all) and not _is_deprecated_wrapper(fn_all):
        return fn_all(tls_id)
    if callable(fn_complete) and not _is_deprecated_wrapper(fn_complete):
        return fn_complete(tls_id)
    if callable(fn_all):
        return fn_all(tls_id)
    if callable(fn_complete):
        return fn_complete(tls_id)
    raise AttributeError("trafficlight domain has no getAllProgramLogics/getCompleteRedYellowGreenDefinition")
