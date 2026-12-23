# 任务：财务中台对账管道重构（Harbor 任务环境 #17405）

## 背景
财务中台的旧管道每天全量重跑：同一个外部流水号会重复入账，借贷不平的单据被悄悄写入，迟到三天的银行流水要么丢失要么把已关账期间改乱，出了问题也没法重放核对。团队要把它重构成可审计的增量管道，并把这套要求做成可复现的 Harbor 工程环境。

## 目标（交付的参考解须全部满足）
1. **增量加载** `ingest(conn, batch, now)`：按 `(source, external_id)` 幂等去重（同时按 `raw_id` 去重），重复记录计入 `duplicates` 且不改变账目。
2. **复式借贷校验**：同一笔业务分录借方合计必须等于贷方合计，不平整笔进入 `rejects` 表（`code=UNBALANCED`），金额必须是分（integer cents）且大于 0。
3. **迟到流水**（`event_time` 早于该 `source` 的 checkpoint 高水位）标记 `late`，仍入正确的会计期间，并重算 `period_totals`。
4. **checkpoint 高水位单调不回退**；`rebuild(conn)` 从 `journal_entries` 全量重算 `period_totals`，结果必须与增量结果逐分一致。
5. **对账** `reconcile(conn, period)` 返回借贷合计与平衡标志；输入校验覆盖负金额、零金额、缺少币种、未知期间。

## 运行环境约定
- Python 3.12（3.12.x），**仅标准库 + sqlite3**（SQLite 单文件财务库）；无网络访问，无第三方 SDK，无 GPU。
- 交付目录 `app/`（包内模块 `app/ledger.py`）；`HARBOR_WORKDIR` 指向提交根目录。
- 金额统一用整数分（`cents`）；时间戳用 Unix 秒（`float`）；期间按 UTC 计算为 `YYYY-MM`；时区无关。
- 运行期配置只读环境变量；代码内不得出现任何真实凭证、真实个人数据或生产数据。
- 判分工具：`pytest`（另需 `ruff`、`mypy` 0 错误，见 `environment/requirements-dev.txt`）。

## 公共接口（必须逐字实现下列名称与签名）

### 常量
- `ALLOWED_CURRENCIES = frozenset({"CNY", "USD", "KRW"})`
- `DIRECTIONS = frozenset({"debit", "credit"})`

### 数据库与表结构（SQLite，`init_db` 幂等 `CREATE TABLE IF NOT EXISTS`）
- `init_db(path: str) -> sqlite3.Connection`：打开/创建数据库，设置 `row_factory = sqlite3.Row`，建立下列表：
  - `journal_entries(entry_id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, external_id TEXT NOT NULL, line_no INTEGER NOT NULL, account TEXT NOT NULL, direction TEXT NOT NULL CHECK(direction IN ('debit','credit')), amount_cents INTEGER NOT NULL CHECK(amount_cents > 0), currency TEXT NOT NULL, event_time REAL NOT NULL, period TEXT NOT NULL, ingested_at REAL NOT NULL, UNIQUE(source, external_id, line_no))`
  - `rejects(raw_id TEXT PRIMARY KEY, code TEXT NOT NULL, detail TEXT NOT NULL)`
  - `source_records(raw_id TEXT PRIMARY KEY, source TEXT NOT NULL, external_id TEXT NOT NULL, event_time REAL NOT NULL, payload TEXT NOT NULL, ingested_at REAL NOT NULL)`
  - `checkpoints(pipeline TEXT PRIMARY KEY, last_event_time REAL NOT NULL)`（`pipeline` 键为 `"ingest:{source}"`）
  - `period_totals(period TEXT NOT NULL, currency TEXT NOT NULL, debit_cents INTEGER NOT NULL, credit_cents INTEGER NOT NULL, entry_count INTEGER NOT NULL, PRIMARY KEY (period, currency))`

### 返回类型
`@dataclass class IngestReport:`
`accepted: int = 0`、`entries: int = 0`、`duplicates: int = 0`、`rejected: int = 0`、`late: int = 0`、`reject_codes: list[str] = field(default_factory=list)`

### 接口
- `get_checkpoint(conn, source: str) -> float | None`：读 `checkpoints` 的 `ingest:{source}`，不存在返回 `None`。
- `ingest(conn, batch: list[dict], now: float) -> IngestReport`：逐条处理 `batch`（按列表顺序）：
  1. `raw_id = str(rec.get("raw_id", ""))`、`source = str(rec.get("source", ""))`、`external_id = str(rec.get("external_id", ""))`。
     **去重**：若 `raw_id` 非空且（`raw_id` 已存在于 `source_records`，或 `source` 与 `external_id` 非空且 `(source, external_id)` 已存在于 `journal_entries`）→ `duplicates += 1`，跳过该记录（不改任何表）。曾被拒收的记录不算重复。
  2. **校验**（按以下顺序返回第一个失败码）：
     - `MISSING_FIELD`：`raw_id` / `source` / `external_id` / `event_time` / `currency` / `lines` 任一缺失、为 `None` 或为 `""`；
     - `UNKNOWN_CURRENCY`：`currency` 不在 `ALLOWED_CURRENCIES`；
     - `BAD_EVENT_TIME`：`event_time` 不能转成 `float`；
     - `EMPTY_LINES`：`lines` 不是列表或为空；
     - 逐行（`lines` 顺序）：`BAD_LINE`（不是 dict）→ `BAD_DIRECTION`（`direction` 不是 `debit`/`credit`）→ `BAD_AMOUNT`（`amount_cents` 不是 `int`、是 `bool`、或 `<= 0`）→ `BAD_ACCOUNT`（`account` 缺失或为空）；
     - `UNBALANCED`：`debit == 0` 或 `credit == 0` 或 `debit != credit`，`detail` 为 `f"debit={debit} credit={credit}"`。
     拒收时：`rejected += 1`、`reject_codes.append(code)`、以 `INSERT OR IGNORE` 写入 `rejects(raw_id or f"missing-{rejected}", code, detail)`；不写 `journal_entries` / `period_totals` / `source_records` / `checkpoints`。
  3. **入账**：`period = datetime.fromtimestamp(float(event_time), tz=UTC).strftime("%Y-%m")`。若 `event_time < 当前该 source 高水位`（无高水位视为 `-inf`）→ `late += 1`。写入 `source_records`（`payload=json.dumps(lines, ensure_ascii=False)`，`ingested_at=now`）；逐行写入 `journal_entries`（`line_no` 从 0 起）；对 `period_totals` 按 `(period, currency)` 做 upsert 累加（`debit_cents` 加借方合计、`credit_cents` 加贷方合计、`entry_count` 加行数）；`new_high = max(高水位, event_time)` 写入 `checkpoints`（单调不回退）；`accepted += 1`、`entries += len(lines)`。
  4. 返回 `IngestReport`。
- `rebuild(conn) -> int`：清空 `period_totals`，从 `journal_entries` 按 `(period, currency)` 分组重算 `SUM(debit)`、`SUM(credit)`、`COUNT(*)` 并写入；返回写入的 `(period, currency)` 行数。
- `period_totals(conn, period: str) -> dict[str, dict[str, int]]`：返回 `{currency: {"debit_cents": int, "credit_cents": int, "entry_count": int}}`（按 currency 排序）；无数据返回 `{}`。
- `reconcile(conn, period: str) -> dict[str, object]`：返回 `{"period": period, "currencies": period_totals(conn, period), "difference_cents": {cur: debit_cents - credit_cents}, "balanced": 所有差值为 0（空期间为 True）}`。

## 判分
```sh
HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v
```
判分包含：结构检查（task.yaml / 里程碑 DAG / 遥测记录 / 审计记录 / 来源授权）、参考解全量通过、空提交必须失败、变异测试（3 个以上语义变异体全部被杀）、`ruff` 与 `mypy` 0 错误。

## 交付物
- `app/ledger.py`：完整实现上述接口与表结构（仅标准库）。
- `tests/test_outputs.py`：判分测试。
- `scripts/run.sh`：一键 gates（`100755`）。
- `docs/`：`test-results.txt`、`mutation_report.json`、`run-telemetry.jsonl`、`audit_record.json`、`SOURCES.md`。
- `milestones.json`：里程碑拆解、依赖边与各里程碑检查点。
