from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree as ET

from deepsignal.utils import ensure_dir, utc_now_iso


def resolve_net_path(sumocfg_path: Path) -> Path:
    tree = ET.parse(sumocfg_path)
    root = tree.getroot()
    node = root.find(".//net-file")
    if node is None:
        raise ValueError(f"net-file not found in sumocfg: {sumocfg_path}")
    value = (node.get("value") or "").strip()
    if not value:
        raise ValueError(f"net-file value is empty in sumocfg: {sumocfg_path}")
    return (sumocfg_path.parent / value).resolve()


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _junction_id_from_via(via: str | None) -> str | None:
    if not via:
        return None
    if not via.startswith(":"):
        return None
    core = via[1:]
    parts = core.split("_")
    if len(parts) >= 3 and parts[-1].isdigit() and parts[-2].isdigit():
        return "_".join(parts[:-2])
    return core


def collect_tls_locations(net_path: Path, tls_ids: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    if str(net_path).endswith(".gz"):
        with gzip.open(net_path, "rb") as f:
            tree = ET.parse(f)
    else:
        tree = ET.parse(net_path)
    root = tree.getroot()

    junctions: dict[str, dict[str, Any]] = {}
    for junction in root.findall("junction"):
        junction_id = (junction.get("id") or "").strip()
        if not junction_id:
            continue
        inc_raw = (junction.get("incLanes") or "").strip()
        inc_lanes = [lane for lane in inc_raw.split() if lane]
        junctions[junction_id] = {
            "junction_id": junction_id,
            "type": str(junction.get("type") or ""),
            "x": _parse_float(junction.get("x")),
            "y": _parse_float(junction.get("y")),
            "lat": _parse_float(junction.get("lat")),
            "lon": _parse_float(junction.get("lon")),
            "inc_lanes": inc_lanes,
            "inc_lanes_count": len(inc_lanes),
        }

    tls_to_junctions: dict[str, set[str]] = {}
    for conn in root.findall("connection"):
        tl = (conn.get("tl") or "").strip()
        if not tl:
            continue
        via = conn.get("via")
        junction_id = _junction_id_from_via(via)
        if not junction_id:
            continue
        tls_to_junctions.setdefault(tl, set()).add(junction_id)

    out: dict[str, list[dict[str, Any]]] = {}
    for tls_id in tls_ids:
        tls_id = str(tls_id).strip()
        if not tls_id:
            continue
        junction_ids: set[str] = set()
        if tls_id in junctions:
            junction_ids.add(tls_id)
        junction_ids.update(tls_to_junctions.get(tls_id, set()))

        entries: list[dict[str, Any]] = []
        for junction_id in sorted(junction_ids):
            data = junctions.get(junction_id)
            if data is None:
                entries.append(
                    {
                        "junction_id": junction_id,
                        "type": "",
                        "x": None,
                        "y": None,
                        "lat": None,
                        "lon": None,
                        "inc_lanes": [],
                        "inc_lanes_count": 0,
                    }
                )
            else:
                entries.append(data)
        out[tls_id] = entries
    return out


def export_tls_locations(
    *,
    run_id: str,
    scenarios_root: Path,
    runs_root: Path,
    scenarios: list[dict[str, Any]],
) -> Path:
    out_dir = ensure_dir(Path(runs_root) / run_id / "metadata")
    out_path = out_dir / "tls_locations.json"

    payload = {
        "run_id": run_id,
        "generated_at": utc_now_iso(),
        "scenarios_root": str(scenarios_root),
        "scenarios": scenarios,
    }
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path
