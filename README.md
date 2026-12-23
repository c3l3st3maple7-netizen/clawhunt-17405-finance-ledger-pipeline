# Harbor 任务环境 · #17405 财务中台对账管道重构

- 类型：数据管道重构 · 领域：财务中台 · 难度：expert · 超长程（Ultra Long Horizon，估算 18h / 72h 窗口）
- 运行时：Python 3.12.16 + SQLite（标准库 `sqlite3` 单文件），**无网络、无第三方运行期依赖**
- 入口：`sh scripts/run.sh`（结构校验 → 空提交必失败 → 参考解注入 → 变异测试 → 参考解 pytest -v → ruff → mypy）

## 目录（1:1 文件清单）

| 路径 | 说明 |
|---|---|
| `task.yaml` | Harbor 任务定义（id=17405、expert、harbor、grading 开关） |
| `instruction.md` | 完整任务说明（背景、目标、环境约定、逐字公共接口、判分、交付物） |
| `milestones.json` | 6 个里程碑拆解、`depends_on` + 显式 `edges`（6 条）、每里程碑检查点/检查命令、遥测字段与 `log_path` |
| `docs/dag.md` | 依赖图（Mermaid）+ 里程碑检查点表 |
| `environment/README.md` | 运行时/网络/依赖说明与复现步骤 |
| `environment/requirements-dev.txt` | 仅判分工具：`pytest>=8`、`ruff>=0.5`、`mypy>=1.10`、`PyYAML>=6.0` |
| `environment/check_env.py` | 运行时自检（Python ≥ 3.12、sqlite ≥ 3.35、关键文件齐全） |
| `starter/app/ledger.py` | 空提交骨架（192 字节，仅 `NotImplementedError` 桩） |
| `solution/solve.sh` + `solution/app/ledger.py` | 参考解注入脚本与完整参考实现（250 行） |
| `tests/test_outputs.py` | 判分测试 **33 条**（包级检查 + 行为/边界/对抗性用例） |
| `scripts/run.sh` | 一键 gates（`100755`），结果写入 `docs/test-results.txt`（已脱敏绝对路径） |
| `scripts/validate_structure.py` | 结构/DAG/遥测/审计/变异/反作弊静态校验 |
| `scripts/mutation_check.py` | 变异测试：6 个语义变异体全部被杀 → `docs/mutation_report.json` |
| `scripts/run_milestones.py` | 按拓扑序回放里程碑检查并写 `docs/run-telemetry.jsonl` |
| `docs/SOURCES.md` | 来源与授权说明（原创、AI 训练与评测授权、许可、零真实数据） |
| `docs/audit_record.json` | 模型试做（completed/passed）与反作弊审计（4 项 pass）结构化记录 |
| `docs/model-trial.md` / `docs/anti-cheat-audit.md` | 试做与反作弊审计的文字记录 |
| `docs/test-results.txt` | 最近一次 `sh scripts/run.sh` 的原始输出 |
| `docs/mutation_report.json` | 最近一次变异测试结果（6/6 killed, kill_rate 1.0） |
| `docs/run-telemetry.jsonl` | 6 个里程碑的 8 字段遥测记录 |
| `.github/workflows/ci.yml` | GitHub Actions：Python 3.12 上跑 `environment/check_env.py` + `sh scripts/run.sh` + 遥测回放 |
| `.gitignore` | 排除缓存、venv、临时 DB |

## 复现（干净环境）

```sh
python3 -m venv .venv && . .venv/bin/activate
python -m pip install -r environment/requirements-dev.txt
python environment/check_env.py
sh scripts/run.sh
```

## 实测结果（Python 3.12.16，见 `docs/test-results.txt`）

- 结构校验：`ok: true`（6 milestones / 6 dag_edges / acyclic / mutants 6 / telemetry_rows 6）
- 空提交：退出码非 0 — `11 passed, 22 errors`
- 参考解：`33 passed in 0.13s`
- 变异测试：**6/6 killed，kill_rate 1.0**（duplicate_check_disabled、unbalanced_accepted、late_not_flagged、checkpoint_overwrite、currency_check_disabled、reconcile_always_balanced）
- `ruff`：`All checks passed!` · `mypy`：`Success: no issues found in 2 source files`
- 模型试做（独立实现，仅依据 `instruction.md`）：全量 **33 passed**（tokens 估算 in 1374 / out 2065，见 `docs/audit_record.json`）

## 验收标准（AC）1:1 对照

| # | 验收标准 | 交付物 / 机制 | 测试 / 证据 |
|---|---|---|---|
| 1 | Harbor 任务环境：说明、环境、参考解、判分测试齐全，环境可稳定复现 | `task.yaml`、`instruction.md`、`environment/`、`solution/`、`tests/`、`scripts/run.sh`（100755） | `test_task_yaml_and_layout`、`test_environment_manifest`、`test_instruction_documents_public_api`；`sh scripts/run.sh` |
| 2 | 参考解通过判分，空提交不通过 | `solution/solve.sh` 注入参考实现；starter 仅桩 | `scripts/run.sh` 第 2/7 步（空提交 11 passed, 22 errors）与第 5/7 步（33 passed） |
| 3 | 测试经变异测试验证并附结果 | `scripts/mutation_check.py` 6 个语义变异体 → `docs/mutation_report.json` | `test_mutation_report`（mutants 6, killed 6, kill_rate 1.0，含每个变异体失败用例） |
| 4 | 附里程碑拆解、依赖图、各里程碑检查点 | `milestones.json`（6 里程碑 + 6 条显式 `edges`）、`docs/dag.md`（Mermaid）、`docs/run-telemetry.jsonl` | `test_milestones_dag`、`test_telemetry_records`、`scripts/run_milestones.py` 全部 exit 0 |
| 5 | 交付前完成一次模型试做与反作弊审计并附记录 | `docs/audit_record.json`、`docs/model-trial.md`、`docs/anti-cheat-audit.md` | `test_audit_record_schema`（status completed/passed、tokens、4 项检查全 pass） |
| 6 | 附来源与授权说明 | `docs/SOURCES.md` | `test_sources_license`（原创/AI 训练/授权/许可/不含任何真实生产数据） |

## 任务实现摘要（参考解 · `app/ledger.py`）

- 表：`journal_entries`（`UNIQUE(source, external_id, line_no)`、`CHECK(direction IN ('debit','credit'))`、`CHECK(amount_cents > 0)`）、`rejects`、`source_records`、`checkpoints`、`period_totals`（`PRIMARY KEY(period, currency)`）。
- `ingest`：先按 `raw_id`/`(source, external_id)` 去重 → 按 `MISSING_FIELD` → `UNKNOWN_CURRENCY` → `BAD_EVENT_TIME` → `EMPTY_LINES` → 逐行 `BAD_LINE`/`BAD_DIRECTION`/`BAD_AMOUNT`/`BAD_ACCOUNT` → `UNBALANCED` 校验并入 `rejects` → 入账（UTC `YYYY-MM` 期间、`line_no` 从 0、`period_totals` upsert、`checkpoints` 高水位 `max(prev, event_time)` 单调不回退、低于高水位计 `late`）。
- `rebuild`：清空并由 `journal_entries` 按 `(period, currency)` 全量重算，返回行数。
- `period_totals(conn, period)`：`{currency: {debit_cents, credit_cents, entry_count}}`。
- `reconcile`：`{"period", "currencies", "difference_cents": {cur: debit-credit}, "balanced": 全零或空}`。

## 已知范围与限制

- 本任务为离线环境（SQLite 单文件、无网络），不含银行/ERP 真实接口对接、税务计算或在线迁移停机窗口。
- 仅提供 Python 3.12 目标环境（CI 与本地均为 3.12.x）。
