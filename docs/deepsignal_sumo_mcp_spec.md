# DeepSignal SUMO 评测环境 + MCP Server 开发说明（发给 CodeX 版）

> 更新点：
> - **场景文件已放在本地目录 `sumo-scenarios-main/`**（配置里的 `sumocfg` 使用该目录下相对路径）。
> - **LM Studio 地址：`http://10.16.20.20:12345`**（OpenAI 兼容 API 通常在 `/v1`，本文默认使用 `http://10.16.20.20:12345/v1`）。

---

## 0) 背景
我们有一个交通信号控制大模型 **DeepSignal-4B-V1**（对比核心）。需要一个基于 **SUMO** 的仿真评测环境与 **MCP Server**，实现模型/算法对路口信号的闭环控制评测，并产出统一的对比结果。

---

## 1) 目标与交付物（必须）
### 1.1 必须交付的程序能力
1) **SUMO 评测框架（batch runner）**  
   - 支持按配置加载场景、运行 episode、调用控制器、统计指标、输出 JSON。

2) **MCP Server**  
   - 提供一组工具接口，让外部 agent/LLM 可闭环调用 SUMO：`reset / get_state / apply_action / step / get_metrics / export_results`。

3) **结果输出（JSON）**  
   - 不保存 step/decision 全量日志；只保存：**每个场景、每个目标路口（tls）**的核心指标（见第 4 节）。
   - 可选生成：模型对比表（md/csv），格式参考示例（模型为行、5列指标）。

---

## 2) 场景范围与“只测 3 个路口”规则（非常重要）
### 2.1 场景目录位置与范围（固定清单）
- 本地场景根目录：`sumo-scenarios-main/`
- 配置中 `sumocfg` 使用 **相对该根目录的路径**（例如：`cologne/cologne1/cologne1.sumocfg`）。
- **场景范围请严格按下表（目录 + 配置文件）**：

| 城市/区域 | 场景目录 | 配置文件 | 用途 | 备注 |
|---|---|---|---|---|
| Bad Hersfeld | `BadHersfeld_osm_duarouter` | `duarouter.sumocfg` | 训练 | OSM + duarouter |
| Bad Hersfeld | `BadHersfeld_osm_osm` | `osm.sumocfg` | 训练 | OSM |
| Bad Hersfeld | `BadHersfeld_prt_src_prt` | `prt.sumocfg` | 训练 | PRT |
| Bologna | `bologna_acosta_persontrips_run` | `run.sumocfg` | 训练 | Acosta (persontrips) |
| Bologna | `bologna_acosta_run` | `run.sumocfg` | 训练 | Acosta |
| Bologna | `bologna_joined_run` | `run.sumocfg` | 训练 | Joined |
| Bologna | `bologna_pasubio_run` | `run.sumocfg` | 训练 | Pasubio |
| Doerpfeldstr | `Doerpfeldstr_all_modes` | `all_modes.sumocfg` | 训练 | 多模式 |
| Doerpfeldstr | `Doerpfeldstr_output` | `output.sumocfg` | 训练 | Output config |
| Doerpfeldstr | `Doerpfeldstr_output_flows` | `output_flows.sumocfg` | 训练 | Flows |
| Doerpfeldstr | `Doerpfeldstr_output_neu` | `output_neu.sumocfg` | 训练 | Output (neu) |
| Germany motorways | `germany-motorways_run` | `run.sumocfg` | 训练 | 高速路网 |
| PORT tutorial | `port_tutorials_port_brunswick_osm` | `osm.sumocfg` | 训练 | Brunswick OSM |
| PORT tutorial | `port_tutorials_port_l_beck_port_tutorial` | `port_tutorial.sumocfg` | 训练 | Lübeck tutorial |
| Wildau | `Wildau_flow1_Spaet` | `flow1_Spaet.sumocfg` | 训练 | 流量配置 |
| Cologne | `cologne1` | `cologne1.sumocfg` | 评估（hold-out） | 未参与训练 |
| Cologne | `cologne3` | `cologne3.sumocfg` | 评估（hold-out） | 未参与训练 |
| Cologne | `cologne8` | `cologne8.sumocfg` | 评估（hold-out） | 未参与训练 |
| Ingolstadt | `ingolstadt1` | `ingolstadt1.sumocfg` | 评估（hold-out） | 未参与训练 |
| Ingolstadt | `ingolstadt21` | `ingolstadt21.sumocfg` | 评估（hold-out） | 未参与训练 |
| Ingolstadt | `ingolstadt7` | `ingolstadt7.sumocfg` | 评估（hold-out） | 未参与训练 |
| Chengdu | `sumo_llm` | `osm.sumocfg` | 评估（hold-out） | 未参与训练 |

### 2.2 每个场景只测 3 个路口（tls_targets）
- **控制与评估**只针对每个场景配置的 `tls_targets`（长度固定为 3）。
- 场景中其它信号灯（非目标路口）按统一策略处理：  
  - `tls_others_policy = keep_sumo`（默认，保持原场景信控/配时）  
  - 可支持 `fixed`（可选）。

### 2.3 自动挑选 3 个路口（一次性生成并固化）
实现一个工具脚本（或 runner 的一个模式）用于**自动挑选**：
- 对每个场景先 warmup 跑一小段（例如 200s）
- 对每个 tls 粗算拥堵程度（可用简化 CI 或平均排队/延误）
- 按拥堵程度取 Top-3 tls，写入配置文件（固化白名单，保证复现）

> 后续正式评测只使用固化后的 `tls_targets`。

---

## 3) 控制器/模型接入（LM Studio）
### 3.1 对比对象（模型为行）
- 多个 LLM 模型（如 Qwen / LightGPT / GPT-OSS 等）
- **DeepSignal-4B-V1（Ours）**
- 训练策略版本（SFT、GRPO…，如果它们也是以模型形式提供）
- 传统基线算法（至少实现：Max Pressure；可扩展 Fixed/Actuated）

### 3.2 推理统一通过 LM Studio 调用（LLM 类模型）
评测程序实现 `LLMControllerAdapter`，通过 LM Studio 的 OpenAI 兼容 API 调用：

- LM Studio 地址：`http://10.16.20.20:12345`
- 默认 OpenAI 兼容 base_url（本文默认）：`http://10.16.20.20:12345/v1`
  - 若你的服务已将 `/v1` 直接“扁平化”到根路径，则将 base_url 改为 `http://10.16.20.20:12345`。
- 使用 `POST /chat/completions` 推理（即完整路径：`{base_url}/chat/completions`）
- `model` 参数来自配置里的 `model_id`（可通过 `{base_url}/models` 获取）
- 建议默认推理参数：`temperature=0`、`max_tokens=256`（便于复现）

### 3.3 动作协议（先用最稳的“严格 JSON 输出”）
LLM 每个决策点必须输出可解析的 JSON（不要自由文本），例如：

```json
{
  "actions": [
    {"tls_id":"tls_001","action_type":"phase_select","phase_id":3,"duration_s":10},
    {"tls_id":"tls_017","action_type":"phase_extend","extend_s":5}
  ]
}
```

- `action_type` 至少支持：`phase_select`、`phase_extend`
- 执行层负责安全约束（最小绿、黄灯等；或先简化为“设置相位+持续”）
- JSON 解析失败：重试 1 次；仍失败则 fallback（保持当前相位或用 baseline）。

---

## 4) 指标（最终定稿，只要这几个）
我们只关心并保存以下指标（按 **场景 × tls** 粒度）：
- `average_saturation`
- `average_queue_length`
- `max_saturation`
- `max_queue_length`

### 4.1 指标计算口径（必须按此实现）
本仓库最终口径以 `docs/log/README.md` 为准，这里给出核心摘要（单位写清，便于复现）：

**饱和度（degree of saturation）**：按“到达数 + 有效绿灯时间”的方法 B 计算。窗口长度为 `C = metric_window_seconds`（秒），对每条 incoming lane `k`：

- `N_k`：窗口内到达数（通过相邻两步 `traci.lane.getLastStepVehicleIDs` 的集合差分统计进入车辆数）
- `g_k`：窗口内有效绿灯秒数（按相位推导本秒哪些 lanes 为 `G/g` 并累加；可扣除损失时间 `L*starts_k`）
- `s`：饱和流率（veh/h/ln），`s = DEEPSIGNAL_SAT_FLOW_VPHPL`（默认 1800）

\[
X_k=\frac{N_k\cdot 3600}{s\cdot g_k},\quad X_k=\min(X_k,\mathrm{SAT\_X\_CLIP})
\]

路口窗口饱和度（按到达占比加权）：
\[
X_{int}=\sum_k \left(\frac{N_k}{\sum_j N_j}\right) X_k \quad (\sum_j N_j=0 \Rightarrow X_{int}=0)
\]

episode 汇总：
- `average_saturation`：episode 内各窗口 `X_int` 的时间加权平均
- `max_saturation`：episode 内各窗口 `X_int` 的最大值

**排队长度（m）**：用“停止线前 D 米范围内、当前步 halting 的车辆集合”，按车长求和得到队列长度（m）。若无法获取车长，默认 5m。每秒、每条 incoming lane：

- lane 上车辆 ID：`traci.lane.getLastStepVehicleIDs`
- 排队判定：`traci.vehicle.getSpeed(veh_id) <= v_th`，`v_th = DEEPSIGNAL_QUEUE_SPEED_THRESHOLD_MPS`（默认 0.1）
- 车长：`traci.vehicle.getLength(veh_id)`（若获取失败，使用默认 5m）
- stopline 距离过滤：`dist_to_stopline = lane_length - lanePos <= D`，`D = DEEPSIGNAL_QUEUE_STOPLINE_DISTANCE_M`（默认 150；若 D<=0 则不过滤距离）

lane 队列长度：
\[
queue_m(t,k)=\sum_{\text{queued veh}} length(veh)
\]

路口队列长度（对 incoming lanes 求和）：
\[
queue_m(t)=\sum_k queue_m(t,k)
\]

episode 汇总：
- `average_queue_length = mean_t queue_m(t)`
- `max_queue_length = max_t queue_m(t)`

---

## 5) MCP Server（工具接口要求）
实现 MCP Server，至少提供这些工具能力：
- `list_scenarios()`
- `reset(scenario_id, seed) -> session_id`
- `get_state(session_id) -> observation`（仅返回 tls_targets 的状态）
- `apply_action(session_id, action_json) -> ok`
- `step(session_id, n_steps) -> {sim_time, done}`
- `get_metrics(session_id) -> {scenario_id, tls_metrics}`
- `export_results(run_id) -> paths`

---

## 6) 输出数据（只要 JSON，且要能复现）
### 6.1 文件结构（最简）
```
runs/<run_id>/
  metrics/
    run_manifest.json
    scenario_tls_metrics.json
    model_comparison.md   (可选)
    model_comparison.csv  (可选)
```

### 6.2 `run_manifest.json`（最小可复现信息）
包含：
- `run_id`、生成时间
- `scenarios_root`: 固定为 `sumo-scenarios-main`
- seeds
- sim 参数：warmup/episode/decision_interval/window
- metrics 常量：lane_length、vehicle_length、队列判定阈值、饱和度参数
- models 列表（name/provider/model_id/url/params）
- scenarios 列表（id/sumocfg/tls_targets/tls_others_policy）

### 6.3 `scenario_tls_metrics.json`（核心输出）
结构要求：**model → scenario → tls → 指标**  
（可选存 `by_seed`；若不存，则必须是跨 seed 聚合后的 mean）

最简示例：
```json
{
  "DeepSignal-4B (Ours)": {
    "cologne1": {
      "tls_001": {
        "average_saturation": 0.1580,
        "average_queue_length": 5.55,
        "max_saturation": 0.2320,
        "max_queue_length": 12.50
      }
    }
  }
}
```

---

## 7) 最终对比表（展示要求，可选生成）
生成与示例一致的对比表：
- 行：模型（可带链接；Ours 加粗）
- 列：平均饱和度、平均排队长度、最大饱和度、最大排队长度（可选再加控制/旅行时间类指标）
- 数值保留 4 位小数
- 默认按 `avg_queue` 升序排序（队列越短越好）

---

## 8) 运行方式（建议 CLI 命令）
建议实现 3 个命令：
1) `select_targets`：对每场景自动选 Top-3 tls，生成/更新 `scenarios.yaml` 的 `tls_targets`
2) `run_benchmark`：按 models×scenarios×seeds 跑评测并输出 JSON
3) `serve_mcp`：启动 MCP server

---

## 9) 配置样例（路径基于 sumo-scenarios-main）
### 9.1 `scenarios.yaml`
```yaml
scenarios_root: "sumo-scenarios-main"
scenarios:
  - id: cologne1
    sumocfg: "cologne/cologne1/cologne1.sumocfg"
    split: "holdout"
    tls_targets: ["tls_001", "tls_017", "tls_103"]
    tls_others_policy: "keep_sumo"
    warmup_seconds: 200
    episode_seconds: 1800
    decision_interval: 10
    metric_window_seconds: 60
```

### 9.2 `models.yaml`
```yaml
lmstudio:
  base_url: "http://10.16.20.20:12345/v1"   # 若服务无 /v1，则改成 http://10.16.20.20:12345
models:
  - name: "DeepSignal-4B (Ours)"
    provider: "lmstudio"
    model_id: "deepsignal-4b-v1"
    highlight: true
    params: {temperature: 0.0, max_tokens: 256}

  - name: "Max Pressure"
    provider: "baseline"
    algo: "max_pressure"
```


| Model | Format Success Rate (%) | Avg Queue Vehicles | Avg Delay per Vehicle (s) | Throughput (veh/min) | Avg Response Time (s) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| DeepSignal-CyclePlan-4B-V1 F16 (thinking, Ours) | 100.0 | 3.504 | 27.74 | 8.611 | 4.351 |
| GLM-4.7-Flash (thinking) | 100.0 | 7.323 | 29.422 | 8.567 | 36.388 |
| DeepSignal-CyclePlan-4B-V1 Q4_K_M (thinking, Ours) | 98.1 | 4.783 | 29.891 | 7.722 | 21.674 |
| Qwen3-30B-A3B | 97.1 | 6.938 | 31.135 | 7.578 | 7.885 |
| LightGPT-8B-Llama3 | 68.0 | 5.026 | 31.266 | 7.380 | 167.373 |
| GPT-OSS-20B (thinking) | 65.4 | 6.289 | 31.947 | 7.247 | 4.919 |
| Qwen3-4B (thinking) | 54.1 | 10.060 | 48.895 | 7.096 | 122.333 |
| **qwen35_9b_5.29 (thinking, Ours)** | **92.26** | **10.10** | **10.34** | **18.75** | **8.11** |
| **qwen35_9_5.31 (thinking, Ours)** | **92.09** | **11.15** | **11.75** | **19.49** | **8.52** |
**fp16.20260519 (thinking, Ours)** | **100.00** | **9.69** | **9.24** | **18.84** | **1.39** |
| **qwen35_9_6.2 (thinking, Ours)** | **100.00** | **9.60** | **9.15** | **18.83** | **3.01** |