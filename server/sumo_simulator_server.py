import os
import shlex
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from shutil import which

import traci
from loguru import logger


def _ensure_sumo_home() -> str:
    sumo_home = os.getenv("SUMO_HOME")
    if sumo_home:
        candidate = Path(sumo_home).expanduser().resolve()
        if (candidate / "bin" / "sumo").exists():
            logger.info("使用环境变量 SUMO_HOME: {}", candidate)
            return str(candidate)
        logger.warning("SUMO_HOME 指向无效路径，已忽略: {}", candidate)

    candidates = [
        Path("/usr/share/sumo"),
        Path("/opt/homebrew/opt/sumo"),
        Path("/usr/local/opt/sumo"),
    ]
    for candidate in candidates:
        if (candidate / "bin" / "sumo").exists():
            os.environ["SUMO_HOME"] = str(candidate)
            logger.info("SUMO_HOME 未设置，使用默认路径: {}", candidate)
            return str(candidate)

    sumo_path = which("sumo")
    if sumo_path:
        candidate = Path(sumo_path).resolve().parents[1]
        os.environ["SUMO_HOME"] = str(candidate)
        logger.info("SUMO_HOME 未设置，使用 PATH 中的 SUMO: {}", candidate)
        return str(candidate)

    raise EnvironmentError(
        "SUMO_HOME is not set and the default path /usr/share/sumo was not found. "
        "Please export SUMO_HOME to the directory where SUMO is installed."
    )


def _resolve_config_path() -> Path:
    config_from_env = os.getenv("SUMO_CONFIG_FILE")
    if config_from_env:
        path = Path(config_from_env).expanduser().resolve()
    else:
        candidates = [
            Path("/srv/client/config/osm.sumocfg"),
            Path("/srv/sumo-data/config/osm.sumocfg"),
            Path(__file__).resolve().parents[1] / "config" / "osm.sumocfg",
        ]
        path = next((candidate for candidate in candidates if candidate.exists()), candidates[-1])

    if not path.exists():
        raise FileNotFoundError(f"SUMO配置文件未找到: {path}")

    logger.info("SUMO 配置文件路径: {}", path)
    return path


def _datetime_change_by_sec(value: datetime, seconds: float) -> datetime:
    return value - timedelta(seconds=seconds)


def _datetime_format(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


class SumoSimulator:
    config_file: str
    gui: bool
    warmup_steps: int
    run_flag: bool = True

    def __init__(self, config_file):
        self.config_file = config_file
        self.work_dir = str(Path(self.config_file).parent)
        self.gui = os.getenv("SUMO_GUI", "0") in ("1", "true", "TRUE", "True")
        self.warmup_steps = int(os.getenv("SUMO_WARMUP_STEPS", "300"))
        self.step_length = os.getenv("SUMO_STEP_LENGTH", "1.0")
        self.step_sleep_seconds = float(os.getenv("SUMO_STEP_SLEEP_SECONDS", "0"))

        if not os.path.exists(self.config_file):
            raise FileNotFoundError(f"SUMO配置文件未找到: {self.config_file}")

    def start(self):
        sumo_gui_path = _ensure_sumo_home()

        # 设置SUMO命令
        sumo_binary = "sumo-gui" if self.gui else "sumo"
        sumo_cmd = [
            sumo_gui_path + "/bin/" + sumo_binary,
            "-c", self.config_file,
            "--step-length", str(self.step_length),
            "--no-warnings", "true",
            "--start",
            "--quit-on-end",
        ]
        if self.gui:
            gui_settings = os.getenv("SUMO_GUI_SETTINGS_FILE")
            if gui_settings:
                sumo_cmd += ["-g", gui_settings]

            window_size = os.getenv("SUMO_WINDOW_SIZE")
            if window_size:
                sumo_cmd += ["--window-size", window_size]

            window_pos = os.getenv("SUMO_WINDOW_POS")
            if window_pos:
                sumo_cmd += ["--window-pos", window_pos]

            gui_args = os.getenv("SUMO_GUI_ARGS")
            if gui_args:
                sumo_cmd += shlex.split(gui_args)

        extra_args = os.getenv("SUMO_EXTRA_ARGS")
        if extra_args:
            sumo_cmd += shlex.split(extra_args)
        logger.info("Starting SUMO with command: {}", " ".join(sumo_cmd))
        # 启动SUMO
        self._start_with_retry(sumo_cmd, sumo_binary, cwd=self.work_dir)

        # 预热阶段
        for i in range(self.warmup_steps):
            traci.simulationStep()
            if i % 100 == 0:
                logger.info("Warmup progress: {}/{}", i, self.warmup_steps)

        t5 = threading.Thread(target=self.run_async)
        t5.start()

    def run_async(self):
        while self.run_flag:
            traci.simulationStep()
            if self.step_sleep_seconds > 0:
                time.sleep(self.step_sleep_seconds)

    def stop(self):
        self.run_flag = False

    def _start_with_retry(self, sumo_cmd, sumo_binary, cwd=None):
        if not self.gui:
            self._start_traci(sumo_cmd, cwd=cwd)
            return

        retry = 0
        while True:
            try:
                self._start_traci(sumo_cmd, cwd=cwd)
                if retry > 0:
                    logger.info("sumo-gui 第 {} 次重试后启动成功", retry)
                return
            except Exception as exc:
                retry += 1
                logger.warning(
                    "sumo-gui 启动失败 ({}), 1 秒后重试 (第 {} 次)。",
                    exc,
                    retry,
                )
                time.sleep(1)

    @staticmethod
    def _start_traci(sumo_cmd, cwd=None):
        if cwd is None:
            traci.start(sumo_cmd)
            return
        try:
            traci.start(sumo_cmd, cwd=cwd)
        except TypeError as exc:
            if "unexpected keyword argument 'cwd'" in str(exc):
                traci.start(sumo_cmd)
                return
            raise

    def query_current_phase(self, sumo_crossing_id: int):
        try:
            current_phase_index = traci.trafficlight.getPhase(sumo_crossing_id)
            spent_duration = traci.trafficlight.getSpentDuration(sumo_crossing_id)
            remaining_duration = traci.trafficlight.getNextSwitch(sumo_crossing_id) - traci.simulation.getTime()
            start_time = _datetime_change_by_sec(datetime.now(), spent_duration)

            return {
                "phase_id": current_phase_index,
                "runed": spent_duration,
                "remain": remaining_duration,
                "start_time": _datetime_format(start_time)
            }
        except:
            logger.exception("Error getting current phase")
            return None

    def set_crossing_phase_green(self, crossing_id, phase_id) -> bool:
        try:
            traci.trafficlight.setPhase(crossing_id, phase_id)
            return True
        except:
            logger.exception("Error setting phase")
            return False


config_path = str(_resolve_config_path())
sumo_simulator = SumoSimulator(config_path)
