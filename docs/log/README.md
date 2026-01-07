# Benchmark 对比表说明（model_comparison）

每次运行 benchmark 后，会在 `.sumo-data/runs/<run_id>/metrics/` 生成两份“模型对比表”：

- `model_comparison.md` / `model_comparison.csv`：不加权汇总（每个 `(scenario_id, tls_id)` 等权）
- `model_comparison_weighted.md` / `model_comparison_weighted.csv`：按路口规模加权汇总（`inc_lanes_count` 权重）+ 95% 置信区间（CI）

同目录还会有用于追溯计算来源的文件：

- `run_manifest.json`：本次运行参数与关键阈值（如饱和流率、排队判定阈值等）
- `control_metrics.csv`：每个 episode 的控制/生成类指标（如 `format_success_rate`、`att_s`）
- `traffic_step.csv`：逐秒交通统计（路口通量、在网车辆数、饱和度窗口变量等）

## 指标定义与采集方法

下面所有 “avg_* / max_*” 指标，都是先在 **每个 episode（每个 tls）** 内按秒计算，再在对比表里对所有 `(scenario_id, tls_id)` 做汇总。

### 1) avg_saturation / max_saturation（饱和度）

口径：按“到达流率 + 有效绿灯时间”计算的 **饱和度（degree of saturation）**，不是车道占有率。

**采集变量（每秒、每条 incoming lane）**

- 车道车辆集合：`traci.lane.getLastStepVehicleIDs(lane_id)`
- incoming lanes 集合：`incoming_lanes = {link[0] for link in controlledLinks[*] if link[0]}`（由 `getControlledLinks` 得到）
- 当前真实灯色对应的绿灯 lanes：
  - 灯色字符串：`traci.trafficlight.getRedYellowGreenState(tls_id)`（每个字符对应一个 link_index）
  - link→车道映射：`traci.trafficlight.getControlledLinks(tls_id)`
  - 绿灯判定：`green_lanes = { from_lane(link_i) | state[i] in {'G','g'} }`
    - 其中 `from_lane(link_i)` 取 `controlledLinks[i]` 里每条 link 的 `link[0]`

**窗口计算（窗口长度 `C = metric_window_seconds`，单位 s）**

对每条 incoming lane 记为 `k`：

- `N_k`：窗口内该 lane 的“到达数”（避免把 incoming 内换道当成到达）
  - 先做集合差分：`entered_k(t) = IDs_k(t) - IDs_k(t-1)`
  - 维护 `veh_prev_lane_id`（每辆车上一步所在 lane）
  - 只统计从 **incoming 集合外** 进入的车辆：  
    `arrival_k(t) = |{ veh ∈ entered_k(t) | veh_prev_lane_id[veh] ∉ incoming_lanes }|`
- `g_k`：窗口内该 lane 的“有效绿灯秒数”
  - 每秒若该 lane 为绿，则 `g_k += step_length`
  - 并可扣除损失时间：`g_k = max(0, g_k - L * starts_k)`  
    其中 `starts_k` 是窗口内该 lane 由非绿→绿的次数，`L = DEEPSIGNAL_SAT_LOSS_TIME_S`
- `s`：饱和流率（veh/h/ln），`s = DEEPSIGNAL_SAT_FLOW_VPHPL`（默认 1800）

单 lane 饱和度：

`X_k = (N_k * 3600) / (s * g_k)`

若 `g_k = 0 且 N_k > 0`，视为严重欠供给，按上限截断：

`X_k = SAT_X_CLIP`

并统一截断：

`X_k = min(X_k, SAT_X_CLIP)`，其中 `SAT_X_CLIP = DEEPSIGNAL_SAT_X_CLIP`（默认 2.0）

路口窗口饱和度（对 lanes 按到达占比加权）：

`X_int = Σ_k w_k X_k`，其中 `w_k = N_k / Σ_j N_j`（若 `Σ_j N_j = 0` 则 `X_int = 0`）

**episode 汇总**

- `avg_saturation`：对 episode 内每个窗口 `X_int` 做时间加权平均
- `max_saturation`：episode 内各窗口 `X_int` 的最大值

### 2) avg_queue / max_queue（排队长度，单位 m）

口径：用“停止线前 D 米范围内、当前步 halting 的车辆集合”，按车长求和得到队列长度（m）。若无法获取车长，默认 5m。

**采集变量（每秒、每条 incoming lane）**

- lane 上车辆 ID：`traci.lane.getLastStepVehicleIDs(lane_id)`
- 速度（判断是否排队/停止）：`traci.vehicle.getSpeed(veh_id)`  
  停止阈值：`speed <= v_th`，`v_th = DEEPSIGNAL_QUEUE_SPEED_THRESHOLD_MPS`（默认 0.1 m/s）
- 车长：`traci.vehicle.getLength(veh_id)`（若获取失败，使用默认 5m）
- stopline 距离过滤：
  - lane 长度：`traci.lane.getLength(lane_id)`
  - 车辆在 lane 上位置：`traci.vehicle.getLanePosition(veh_id)`
  - `dist_to_stopline = lane_length - lanePos`
  - 仅统计 `dist_to_stopline <= D` 的停止车辆  
    `D = DEEPSIGNAL_QUEUE_STOPLINE_DISTANCE_M`（默认 150 m；若 D<=0 则不过滤距离）

**每秒计算**

对 lane `k`，取满足条件的车辆集合：

`queued_k(t) = { veh | speed(veh) <= v_th 且 dist_to_stopline(veh) <= D }`

lane 排队长度（m）：

`queue_m(t, k) = Σ_{veh ∈ queued_k(t)} length(veh)`

路口本秒排队长度（对 incoming lanes 求和）：

`queue_m(t) = Σ_k queue_m(t, k)`

**episode 汇总**

- `avg_queue`（对应 `average_queue_length`）：`mean_t queue_m(t)`
- `max_queue`（对应 `max_queue_length`）：`max_t queue_m(t)`

### 3) format_success_rate（生成策略成功率）

来源：`control_metrics.csv`

定义：`format_success_rate = format_success / llm_triggers`

- `llm_triggers`：触发模型请求的次数
- `format_success`：模型返回内容能被解析为 JSON 且包含 `{"actions": [...]}` 结构的次数（在进一步动作合法性过滤前统计）

对比表 `model_comparison_weighted.*` 中该指标会与其它指标一样按路口权重汇总，并给出 95%CI。

### 4) ATT_s（平均旅行时间，单位 s）

来源：SUMO `tripinfos.xml`（通过 `--tripinfo-output` 输出），只统计 **已到达车辆**，且限定为 **episode 内通过测评路口的车辆**：

- 对每辆车：`travel_time = arrival - depart`
- `ATT_s = mean(travel_time)`（仅 arrival 存在且 `arrival >= depart` 的车辆）
- `att_n`：参与均值的车辆数（到达车辆数）

在对比表中：

- 先在同一 `(model, scenario_id, tls_id)` 下跨 seed 用 `att_n` 做加权平均
- 再跨路口按 `inc_lanes_count` 加权汇总，并给出 95%CI

### 5) throughput_vps（路口车通量，单位 veh/s）

来源：`control_metrics.csv` 与 `traffic_step.csv`

定义：测评路口（当前 episode 控制的 `tls_id`）的 **停止线通行通量**：

- `passed_total`：episode 内累计“通过停止线”的车辆数  
  实现口径：对该 `tls_id` 的 incoming lanes，逐秒取 `IDs(t-1) - IDs(t)` 得到离开车辆集合，且仅在该 lane 当前为绿灯时计入（认为离开 incoming lane 即通过停止线）。
- `throughput_vps = passed_total / episode_elapsed_s`

注意：这不是全网 `simulation.getArrivedNumber()` 的终点到达通量，而是**路口级**通行能力指标，更适合对比信号控制效果。

同时，`traffic_step.csv` / `control_metrics.csv` 里的若干“计数类字段”也按**测评路口**口径统计：

- `arrived` / `arrived_total`：进入该 `tls_id` incoming lanes 的车辆数（已过滤 incoming 内换道）
- `departed` / `departed_total`：通过停止线的车辆数（incoming lane 在绿灯时离开，且不再出现在任何 incoming lane 上）
- `total_vehicle` / `mean_total_vehicle`：该 `tls_id` incoming lanes 上的车辆数（不是全网在车数）

## 加权与 95%CI（model_comparison_weighted）

权重来源：`metadata/tls_locations.json` 的 `inc_lanes_count`（每个路口 incoming lanes 的规模权重）。

对每个指标把每个 `(scenario_id, tls_id)` 视为一个样本 `(x_i, w_i)`，计算：

- 加权均值：`μ = Σ w_i x_i / Σ w_i`
- 加权方差：`v = Σ w_i (x_i - μ)^2 / Σ w_i`
- 有效样本量：`n_eff = (Σ w_i)^2 / Σ w_i^2`
- 标准误：`se = sqrt(v / n_eff)`
- 95%CI：`[ μ - 1.96*se , μ + 1.96*se ]`

若样本不足（例如只有 1 个样本或 `n_eff <= 1`），CI 会退化为 `[μ, μ]`。

## 旧的逐 episode 指标 CSV（logs）

同时会生成 `.sumo-data/logs/<run_id>.csv`（容器内为 `/srv/sumo-data/logs/<run_id>.csv`），
每行对应一次 episode 结束后（每个 tls_id）的四个交通指标：

- `average_saturation`
- `average_queue_length`
- `max_saturation`
- `max_queue_length`

这些文件默认在 `.gitignore` 中忽略，如需提交到仓库请手动 `git add -f`。
