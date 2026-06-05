# Phase Ablation Evaluation Review Report

日期：2026-06-05

本文用于评审 `sumo_test` 中 Phase 单步交通信号控制消融实验的测评思路与测评口径。重点不是实现细节，而是判断当前实验是否能支撑论文或汇报中的机制性结论，并给出可交给其他 agent 复核的检查项。

## 0. 项目与论文上下文

本节补充项目背景和当前论文原文中的关键信息，方便其他 agent 在 review Phase 消融时知道这组实验需要服务于哪一层论文叙事。

### 0.1 本报告参考的本地材料

- 项目说明：`/Users/alexia/code/SCU_TSC_20260305/DeepSignal-main/README.md`
- 当前论文源文件：`/Users/alexia/code/SCU_TSC_20260305/trc_sections_draft.tex`
- Phase 消融设计上下文：`/Users/alexia/code/SCU_TSC_20260305/sumo_test/docs/phase_ablation_context.md`
- Phase benchmark 实现目录：`/Users/alexia/code/SCU_TSC_20260305/sumo_test`

### 0.2 项目背景摘要

DeepSignal 是一个面向交通信号控制的 LLM 模型套件，当前包含两个任务模型：

- `DeepSignal-Phase-4B-V1`：单步 next-phase prediction，给定当前路口交通场景和状态，预测下一信号相位及其持续时间。
- `DeepSignal-CyclePlan-4B-V1`：cycle-level timing optimization，给定下一周期的相位级预测交通状态，输出每个相位的绿灯时间分配。

项目 README 中的核心训练思想是 offline + online 两阶段：

- Offline SFT：通过 instruction-style 数据学习交通状态分析和信号控制输出格式。
- Online RL with SUMO：通过 SUMO 闭环交互，在多场景下继续强化交通性能。

当前 `sumo_test` 目录承载的是 SUMO 闭环 benchmark、MCP/session 逻辑、控制器、指标记录和模型比较输出。Phase 消融实验计划复用这个 benchmark loop，把每个消融 variant 展开成派生 model entry，然后在相同 scenario、seed、tls target 下运行。

### 0.3 当前论文的主叙事

当前论文标题是：

```text
DeepSignal: an offline-to-online large language model suite for phase prediction and cycle planning in traffic signal control
```

论文主张不是单独发布一个 Phase 控制器，而是提出一个 DeepSignal suite 和背后的 SCU-TSC offline-to-online 框架。当前稿件中，Phase 与 CyclePlan 的角色不同：

- Phase benchmark 用于证明 `DeepSignal-Phase-4B-V1` 在单步控制中的 throughput-latency trade-off。
- CyclePlan benchmark 用于证明结构化完整周期计划、SFT、GRPO、constraint-aware reward 和 rollback evaluation 等 SCU-TSC 机制。
- 当前论文已有的 ablation 正文主要围绕 CyclePlan，因为完整 online SCU-TSC alignment loop 显式实例化在 CyclePlan 上。

这意味着本次 Phase 消融若加入论文，需要明确定位为：

```text
Phase-side deployment/control-chain ablation
```

而不是替代当前 CyclePlan-side SCU-TSC mechanism ablation。更稳妥的论文逻辑是：CyclePlan 消融回答“offline-to-online framework 为什么有效”，Phase 消融回答“Phase 控制链路中的模型适配、输出模板、状态输入、duration 执行和 fallback 对单步闭环效果有何影响”。

### 0.4 当前论文原文摘录

以下摘录来自 `trc_sections_draft.tex`，只保留与 Phase 消融 review 直接相关的原文；完整论文请直接查看源文件。

**Abstract 原文摘录**

```tex
Recent advances in large language models (LLMs) have opened a new direction for traffic signal control, yet practical deployment requires more than textual reasoning alone. A usable controller must generate executable decisions, satisfy signal constraints, and improve transportation performance under dynamic traffic conditions. This paper presents DeepSignal, an LLM-based traffic signal control suite developed by AIMSLaboratory and built on the SCU-TSC framework. SCU-TSC adopts an offline-to-online learning paradigm in which supervised fine-tuning (SFT) first establishes traffic-control priors and structured output patterns, after which SUMO-in-the-loop online reinforcement learning aligns model behavior with operational objectives. The released suite contains two task-specific models: DeepSignal-Phase-4B-V1 for single-step next-phase prediction and DeepSignal-CyclePlan-4B-V1 for full next-cycle green-time planning.
```

```tex
Under hold-out SUMO benchmarks, DeepSignal-Phase-4B-V1 achieves the highest throughput among the compared thinking models at 79.883 veh/5min, while DeepSignal-CyclePlan-4B-V1 reaches 100.0\% format success, the lowest average queue level (3.504 vehicles), the lowest average delay per vehicle (27.747 s), and the highest throughput (8.611 veh/min). A documented real-intersection deployment case further reports a 21\% reduction in cumulative congestion index relative to an optimized fixed-timing baseline.
```

**Introduction 原文摘录**

```tex
DeepSignal is the released traffic signal control model suite developed by AIMSLaboratory. SCU-TSC is the common offline-to-online training and alignment framework underlying that suite. Within DeepSignal, two task-specific models are released: DeepSignal-Phase-4B-V1 for single-step next-phase prediction and DeepSignal-CyclePlan-4B-V1 for next-cycle green-time planning.
```

```tex
The transportation problem addressed here is therefore not simply one of generating plausible textual advice. A practical controller must output executable decisions that satisfy signal constraints and improve traffic outcomes. To this end, SCU-TSC follows a two-stage offline-to-online learning paradigm. Supervised fine-tuning (SFT) first teaches traffic-control priors, structured output habits, and basic feasibility. Online reinforcement learning with SUMO in the loop then aligns model behavior with transportation objectives through environment feedback.
```

**DeepSignal Task Decomposition 原文摘录**

```tex
DeepSignal is organized as a two-model suite rather than as a single monolithic controller. The first model, \texttt{DeepSignal-Phase-4B-V1}, performs single-step next-phase prediction from the current traffic scene and signal context. Its action can be written as
\begin{equation}
a_t^{\mathrm{phase}} = (\hat{\phi}_{t+1}, \hat{g}_{t+1}),
\end{equation}
where $\hat{\phi}_{t+1}$ is the predicted next activated phase and $\hat{g}_{t+1}$ is its predicted duration. This task is useful when the decision target is the immediate next signal change.
```

**Prompt Protocols 原文摘录**

```tex
In DeepSignal, the prompt is treated as a structured control interface rather than as a free-form conversational instruction. Its role is to serialize observable traffic state, operational constraints, and task definition into a representation that can be consumed consistently during SFT, online RL, benchmark evaluation, and deployment. Accordingly, the protocol is designed around parsability and execution rather than around stylistic natural-language interaction.
```

```tex
For \texttt{DeepSignal-Phase-4B-V1}, the system prompt asks the model to predict the next activated phase and its duration directly from the current traffic scene. The output is intentionally constrained to a short deterministic pattern rather than an open-ended explanation, because the downstream benchmark only needs a valid pair $(\hat{\phi}_{t+1}, \hat{g}_{t+1})$.
```

**Experimental Design 原文摘录**

```tex
This section describes the experimental protocol used to evaluate the DeepSignal suite under a unified traffic-control setting. The suite is assessed through two complementary benchmarks. The first is the Phase benchmark, which evaluates \texttt{DeepSignal-Phase-4B-V1} on single-step next-phase prediction. The second is the CyclePlan benchmark, which evaluates \texttt{DeepSignal-CyclePlan-4B-V1} on executable next-cycle timing generation.
```

```tex
For both the Phase and CyclePlan benchmarks, each SUMO simulation lasts $60$~min. The first $5$~min are treated as warm-up and excluded from evaluation. All benchmark metrics are computed over the subsequent $20$~min interval:
\begin{equation}
\mathcal{T}_{\mathrm{eval}} = [5\text{ min}, 25\text{ min}].
\end{equation}
This protocol is adopted because single-intersection control may become contaminated by spillback from surrounding uncontrolled intersections over longer horizons, which makes the benchmark less stable and less interpretable.
```

**Compared Methods 原文摘录**

```tex
For the Phase benchmark, the compared methods are \texttt{DeepSignal-Phase-4B-V1}, \texttt{GPT-OSS-20B}, \texttt{Qwen3-30B-A3B}, \texttt{Qwen3-4B}, \texttt{LightGPT-8B-Llama3}, and the classical \textit{Max Pressure} controller. This benchmark evaluates whether a single-step LLM-based controller can achieve a favorable trade-off among traffic efficiency, congestion reduction, and response speed.
```

**Phase benchmark metrics 原文摘录**

```tex
For \texttt{DeepSignal-Phase-4B-V1}, the benchmark reports average saturation, average cumulative queue length, average throughput in veh/5min, and average response time.
```

```tex
Average throughput is reported in vehicles per $5$~min:
\begin{equation}
\mathrm{TH}_{\mathrm{phase}} = \frac{N_{\mathrm{pass}}}{|\mathcal{T}_{\mathrm{eval}}|/300},
\end{equation}
where $N_{\mathrm{pass}}$ is the number of vehicles that pass through the controlled intersection during $\mathcal{T}_{\mathrm{eval}}$.
```

**Phase Results 原文摘录**

```tex
Table~\ref{tab:main_phase} shows that \texttt{DeepSignal-Phase-4B-V1} achieves the highest throughput among the compared LLMs at $79.883$~veh/5min while maintaining a low response time of $2.131$~s. This is a favorable result for single-step control because it shows that the released Phase model does not merely produce fast decisions; it converts those decisions into strong discharge performance under the shared SUMO benchmark.
```

```tex
The Phase benchmark also reveals an important trade-off. \texttt{GPT-OSS-20B} achieves the lowest average saturation ($0.380$) and the lowest cumulative queue length ($14.088$~veh$\cdot$min), but it is substantially slower than \texttt{DeepSignal-Phase-4B-V1}. By contrast, \texttt{Qwen3-4B} is slightly faster than DeepSignal in response time, but its queue and throughput performance are clearly worse. Therefore, \texttt{DeepSignal-Phase-4B-V1} provides the most favorable throughput-latency trade-off among the compared LLMs, while still remaining competitive on congestion-related metrics.
```

```tex
The comparison with Max Pressure is also informative. Although Max Pressure is a strong classical adaptive baseline, \texttt{DeepSignal-Phase-4B-V1} surpasses it in average throughput and also yields lower cumulative queue length. This suggests that the released Phase model is not only competitive with other LLMs, but also capable of outperforming a recognized non-LLM adaptive controller under the current benchmark setting.
```

**Current Ablation Analysis 原文摘录**

```tex
The ablation analysis focuses on the CyclePlan model because the full online SCU-TSC alignment loop is instantiated explicitly for DeepSignal-CyclePlan-4B-V1. The first comparison, \textbf{w/o SFT}, isolates whether structured supervised initialization is necessary before online reinforcement alignment. The second comparison, \textbf{w/o GRPO}, isolates the value of SUMO-grounded online improvement beyond imitation alone. The remaining ablations probe the reward and evaluation mechanisms by removing constraint-aware reward, rollback-based same-start comparison, adaptive scaling, or the relative-baseline term.
```

```tex
The expected interpretation is straightforward. If removing SFT degrades format success and early-stage traffic stability, then offline structured imitation is a necessary precursor to stable online control. If removing GRPO degrades queue and throughput performance while leaving some structural validity intact, then online simulator feedback is the component that aligns the planner with transportation objectives. Likewise, degradation under \textbf{w/o constraint reward} or \textbf{w/o rollback} would support the claim that executability and fair same-start candidate comparison are integral parts of the CyclePlan instantiation rather than auxiliary engineering choices.
```

**Discussion / Limitations 原文摘录**

```tex
The results suggest that the effectiveness of DeepSignal comes from the interaction of a suite-level task decomposition and the SCU-TSC alignment logic rather than from model scale alone. First, the offline SFT stage gives the models a stable initialization for task-specific structured control. This reduces the burden of online exploration because the controller does not need to learn output syntax, phase order, and basic feasibility from scratch.
```

```tex
Several limitations of the present study should be acknowledged. First, the validation is still centered on microscopic simulation. Although this is appropriate for method development and controlled comparison, it does not eliminate the simulation-to-reality gap. Second, while the paper now reports both the Phase and CyclePlan benchmarks, the detailed online ablation evidence is still concentrated on the CyclePlan instantiation. Broader deployment-oriented evaluation would still benefit from more extensive comparison with traditional adaptive signal controllers in matched operational settings.
```

### 0.5 这些论文原文对本次 Phase 消融的影响

基于上述原文，Phase 消融 review 需要特别注意四点：

1. 论文已经明确说 prompt protocol 是 structured control interface，不是 free-form conversation。因此 `wo_fixed_template` 不能只当成普通 prompt ablation，而应解释为 structured interface / parsability / executability 的消融。
2. 论文已经把 Phase action 定义为 `(\hat{\phi}_{t+1}, \hat{g}_{t+1})`。因此 `wo_duration_prediction` 必须尽量只消融 `\hat{g}_{t+1}` 的作用，不能同时改变 phase prompt、parser 和 fallback，否则会偏离这个 action decomposition。
3. 论文当前主 ablation 是 CyclePlan-side mechanism ablation。Phase 消融应补充 suite-level 证据，但不宜声称证明 GRPO、rollback 或 CyclePlan reward design 的贡献。
4. 论文 benchmark 原口径是 60 min simulation、5 min warm-up、5--25 min evaluation window；如果 `sumo_test` 当前 Phase 消融采用 200 s warm-up 和 1800 s episode，需要在报告中明确这是新 benchmark 口径，或改回论文口径保持一致。

## 1. 结论摘要

当前消融实验的总体方向是合理的：以 `full` 作为完整 Phase 控制方案，对模型交通领域适配、输出模板、持续时间预测、状态输入丰富度、fallback 稳定性等关键组件做消融，能够覆盖 Phase 控制链路中的主要影响因素。

但当前设计仍存在几个会影响结论可信度的混杂变量：

- `wo_traffic_sft` 如果不是同一 base model 的未交通微调版本，就无法严格说明“交通 SFT 的贡献”，只能说明“替换成另一个通用模型后的差异”。
- `wo_fixed_template` 同时改变输出约束和解析策略时，会混淆“模板约束能力”和“parser 容错能力”。
- `wo_duration_prediction` 如果同时改成 phase-only prompt 和 fixed duration，会同时改变任务难度、输出格式和执行策略，不能纯粹归因于“持续时间预测”。
- `wo_rich_state` 需要明确删掉哪些状态字段，否则容易变成 prompt wording ablation，而不是 state information ablation。
- fallback 消融要区分“无动作后由 SUMO 固定配时继续运行”和“主动 fallback 策略接管”，否则 `wo_fallback` 的交通行为可能不明显。

因此，建议将当前消融定位为“Phase 控制链路组件消融”，并在正式出结果前把每个 variant 的唯一变量收紧。最终报告应以 paired delta 为主，而不是只报 weighted mean。

## 2. 测评目标

### 2.1 主目标

评估 DeepSignal Phase 单步控制方案中各组成部分对交通性能和执行稳定性的贡献。

待回答的问题：

1. 交通领域微调是否提升 Phase 决策质量？
2. 固定输出模板是否提升可解析性、可执行性和最终交通指标？
3. 模型预测持续时间是否优于固定持续时间策略？
4. richer state prompt 是否提供有效增益？
5. fallback wrapper 对部署稳定性和交通性能有多大贡献？

### 2.2 非目标

本阶段不应声称：

- 已评估 `CyclePlan` 或网络级协同控制。
- 已证明多路口联合控制能力。
- 已证明所有交通场景、所有流量分布下泛化有效。

当前 benchmark 会将每个目标 TLS 拆成单路口 episode 运行，因此更稳妥的表述是“单路口 Phase 闭环控制消融”。

## 3. 推荐测评口径

### 3.1 实验单位

最小实验单位建议定义为：

```text
variant x scenario x tls_id x seed
```

每个 episode 只控制一个目标 TLS，其他交通灯沿用 SUMO 原始配时或既定策略。这样可以减少多 TLS 之间的控制干扰，便于归因。

### 3.2 对照关系

所有消融都应以 `full` 为唯一主基线，并使用完全相同的：

- scenario
- tls_id
- seed
- warmup_seconds
- episode_seconds
- decision_interval
- metric_window_seconds
- target selection
- LLM serving 参数
- fallback 策略，除非该 variant 专门消融 fallback

推荐主表使用 paired comparison：

```text
delta = metric(variant, scenario, tls_id, seed) - metric(full, scenario, tls_id, seed)
```

交通指标中越小越好的指标报告负 delta 为提升；越大越好的指标报告正 delta 为提升。表格中应明确方向。

### 3.3 主指标

主交通指标：

- `average_queue_length`：平均排队长度。建议明确单位为米或车辆数，且和代码实现保持一致。
- `average_saturation`：平均饱和度。
- `ATT_s`：通过目标 TLS 车辆的平均旅行时间，单位秒。
- `throughput_vps`：目标 TLS 吞吐率，单位 vehicle/s。

主执行指标：

- `format_success_rate`：模型输出是否满足期望格式。
- `parse_success_rate`：输出是否能被解析为合法 action。
- `fallback_rate`：决策过程中使用 fallback 的比例。
- `apply_success_rate`：action 是否成功应用到 SUMO。
- `avg_think_time_s`：每次 LLM 触发的平均推理耗时。

### 3.4 指标层级

建议分三层报告：

1. **主交通表**：只放关键交通指标和相对 `full` 的 paired delta。
2. **执行稳定性表**：放 parse、fallback、apply、timeout、think time。
3. **分场景附表**：按 scenario 或 tls_id 展开，解释是否存在某些城市或复杂路口主导整体结果。

### 3.5 汇总与置信区间

推荐优先级：

1. 对 matched unit 做 paired bootstrap 95% CI。
2. 如果样本数较小，使用 paired t CI，并在报告中注明样本量。
3. 保留 weighted mean，但不要把它作为唯一证据。

权重可以使用 `inc_lanes_count`，但需要说明权重含义：它近似表示路口规模，而不是流量权重。若可能，建议增加以目标 TLS observed vehicle count 或 entered_total 为权重的敏感性分析。

## 4. 消融项逐项评审

### 4.1 `full`

定义：完整 Phase 模型设置，包括 rich state、严格中文 phase-duration 输出、模型预测 duration、固定 fallback。

评审意见：

- 适合作为主基线。
- 必须在 manifest 中记录所有控制参数，包括 duration clipping、rounding、trigger timing、timeout 和 fallback。
- `full` 不应只是一条模型名称，应是完整控制链路配置。

### 4.2 `wo_traffic_sft`

原始意图：替换交通微调模型，测试交通领域 SFT 是否有效。

主要风险：

- 如果替换模型不是同一 base checkpoint，则模型容量、预训练、指令能力、量化方式都会变成混杂变量。
- 如果 LM Studio 加载或服务条件不同，也可能影响 timeout 和 think time。

建议口径：

- 最严谨名称：`same_backbone_wo_traffic_sft`。
- 若没有同 backbone 模型，改称：`general_instruction_model`。
- 汇报中避免写“证明 SFT 有效”，改写为“交通适配模型相对通用指令模型表现更好”。

### 4.3 `wo_fixed_template`

原始意图：放松固定输出模板，测试结构化输出的重要性。

主要风险：

- 如果 prompt 变自由、parser 也变宽松，结果同时反映 prompt 约束和 parser 工程能力。
- 如果 parser 仍然严格，可能导致该组几乎全 fallback，交通指标会主要反映 fallback，而不是模型决策质量。

建议拆分：

- `wo_strict_template_strict_parser`：自由输出提示 + 严格解析。测试模板对输出合规性的影响。
- `wo_strict_template_robust_parser`：自由输出提示 + 宽松解析。测试 parser 补救能力。

报告口径：

- 主解释看 `format_success_rate` 和 `parse_success_rate`。
- 交通性能必须和 `fallback_rate` 联合解释。

### 4.4 `wo_duration_prediction`

原始意图：去掉模型持续时间预测，测试联合 phase-duration 决策的贡献。

主要风险：

- 如果同时改成 phase-only prompt，输出任务变简单了。
- 如果同时使用固定 30 秒，执行策略也变了。
- 因此结果不能纯归因于 duration prediction。

建议实现口径：

- 保持和 `full` 相同的 prompt 与 parser，让模型仍输出 phase 和 duration。
- controller 在执行前忽略模型 duration，统一替换为 fixed duration。
- 可以设置多个固定值做敏感性分析：`fixed_20`、`fixed_30`、`fixed_40`。

推荐报告问题：

```text
在相同 phase 决策能力下，模型预测 duration 是否优于固定 duration？
```

### 4.5 `wo_rich_state`

原始意图：减少状态输入，测试丰富状态和相位结构是否提升决策。

主要风险：

- 如果只改措辞，不删字段，不能说明状态信息贡献。
- 如果删掉相位-车道映射，模型可能无法知道相位语义，性能下降可能来自 action semantics 缺失，而不是交通状态缺失。

建议拆成状态层级：

- `state_minimal`：当前相位 + 可选相位。
- `state_traffic_only`：当前相位 + 可选相位 + 每相位 queue/pass。
- `state_rich`：再加相位-车道映射、车道列表和路口结构。

这样可以区分：

- traffic observation 是否有用。
- topology/phase semantics 是否有用。

### 4.6 `wo_fallback`

原始意图：测试执行 wrapper 对部署稳定性的贡献。

主要风险：

- 现有 fixed-time fallback 如果本质是空动作，那么 `fallback_policy=fixed_time` 和 `fallback_policy=none` 在交通行为上可能接近。
- 这会导致 fallback 消融交通指标不敏感。

建议：

- 保留 `wo_fallback` 作为执行稳定性消融。
- 若要测交通影响，增加 `fallback_policy=max_pressure` 或 `fallback_policy=last_valid_action`。
- 报告中区分 raw model success 和 deployed controller success。

## 5. 推荐实验矩阵

最小可发表矩阵：

| Variant | 目的 | 是否主表 |
|---|---|---|
| `full` | 完整方案 | 是 |
| `same_backbone_wo_traffic_sft` | 交通 SFT 贡献 | 是 |
| `wo_strict_template_strict_parser` | 固定模板对合规性的贡献 | 是 |
| `wo_duration_execution` | 持续时间执行贡献 | 是 |
| `state_traffic_only` | 交通观测贡献 | 是 |
| `state_minimal` | 低信息状态下限 | 附表 |
| `wo_fallback` | wrapper 稳定性 | 附表 |
| `fallback_max_pressure` | fallback 策略敏感性 | 附表 |

如果算力有限，优先跑：

```text
full
same_backbone_wo_traffic_sft
wo_strict_template_strict_parser
wo_duration_execution
state_traffic_only
```

## 6. 推荐场景与种子口径

### 6.1 Smoke test

Smoke test 只用于验证流程，不用于论文结论。

推荐：

```text
scenario = chengdu
seed = 0
variants = all variants
episode_seconds = shortened only if explicitly marked smoke
```

如果 smoke 只跑部分 variants，可能漏掉某些 controller mode 的实现错误。

### 6.2 正式实验

正式实验建议：

- scenarios：至少包含 `chengdu`、`cologne8`、`ingolstadt21`。
- seeds：至少 3 个，建议 5 到 10 个。
- tls_targets：固定，不在不同 variant 之间重新选择。
- episode_seconds：使用正式配置，不用 smoke window。
- warmup_seconds：所有 variant 完全一致。

如果运行成本过高，可以先做两阶段：

1. 全 variants x 全 scenarios x 3 seeds。
2. 对主结论相关 variants 扩展到 5 或 10 seeds。

## 7. 结果表建议

### 7.1 主表

主表建议字段：

| Variant | Avg Queue | Delta vs Full | Avg Saturation | Delta vs Full | ATT_s | Delta vs Full | Throughput | Delta vs Full |
|---|---:|---:|---:|---:|---:|---:|---:|---:|

每个 delta 附 95% CI。

### 7.2 执行表

执行表建议字段：

| Variant | Format Success | Parse Success | Fallback Rate | Apply Success | Timeout Rate | Avg Think Time |
|---|---:|---:|---:|---:|---:|---:|

### 7.3 诊断表

诊断表建议字段：

| Variant | Scenario | TLS | Queue Delta | ATT Delta | Parse Success | Fallback Rate |
|---|---|---|---:|---:|---:|---:|

诊断表用于发现：

- 某个复杂路口是否主导整体结果。
- 某个 variant 是否在特定场景崩溃。
- fallback 是否掩盖模型失败。

## 8. 汇报措辞建议

更稳妥的表述：

```text
我们将 Phase 控制链路拆成模型适配、输出约束、持续时间执行、状态输入和安全 fallback 五类组件，并在相同场景、相同种子、相同目标路口下做 paired ablation。主结果报告各 variant 相对 full 的 paired delta，并同时报告 parse/fallback/apply 指标，以区分模型决策质量和工程执行稳定性。
```

避免过度表述：

```text
本消融证明了交通 SFT 一定有效。
```

建议改为：

```text
在当前 benchmark 和同等控制链路下，交通适配模型相对通用指令模型获得更优交通指标；若使用同 backbone 未 SFT 模型，该结论可进一步解释为交通 SFT 的贡献。
```

## 9. 需要其他 Agent Review 的问题清单

请其他 agent 重点审查以下问题：

1. 每个 variant 是否只改变一个实验变量？
2. `wo_traffic_sft` 的 source model 是否与 `full` 同 backbone、同服务条件？
3. `wo_duration_prediction` 是否保持相同 prompt/parser，只在执行层忽略 duration？
4. `wo_fixed_template` 是否区分了 prompt 约束和 parser 容错？
5. `wo_rich_state` 是否真的删除了状态字段，而不是只改 prompt wording？
6. fallback 的定义是否会实际改变部署行为？
7. warmup、episode、decision interval 是否被统一记录且没有被 runner 静默覆盖？
8. 是否保存完整 manifest，包括 expanded models、variant knobs、环境变量、场景窗口、SUMO version、模型 id？
9. 主表是否使用 paired delta 和 CI，而不是只用全局 weighted mean？
10. 是否检查了每个 variant 的 parse/fallback 指标，避免 fallback 掩盖模型失败？

## 10. 最终建议

当前实验思路可以继续推进，但建议在正式跑全量实验前做一次口径收敛：

1. 把 variant 名称改成能准确表达变量的名称。
2. 每个 variant 保证只改一个变量。
3. 主结论采用 paired delta。
4. 交通指标和执行指标并列报告。
5. manifest 中完整记录所有影响控制行为的参数。

如果完成上述调整，这套 Phase 消融可以比较稳健地支撑“DeepSignal Phase 控制链路中各组件的贡献”这一层级的论文结论。
