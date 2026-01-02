import os
import random
import threading
import time
from pathlib import Path
from typing import Any

import requests
from fastmcp import FastMCP
from loguru import logger

try:
    from constants import SUMO_MCP_SERVER_NAME
except Exception as exc:  # noqa: BLE001
    SUMO_MCP_SERVER_NAME = os.getenv("SUMO_MCP_SERVER_NAME", "sumo_center")
    logger.warning("constants.SUMO_MCP_SERVER_NAME 不可用，使用默认值 '{}': {}", SUMO_MCP_SERVER_NAME, exc)

mcp = FastMCP(name=SUMO_MCP_SERVER_NAME, instructions="交通信号灯服务")

# 简易采集模拟：路口 -> 当前批次号
_FLOW_BATCH: dict[int, int] = {}
FLOW_POST_URL = os.environ.get(
    "TRAFFIC_BACKEND_FLOW_URL",
    "http://host.docker.internal:8701/traffic/v1/traffic-flow-record",
)

_sumo_simulator = None


class _DummySimulator:
    def __init__(self, error: Exception):
        self.error = error

    def start(self) -> None:
        logger.warning("SUMO 模拟器不可用，跳过启动: {}", self.error)

    def set_crossing_phase_green(self, crossing_id: str, phase_id: int) -> bool:
        logger.warning("SUMO 模拟器不可用，无法设置相位: {}", self.error)
        return False

    def query_current_phase(self, crossing_id: str) -> dict[str, Any] | None:
        logger.warning("SUMO 模拟器不可用，无法查询相位: {}", self.error)
        return None


def _maybe_set_local_sumo_config() -> None:
    if os.getenv("SUMO_CONFIG_FILE"):
        return
    local_config = Path(__file__).resolve().parent / "config" / "osm.sumocfg"
    if local_config.exists():
        os.environ["SUMO_CONFIG_FILE"] = str(local_config)
        logger.info("SUMO_CONFIG_FILE 未设置，使用本地配置: {}", local_config)


def _get_sumo_simulator():
    global _sumo_simulator
    if _sumo_simulator is not None:
        return _sumo_simulator
    _maybe_set_local_sumo_config()
    try:
        from server.sumo_simulator_server import sumo_simulator as real_simulator
    except Exception as exc:  # noqa: BLE001
        logger.warning("无法加载 SUMO 模拟器，使用占位实现: {}", exc)
        _sumo_simulator = _DummySimulator(exc)
        return _sumo_simulator
    _sumo_simulator = real_simulator
    return _sumo_simulator


@mcp.tool(description="让路口某一相位变绿")
def set_crossing_phase_green(crossing_id: str, phase_id: int):
    logger.info("[sumo_center]收到路口{}相位{}变绿的命令", crossing_id, phase_id)
    return _get_sumo_simulator().set_crossing_phase_green(crossing_id, phase_id)


@mcp.tool(description="查询红绿灯当前正在放行哪一路")
def query_traffic_light_current_state(crossing_id: str) -> dict[str, Any] | None:
    return _get_sumo_simulator().query_current_phase(crossing_id)


def start_mcp():
    simulator = _get_sumo_simulator()
    try:
        simulator.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("SUMO 模拟器启动失败，继续启动 MCP: {}", exc)
    _maybe_start_cycle_publisher()
    _start_mock_flow_publisher()
    # 监听 0.0.0.0，确保容器内服务可通过宿主端口映射访问
    mcp.run(transport="http", host="0.0.0.0", port=8013)


def _maybe_start_cycle_publisher():
    try:
        from support.sumo_support import auto_publish_cycle_start_time
    except Exception as exc:  # noqa: BLE001
        logger.warning("周期开始时间推送不可用，已跳过: {}", exc)
        return
    auto_publish_cycle_start_time()


def _start_mock_flow_publisher():
    """每秒从 SUMO 模拟采集一次车流，推送到后端的 create_traffic_flow_record 接口。"""
    try:
        from config.crossing_caches import get_all_crossings
        from traffic_common.utils.phase_labels import get_phase_mapping
    except Exception as exc:  # noqa: BLE001
        logger.warning("模拟采集模块不可用，已跳过: {}", exc)
        return

    def worker():
        while True:
            try:
                for crossing in get_all_crossings().values():
                    crossing_id = crossing.id
                    batch_id = int(time.time())
                    phase_map = get_phase_mapping(crossing_id)
                    if not phase_map:
                        continue
                    for camera_phase in sorted(phase_map.keys()):
                        payload = {
                            "crossing_id": crossing_id,
                            "batch_id": batch_id,
                            "phase": int(camera_phase),
                            "camera_ip": None,
                            "through_car": random.randint(0, 20),
                            "left_car": random.randint(0, 15),
                            "data_type": 1,
                        }
                        try:
                            requests.post(
                                FLOW_POST_URL,
                                json=payload,
                                timeout=1.5,
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("模拟采集发送失败 crossing_id={}, payload={}, err={}", crossing_id, payload, exc)
                time.sleep(1)
            except Exception as exc:  # noqa: BLE001
                logger.warning("模拟采集线程异常: {}", exc)
                time.sleep(1)

    t = threading.Thread(target=worker, daemon=True)
    t.start()


if __name__ == "__main__":
    start_mcp()
