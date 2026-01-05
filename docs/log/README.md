# Metrics Log

运行 benchmark 时，会生成一个汇总 CSV：`.sumo-data/logs/<run_id>.csv`（容器内为 `/srv/sumo-data/logs/<run_id>.csv`），
每行对应一次 episode 结束后（每个 tls_id）的指标结果：

- `average_saturation`
- `average_queue_length`
- `max_saturation`
- `max_queue_length`
- `mean_congestion_index`

这些文件是自动生成的（已在 `.gitignore` 里忽略），如需提交到仓库请手动 `git add -f`。
