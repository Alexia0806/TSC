import threading
import time
from datetime import datetime, timedelta

import traci
from loguru import logger

from config.crossing_caches import get_all_crossings
from mcp_func import mq_client
from traffic_common.services.mq_routing_config import get_cycle_start_time_rk
from traffic_common.utils import timeUtils


def auto_publish_cycle_start_time():
    t = threading.Thread(target=do_worker, daemon=True)
    t.start()


def do_worker():
    while True:
        publish_cycle_start_time()
        time.sleep(1)


can_send = {}
# 记录每个路口最近一次相位切换的仿真时间
phase_switch_cache = {}


def publish_cycle_start_time():
    """自动通过MQ，发布第一个相位的开始时间"""
    global can_send
    try:
        tl_ids = set(traci.trafficlight.getIDList())
    except Exception as exc:  # noqa: BLE001
        logger.error("获取 SUMO 信号机列表失败，跳过本轮周期推送: {}", exc)
        return

    # 查询目前表中的路口数据
    for crossing in get_all_crossings().values():
        # 未配置 SUMO 信号灯 id（0 或空），直接跳过
        sumo_crossing_id = str(crossing.sumo_id).strip() if crossing.sumo_id is not None else ""
        if not sumo_crossing_id or sumo_crossing_id == "0":
            continue
        if sumo_crossing_id not in tl_ids:
            logger.error("路口{}(sumo_id={}) 不存在于 SUMO 信号机列表，跳过周期推送", crossing.id, sumo_crossing_id)
            continue
        current_phase_index = traci.trafficlight.getPhase(sumo_crossing_id)
        logger.debug("cid={}, current_phase_index={}", crossing.id, current_phase_index)
        # 获取该路口第一个相位的 sumo_val，用于判断是否回到首相位
        first_sumo_phase = crossing.phases[0].sumo_val if crossing.phases else None
        if first_sumo_phase is None:
            logger.error("路口{}(sumo_id={})缺少相位配置，无法推送周期开始时间", crossing.id, crossing.sumo_id)
            continue
        # 相位切换时记录仿真时间戳，供精确回推开始时间
        sim_now = traci.simulation.getTime()
        last = phase_switch_cache.get(crossing.id)
        if last is None or last[0] != current_phase_index:
            phase_switch_cache[crossing.id] = (current_phase_index, sim_now)

        # 进入首相位且本周期未推送时发送，离开首相位后重置标记，保证每个周期推送一次
        if str(current_phase_index) == str(first_sumo_phase):
            if not can_send.get(crossing.id, True):
                continue
            # 根据仿真时间差回推实际开始时间，精度控制在步长内
            last_switch_time = phase_switch_cache.get(crossing.id, (current_phase_index, sim_now))[1]
            elapsed = max(0.0, sim_now - last_switch_time)
            start_time = datetime.now() - timedelta(seconds=elapsed)
            s = timeUtils.datetime_format(start_time)
            data = {"crossing_id": crossing.sumo_id, "start_time": s, "is_sumo": True}
            mq_client.send_topic_message(get_cycle_start_time_rk(crossing.sumo_id), data)
            logger.info("路口{}(sumo_id={})发送周期开始时间{}(sumo=True)", crossing.id, crossing.sumo_id, s)
            can_send[crossing.id] = False
        else:
            can_send[crossing.id] = True
