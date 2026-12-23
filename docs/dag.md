# 里程碑拆解与依赖图 · #17405

## 依赖图（Mermaid）

```mermaid
graph TD
  M1["M1 环境与表结构骨架<br/>python3 scripts/validate_structure.py"]
  M2["M2 幂等增量加载与去重<br/>pytest -k 'idempotent or duplicate'"]
  M3["M3 复式借贷校验与拒绝表<br/>pytest -k 'balance or reject'"]
  M4["M4 迟到流水与期间汇总<br/>pytest -k 'late or checkpoint'"]
  M5["M5 重放重建与对账<br/>pytest -k 'rebuild or reconcile'"]
  M6["M6 判分测试、变异、审计与文档<br/>sh scripts/run.sh"]
  M1 --> M2
  M2 --> M3
  M3 --> M4
  M4 --> M5
  M4 --> M6
  M5 --> M6
```

## 里程碑与检查点

| 里程碑 | 依赖 | 检查点 | 检查命令 | 估算（分钟） |
|---|---|---|---|---|
| M1 环境与表结构骨架 | — | task.yaml / instruction.md / validate_structure.py 通过 | `python3 scripts/validate_structure.py` | 90 |
| M2 幂等增量加载与去重 | M1 | 重复批次重放 accepted=0、duplicates=n，账目无变化；同批与跨批重复均被去重 | `python3 -m pytest tests/test_outputs.py -k 'idempotent or duplicate' -q` | 90 |
| M3 复式借贷校验与拒绝表 | M2 | UNBALANCED、零/负/布尔金额、未知币种、缺失字段、坏方向/坏行/坏账户均按错误码拒收并落 rejects | `python3 -m pytest tests/test_outputs.py -k 'balance or reject' -q` | 90 |
| M4 迟到流水与期间汇总 | M3 | 迟到流水入正确 UTC 期间、period_totals 更新、checkpoint 单调不回退、无序批次 late 正确 | `python3 -m pytest tests/test_outputs.py -k 'late or checkpoint' -q` | 90 |
| M5 重放重建与对账 | M4 | rebuild 与增量逐分一致并反映 journal 变动；reconcile 分币种平衡并能检出差异 | `python3 -m pytest tests/test_outputs.py -k 'rebuild or reconcile' -q` | 90 |
| M6 判分测试、变异、审计与文档 | M4, M5 | 空提交失败、参考解通过、6/6 变异被杀、ruff/mypy 0 | `sh scripts/run.sh` | 150 |

依赖边（6 条）：M1→M2, M2→M3, M3→M4, M4→M5, M4→M6, M5→M6（与 `milestones.json` 的 `edges` 一致）。

## 遥测记录

`scripts/run_milestones.py` 按拓扑序回放每个里程碑的检查命令，并写出 `docs/run-telemetry.jsonl`，
每行包含 `milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns`。
