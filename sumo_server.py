import os

from loguru import logger

from deepsignal.mcp_server import create_mcp_app

try:
    from constants import SUMO_MCP_SERVER_NAME
except Exception as exc:  # noqa: BLE001
    SUMO_MCP_SERVER_NAME = os.getenv("SUMO_MCP_SERVER_NAME", "sumo_center")
    logger.warning("constants.SUMO_MCP_SERVER_NAME 不可用，使用默认值 '{}': {}", SUMO_MCP_SERVER_NAME, exc)

SCENARIOS_PATH = os.getenv("DEEPSIGNAL_SCENARIOS_CONFIG", "scenarios.yaml")
MCP_HOST = os.getenv("SUMO_MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.getenv("SUMO_MCP_PORT", "8013"))

mcp = create_mcp_app(name=SUMO_MCP_SERVER_NAME, scenarios_path=SCENARIOS_PATH)


def start_mcp() -> None:
    mcp.run(transport="http", host=MCP_HOST, port=MCP_PORT)


if __name__ == "__main__":
    start_mcp()
