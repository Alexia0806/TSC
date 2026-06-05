# Phase Ablation Experiment Context

This document records the current design context for the Phase-side ablation experiments in `sumo_test`.
The goal is to produce reproducible ablation results first, then revise the paper based on the generated evidence.

## Scope

- Focus on the `Phase` single-step traffic signal control task.
- Reuse the existing `sumo_test` benchmark loop, SUMO session logic, metrics, and result writers.
- Do not implement or evaluate `CyclePlan` in this ablation stage.
- Keep the experiment runnable through a one-command shell script, consistent with the existing project scripts.

## Design Principle

The ablation framework should treat each ablation variant as a derived model entry.
The existing benchmark runner already supports `models x scenarios x seeds x tls_targets`, so the lowest-risk approach is:

1. Define ablation variants in a YAML file.
2. Expand each variant into a temporary `models.yaml` entry.
3. Call the existing `run_benchmark()` function.
4. Summarize the existing outputs into ablation-specific tables.

This avoids rewriting the simulation loop and keeps metric definitions aligned with current benchmark outputs.

## Proposed Entry Point

Main user command:

```bash
cd sumo_test
./scripts/run_phase_ablation.sh
```

Useful modes:

```bash
./scripts/run_phase_ablation.sh --smoke
./scripts/run_phase_ablation.sh --gui
./scripts/run_phase_ablation.sh --scenario chengdu
./scripts/run_phase_ablation.sh --seeds 0,1,2
./scripts/run_phase_ablation.sh --spec ablations_phase.yaml
```

The shell script should be a thin orchestration layer. The actual experiment logic should live in Python.

## Files To Add

### `sumo_test/scripts/run_phase_ablation.sh`

One-command launcher.

Responsibilities:

- Parse CLI flags such as `--spec`, `--run-id`, `--seeds`, `--scenario`, `--gui`, and `--smoke`.
- Set default paths and run IDs.
- Create log and output directories.
- Print the experiment configuration before running.
- Optionally call `select_targets`.
- Call `python -m deepsignal.cli run_ablation ...`.
- Print the final result directory and important result files.

### `sumo_test/ablations_phase.yaml`

Declarative experiment specification.

Expected shape:

```yaml
experiment_id: "phase_ablation_v1"
scenarios_path: "scenarios.yaml"
models_path: "models.yaml"
seeds: [0, 1, 2]

variants:
  - id: "full"
    source_model: "deepsignal_deployment"
    knobs:
      state_view: "rich"
      output_mode: "strict_cn_phase_duration"
      duration_mode: "predict"
      fallback_policy: "fixed_time"

  - id: "wo_traffic_sft"
    source_model: "qwen3-4b-instruct-2507"
    knobs:
      state_view: "rich"
      output_mode: "strict_cn_phase_duration"
      duration_mode: "predict"
      fallback_policy: "fixed_time"

  - id: "wo_fixed_template"
    source_model: "deepsignal_deployment"
    knobs:
      state_view: "rich"
      output_mode: "freeform_cn"
      duration_mode: "predict"
      fallback_policy: "fixed_time"

  - id: "wo_duration_prediction"
    source_model: "deepsignal_deployment"
    knobs:
      state_view: "rich"
      output_mode: "phase_only_cn"
      duration_mode: "fixed_30"
      fallback_policy: "fixed_time"

  - id: "wo_rich_state"
    source_model: "deepsignal_deployment"
    knobs:
      state_view: "lite"
      output_mode: "strict_cn_phase_duration"
      duration_mode: "predict"
      fallback_policy: "fixed_time"

smoke:
  scenarios: ["chengdu"]
  seeds: [0]
  variants: ["full", "wo_fixed_template", "wo_duration_prediction"]
```

### `sumo_test/deepsignal/ablation_runner.py`

Python-side ablation orchestration.

Responsibilities:

- Load `ablations_phase.yaml`.
- Load existing `models.yaml`.
- Find each variant's `source_model`.
- Clone each source model into a temporary model entry.
- Encode the variant in the model name, for example `deepsignal_deployment::full`.
- Inject ablation knobs into `model.params`.
- Write an expanded temporary model config under `.sumo-data/runs/<run_id>/config/expanded_models.yaml`.
- Call the existing `run_benchmark()` function.
- Generate `ablation_manifest.json`, `ablation_summary.csv`, and `ablation_summary.md`.

## Files To Modify

### `sumo_test/deepsignal/cli.py`

Add a new subcommand:

```bash
python -m deepsignal.cli run_ablation --spec ablations_phase.yaml
```

Suggested flags:

- `--spec`
- `--run-id`
- `--runs-root`
- `--gui`
- `--smoke`
- `--scenario-id`
- `--seeds`
- `--skip-select-targets`

### `sumo_test/deepsignal/runner.py`

Keep the benchmark loop unchanged as much as possible.

Required change:

- Update `_make_controller()` to pass ablation knobs from `model.params` into `PhaseDurationPromptController`.

Recommended cleanup:

- Stop forcibly resetting `warmup_seconds` and `episode_seconds` at the start of `run_benchmark()`, or guard that behavior behind an explicit option. Otherwise scenario-level experiment windows in `scenarios.yaml` are ignored.

### `sumo_test/deepsignal/controllers.py`

Make `PhaseDurationPromptController` configurable instead of creating many duplicated controller classes.

Suggested constructor parameters:

```python
PhaseDurationPromptController(
    model,
    fallback=fallback,
    state_view="rich",
    output_mode="strict_cn_phase_duration",
    duration_mode="predict",
    fallback_policy="fixed_time",
)
```

Suggested modes:

- `state_view=rich`: use the current full prompt context.
- `state_view=lite`: use a reduced state prompt.
- `output_mode=strict_cn_phase_duration`: require the existing strict Chinese phase-duration format.
- `output_mode=freeform_cn`: allow free-form Chinese text and extract phase/duration.
- `output_mode=phase_only_cn`: ask only for the next phase.
- `duration_mode=predict`: use the model-predicted duration.
- `duration_mode=fixed_30`: use a fixed 30-second duration.
- `fallback_policy=fixed_time`: use existing fixed-time fallback behavior.
- `fallback_policy=max_pressure`: use max-pressure fallback if needed.
- `fallback_policy=none`: no fallback action.

### `sumo_test/deepsignal/session.py`

Extend prompt context generation:

```python
get_tls_prompt_context(self, tls_id: str, profile: str = "rich")
```

Expected profiles:

- `rich`: current full prompt, including intersection description, phase-to-lane mapping, current phase, phase duration, and per-phase queue/pass counts.
- `lite`: reduced prompt, keeping only current phase, phase duration, selectable phases, and per-phase queue/pass counts.

This makes `wo_rich_state` a program-level ablation rather than just a wording change.

## Ablation Variants

### `full`

Complete Phase model setup. This is the main reference variant.

### `wo_traffic_sft`

Replace the traffic-tuned model with a general base or instruction model while keeping the same prompt and controller logic.
This tests whether traffic-domain fine-tuning matters.

### `wo_fixed_template`

Relax the strict output template.
This tests whether structured output is important for parseability and control performance.

### `wo_duration_prediction`

Ask the model to select only the next phase and set duration with a fixed rule, such as 30 seconds.
This tests whether joint phase-duration decision making contributes performance.

### `wo_rich_state`

Use a reduced state prompt.
This tests whether richer traffic state and phase structure improve decisions.

### Optional `wo_fallback`

Disable fallback behavior.
This tests how much deployment stability comes from the execution wrapper rather than the model alone.

## Existing Outputs To Reuse

The existing benchmark already writes the key files under `.sumo-data/runs/<run_id>/metrics/`:

- `scenario_tls_metrics.json`
- `control_metrics.csv`
- `traffic_step.csv`
- `timing.csv`
- `model_comparison.csv`
- `model_comparison_weighted.csv`
- `model_comparison_weighted.md`

The ablation layer should add:

- `ablation_manifest.json`
- `ablation_summary.csv`
- `ablation_summary.md`

## Metrics For Paper Tables

Primary traffic metrics:

- `average_queue_length`
- `average_saturation`
- `ATT_s`
- `throughput_vps`

Control and execution metrics:

- `format_success_rate`
- `parse_success_rate`
- `fallback_rate`
- `apply_success_rate`
- `avg_think_time_s`

Recommended reporting:

- Use `model_comparison_weighted.csv` for main traffic metrics.
- Use `control_metrics.csv` for execution metrics.
- Report mean and 95% confidence interval where available.

## Implementation Order

1. Add `ablations_phase.yaml`.
2. Add `ablation_runner.py`.
3. Add `run_ablation` to `cli.py`.
4. Extend `PhaseDurationPromptController` with ablation knobs.
5. Extend `session.get_tls_prompt_context()` with `rich/lite` profiles.
6. Add `scripts/run_phase_ablation.sh`.
7. Run smoke test on `chengdu`, seed `0`, variants `full`, `wo_fixed_template`, and `wo_duration_prediction`.
8. Run full ablation after smoke test passes.

## Smoke Test Command

```bash
cd sumo_test
./scripts/run_phase_ablation.sh --smoke
```

Expected smoke output:

- A run directory under `.sumo-data/runs/<run_id>/`.
- A metrics directory containing the existing benchmark outputs.
- An ablation summary file suitable for checking whether variant expansion and result parsing work.

