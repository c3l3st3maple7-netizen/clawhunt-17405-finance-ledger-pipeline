"""Grading tests for Harbor task #17405 (财务中台 · 数据管道重构)."""
from __future__ import annotations

import ast
import importlib
import json
import os
import socket
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

TASK_ROOT = Path(__file__).resolve().parents[1]
WORKDIR = Path(os.environ.get("HARBOR_WORKDIR", TASK_ROOT / "solution")).resolve()
if str(WORKDIR) not in sys.path:
    sys.path.insert(0, str(WORKDIR))

ledger: Any = importlib.import_module("app.ledger")

REQUIRED_FILES = (
    "task.yaml", "instruction.md", "milestones.json", "README.md", "pyproject.toml",
    "starter/app/__init__.py", "starter/app/ledger.py",
    "solution/solve.sh", "solution/app/ledger.py",
    "tests/test_outputs.py", "scripts/run.sh", "scripts/validate_structure.py",
    "scripts/mutation_check.py", "scripts/run_milestones.py",
    "environment/README.md", "environment/requirements-dev.txt", "environment/check_env.py",
    "docs/SOURCES.md", "docs/audit_record.json", "docs/mutation_report.json",
    "docs/run-telemetry.jsonl", "docs/test-results.txt", "docs/dag.md",
    "docs/model-trial.md", "docs/anti-cheat-audit.md",
    ".github/workflows/ci.yml", ".gitignore",
)
TELEMETRY_FIELDS = ("milestone_id", "timestamp", "started_at", "finished_at",
                    "wait_ms", "tokens_in", "tokens_out", "agent_turns")
PUBLIC_SYMBOLS = ("init_db", "ingest", "rebuild", "period_totals", "reconcile", "get_checkpoint",
                  "IngestReport", "ALLOWED_CURRENCIES", "DIRECTIONS", "UNBALANCED", "MISSING_FIELD",
                  "UNKNOWN_CURRENCY", "BAD_AMOUNT", "EMPTY_LINES", "journal_entries", "rejects",
                  "checkpoints", "period_totals")
GATE_RUN = os.environ.get("HARBOR_GATE_RUN") == "1"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("network is disabled for this Harbor task")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _ts(y: int, m: int, d: int) -> float:
    return datetime(y, m, d, 12, 0, tzinfo=UTC).timestamp()


def _tx(raw_id: str, ext: str, event_time: float, amount: int = 10000, currency: str = "CNY",
        source: str = "bank", direction: str = "debit") -> dict[str, Any]:
    other = "credit" if direction == "debit" else "debit"
    return {
        "raw_id": raw_id, "source": source, "external_id": ext, "event_time": event_time, "currency": currency,
        "lines": [
            {"account": "cash", "direction": direction, "amount_cents": amount},
            {"account": "revenue", "direction": other, "amount_cents": amount},
        ],
    }


@pytest.fixture()
def conn() -> Any:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    c = ledger.init_db(path)
    yield c
    c.close()
    os.unlink(path)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


# -- package-level checks ----------------------------------------------------
def test_task_yaml_and_layout() -> None:
    meta = yaml.safe_load((TASK_ROOT / "task.yaml").read_text(encoding="utf-8"))
    assert meta["format"] == "harbor"
    assert str(meta["id"]) == "17405"
    for rel in REQUIRED_FILES:
        if GATE_RUN and rel == "docs/test-results.txt":
            continue
        assert (TASK_ROOT / rel).exists(), rel
    assert (os.stat(TASK_ROOT / "scripts" / "run.sh").st_mode & 0o777) == 0o755
    assert os.access(TASK_ROOT / "solution" / "solve.sh", os.X_OK)
    assert len((TASK_ROOT / "instruction.md").read_text(encoding="utf-8")) >= 300
    assert (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8").strip()


def test_milestones_dag() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in ms["milestones"]}
    assert len(nodes) >= 5 and {"M1", "M6"} <= set(nodes)
    for node in nodes.values():
        assert node["checkpoint"] and node["check"]
        assert all(dep in nodes for dep in node["depends_on"])
    derived_edges = {(dep, k) for k, v in nodes.items() for dep in v["depends_on"]}
    explicit_edges = {(e["from"], e["to"]) for e in ms["edges"]}
    assert explicit_edges == derived_edges, "edges must match depends_on"
    indeg = {k: len(v["depends_on"]) for k, v in nodes.items()}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    for k, v in nodes.items():
        for dep in v["depends_on"]:
            children[dep].append(k)
    stack = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                stack.append(nxt)
    assert visited == len(nodes)
    fields = " ".join(ms["telemetry"]["fields"]).lower()
    for need in ("milestone_id", "timestamp", "started_at", "finished_at", "wait_ms", "token"):
        assert need in fields, need
    assert ms["telemetry"]["log_path"] == "docs/run-telemetry.jsonl"


def test_telemetry_records() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    lines = [json.loads(line) for line in
             (TASK_ROOT / "docs" / "run-telemetry.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    ids = {m["id"] for m in ms["milestones"]}
    if not GATE_RUN:
        assert len(lines) == len(ids)
        assert {row["milestone_id"] for row in lines} == ids
    for row in lines:
        for field in TELEMETRY_FIELDS:
            assert field in row, field
        for field in ("tokens_in", "tokens_out", "agent_turns"):
            assert isinstance(row[field], int) and row[field] >= 0
        assert isinstance(row["wait_ms"], int) and row["wait_ms"] >= 0
        assert datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))


def test_mutation_report() -> None:
    report = json.loads((TASK_ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    assert report["mutants"] >= 3
    assert report["killed"] == report["mutants"] and report["kill_rate"] == 1.0
    assert all(r["status"] == "killed" for r in report["results"])
    assert len({r["label"] for r in report["results"]}) == report["mutants"]
    assert all(r.get("description") for r in report["results"])
    assert report.get("python", "").startswith("3.12")


def test_audit_record_schema() -> None:
    audit = json.loads((TASK_ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    assert audit["task_id"] == "17405"
    trial = audit["model_trial"]
    assert trial["status"] == "completed"
    assert trial["result"] == "passed"
    assert trial["run_at"]
    assert trial["duration_sec"] > 0
    assert trial["tokens_in"] > 0 and trial["tokens_out"] > 0
    assert "passed" in trial["pytest"]
    assert trial.get("notes")
    anti = audit["anti_cheat"]
    assert anti["status"] == "passed"
    assert len(anti["checks"]) >= 4
    assert all(c["result"] == "pass" and c["method"] for c in anti["checks"])


def test_sources_license() -> None:
    text = (TASK_ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据"):
        assert kw in text, kw


def test_instruction_documents_public_api() -> None:
    text = (TASK_ROOT / "instruction.md").read_text(encoding="utf-8")
    for sym in PUBLIC_SYMBOLS:
        assert sym in text, sym
    for phrase in ("Python 3.12", "HARBOR_WORKDIR", "UTC", "integer cents"):
        assert phrase in text, phrase


def test_environment_manifest() -> None:
    readme = (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8")
    req = (TASK_ROOT / "environment" / "requirements-dev.txt").read_text(encoding="utf-8")
    for kw in ("3.12", "sqlite3", "无网络", "no network"):
        assert kw in readme, kw
    for pkg in ("pytest", "ruff", "mypy", "PyYAML"):
        assert pkg.lower() in req.lower(), pkg
    ci = (TASK_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/run.sh" in ci and "3.12" in ci


def test_no_network_dependencies() -> None:
    mod = WORKDIR / "app" / "ledger.py"
    imports = _imports(mod)
    assert not imports & {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib"}
    assert "tests" not in mod.read_text(encoding="utf-8")


def test_starter_is_stub() -> None:
    stub = (TASK_ROOT / "starter" / "app" / "ledger.py").read_text(encoding="utf-8")
    assert "NotImplementedError" in stub
    for sym in ("def ingest", "def rebuild", "def reconcile", "class IngestReport"):
        assert sym not in stub


def test_test_results_artifact() -> None:
    if GATE_RUN:
        return
    text = (TASK_ROOT / "docs" / "test-results.txt").read_text(encoding="utf-8")
    assert "ALL GATES PASSED" in text
    assert "passed" in text
    assert "/workspace" not in text and "bounty-work" not in text
    assert "FAIL:" not in text


# -- solution behaviour: ingest & validation --------------------------------
def test_balanced_batch_accepted(conn: Any) -> None:
    report = ledger.ingest(conn, [_tx("r1", "tx-1", _ts(2026, 12, 5), 10000)], now=100.0)
    assert (report.accepted, report.entries, report.rejected, report.duplicates) == (1, 2, 0, 0)
    totals = ledger.period_totals(conn, "2026-12")
    assert totals["CNY"] == {"debit_cents": 10000, "credit_cents": 10000, "entry_count": 2}
    assert ledger.get_checkpoint(conn, "bank") == _ts(2026, 12, 5)


def test_multiline_entry_balanced_and_totals(conn: Any) -> None:
    rec = {
        "raw_id": "m1", "source": "bank", "external_id": "tx-m1", "event_time": _ts(2026, 12, 5),
        "currency": "CNY",
        "lines": [
            {"account": "cash", "direction": "debit", "amount_cents": 10000},
            {"account": "bank", "direction": "debit", "amount_cents": 5000},
            {"account": "revenue", "direction": "credit", "amount_cents": 15000},
        ],
    }
    report = ledger.ingest(conn, [rec], now=100.0)
    assert (report.accepted, report.entries, report.rejected) == (1, 3, 0)
    assert ledger.period_totals(conn, "2026-12")["CNY"] == {
        "debit_cents": 15000, "credit_cents": 15000, "entry_count": 3}


def test_idempotent_replay_same_batch(conn: Any) -> None:
    batch = [_tx("r1", "tx-1", _ts(2026, 12, 5)), _tx("r2", "tx-2", _ts(2026, 12, 6), 2500)]
    first = ledger.ingest(conn, batch, now=100.0)
    assert first.accepted == 2
    before = ledger.period_totals(conn, "2026-12")
    second = ledger.ingest(conn, batch, now=200.0)
    assert second.accepted == 0 and second.duplicates == 2 and second.entries == 0
    assert ledger.period_totals(conn, "2026-12") == before
    assert ledger.rebuild(conn) == 1
    assert ledger.period_totals(conn, "2026-12") == before


def test_duplicate_external_id_within_batch(conn: Any) -> None:
    batch = [_tx("r1", "tx-1", _ts(2026, 12, 5)), _tx("r2", "tx-1", _ts(2026, 12, 5), 9999)]
    report = ledger.ingest(conn, batch, now=100.0)
    assert report.accepted == 1 and report.duplicates == 1 and report.rejected == 0
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 10000


def test_duplicate_raw_id_across_batches(conn: Any) -> None:
    ledger.ingest(conn, [_tx("r1", "tx-1", _ts(2026, 12, 5))], now=100.0)
    again = ledger.ingest(conn, [_tx("r1", "tx-2", _ts(2026, 12, 6))], now=200.0)
    assert again.duplicates == 1 and again.accepted == 0
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 10000


def test_same_external_id_different_sources_are_independent(conn: Any) -> None:
    bank = ledger.ingest(conn, [_tx("b1", "tx-1", _ts(2026, 12, 5), 10000, source="bank")], now=100.0)
    erp = ledger.ingest(conn, [_tx("e1", "tx-1", _ts(2026, 12, 8), 7000, source="erp")], now=200.0)
    assert bank.accepted == 1 and erp.accepted == 1 and erp.duplicates == 0
    assert ledger.get_checkpoint(conn, "bank") == _ts(2026, 12, 5)
    assert ledger.get_checkpoint(conn, "erp") == _ts(2026, 12, 8)
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 17000


def test_get_checkpoint_unknown_source_none(conn: Any) -> None:
    assert ledger.get_checkpoint(conn, "missing") is None


def test_unbalanced_rejected(conn: Any) -> None:
    bad = {
        "raw_id": "r9", "source": "bank", "external_id": "tx-9", "event_time": _ts(2026, 12, 5),
        "currency": "CNY",
        "lines": [
            {"account": "cash", "direction": "debit", "amount_cents": 10000},
            {"account": "revenue", "direction": "credit", "amount_cents": 9000},
        ],
    }
    report = ledger.ingest(conn, [bad], now=100.0)
    assert report.rejected == 1 and report.reject_codes == ["UNBALANCED"]
    assert ledger.period_totals(conn, "2026-12") == {}
    row = conn.execute("SELECT code, detail FROM rejects WHERE raw_id = 'r9'").fetchone()
    assert row["code"] == "UNBALANCED" and "debit=10000" in row["detail"]
    assert ledger.get_checkpoint(conn, "bank") is None


def test_debit_only_entry_rejected_as_unbalanced(conn: Any) -> None:
    rec = {
        "raw_id": "d1", "source": "bank", "external_id": "tx-d1", "event_time": _ts(2026, 12, 5),
        "currency": "CNY",
        "lines": [{"account": "cash", "direction": "debit", "amount_cents": 100}],
    }
    report = ledger.ingest(conn, [rec], now=100.0)
    assert report.rejected == 1 and report.reject_codes == ["UNBALANCED"]
    assert "credit=0" in conn.execute("SELECT detail FROM rejects WHERE raw_id='d1'").fetchone()["detail"]


def test_zero_negative_and_bad_currency_rejected(conn: Any) -> None:
    zero = {
        "raw_id": "z1", "source": "bank", "external_id": "z-1", "event_time": _ts(2026, 12, 5),
        "currency": "CNY",
        "lines": [
            {"account": "cash", "direction": "debit", "amount_cents": 0},
            {"account": "revenue", "direction": "credit", "amount_cents": 0},
        ],
    }
    negative = _tx("n1", "n-1", _ts(2026, 12, 5), amount=-500)
    currency = _tx("c1", "c-1", _ts(2026, 12, 5), currency="BTC")
    empty = {"raw_id": "e1", "source": "bank", "external_id": "e-1", "event_time": _ts(2026, 12, 5),
             "currency": "CNY", "lines": []}
    report = ledger.ingest(conn, [zero, negative, currency, empty], now=100.0)
    assert report.rejected == 4 and report.accepted == 0
    assert report.reject_codes == ["BAD_AMOUNT", "BAD_AMOUNT", "UNKNOWN_CURRENCY", "EMPTY_LINES"]
    assert ledger.period_totals(conn, "2026-12") == {}


def test_validation_codes_missing_bad_time_direction_line_account(conn: Any) -> None:
    ts = _ts(2026, 12, 5)
    missing_lines = {"raw_id": "m1", "source": "bank", "external_id": "m-1", "event_time": ts,
                     "currency": "CNY"}
    missing_currency = {"raw_id": "m2", "source": "bank", "external_id": "m-2", "event_time": ts,
                        "currency": "", "lines": [{"account": "cash", "direction": "debit",
                                                   "amount_cents": 1}]}
    bad_time = {"raw_id": "t1", "source": "bank", "external_id": "t-1", "event_time": "abc",
                "currency": "CNY", "lines": [{"account": "cash", "direction": "debit",
                                              "amount_cents": 1}]}
    bad_direction = {"raw_id": "d1", "source": "bank", "external_id": "d-1", "event_time": ts,
                     "currency": "CNY", "lines": [
                         {"account": "cash", "direction": "sideways", "amount_cents": 100},
                         {"account": "revenue", "direction": "credit", "amount_cents": 100}]}
    bad_line = {"raw_id": "l1", "source": "bank", "external_id": "l-1", "event_time": ts,
                "currency": "CNY", "lines": ["not-a-dict"]}
    bad_account = {"raw_id": "a1", "source": "bank", "external_id": "a-1", "event_time": ts,
                   "currency": "CNY", "lines": [
                       {"account": "", "direction": "debit", "amount_cents": 100},
                       {"account": "revenue", "direction": "credit", "amount_cents": 100}]}
    report = ledger.ingest(conn, [missing_lines, missing_currency, bad_time, bad_direction, bad_line,
                                  bad_account], now=100.0)
    assert report.rejected == 6 and report.accepted == 0
    assert report.reject_codes == ["MISSING_FIELD", "MISSING_FIELD", "BAD_EVENT_TIME",
                                   "BAD_DIRECTION", "BAD_LINE", "BAD_ACCOUNT"]
    assert conn.execute("SELECT COUNT(*) AS n FROM journal_entries").fetchone()["n"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM rejects").fetchone()["n"] == 6


def test_bool_amount_rejected(conn: Any) -> None:
    rec = {"raw_id": "b1", "source": "bank", "external_id": "b-1", "event_time": _ts(2026, 12, 5),
           "currency": "CNY", "lines": [
               {"account": "cash", "direction": "debit", "amount_cents": True},
               {"account": "revenue", "direction": "credit", "amount_cents": True}]}
    report = ledger.ingest(conn, [rec], now=100.0)
    assert report.rejected == 1 and report.reject_codes == ["BAD_AMOUNT"]


def test_rejected_record_can_be_corrected_and_accepted(conn: Any) -> None:
    bad = _tx("r9", "tx-9", _ts(2026, 12, 5))
    bad["lines"][1]["amount_cents"] = 9999
    first = ledger.ingest(conn, [bad], now=100.0)
    assert first.rejected == 1
    good = _tx("r9", "tx-9", _ts(2026, 12, 5))
    second = ledger.ingest(conn, [good], now=200.0)
    assert second.accepted == 1 and second.rejected == 0
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 10000
    assert conn.execute("SELECT code FROM rejects WHERE raw_id='r9'").fetchone()["code"] == "UNBALANCED"


# -- solution behaviour: late arrival, checkpoint, rebuild, reconcile -------
def test_late_arrival_into_earlier_period_and_checkpoint(conn: Any) -> None:
    ledger.ingest(conn, [_tx("r1", "tx-1", _ts(2026, 12, 5), 10000)], now=100.0)
    late = ledger.ingest(conn, [_tx("r2", "tx-2", _ts(2026, 11, 30), 4000)], now=200.0)
    assert late.accepted == 1 and late.late == 1
    assert ledger.get_checkpoint(conn, "bank") == _ts(2026, 12, 5)
    assert ledger.period_totals(conn, "2026-11")["CNY"] == {
        "debit_cents": 4000, "credit_cents": 4000, "entry_count": 2}
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 10000
    older = ledger.ingest(conn, [_tx("r3", "tx-3", _ts(2026, 11, 20), 500)], now=300.0)
    assert older.late == 1
    assert ledger.get_checkpoint(conn, "bank") == _ts(2026, 12, 5)


def test_unordered_batch_late_counts_and_monotonic_checkpoint(conn: Any) -> None:
    batch = [
        _tx("r1", "tx-1", _ts(2026, 12, 5)),
        _tx("r2", "tx-2", _ts(2026, 12, 1)),
        _tx("r3", "tx-3", _ts(2026, 12, 8)),
        _tx("r4", "tx-4", _ts(2026, 12, 3)),
    ]
    report = ledger.ingest(conn, batch, now=100.0)
    assert report.accepted == 4 and report.late == 2
    assert ledger.get_checkpoint(conn, "bank") == _ts(2026, 12, 8)
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 40000


def test_period_boundary_utc(conn: Any) -> None:
    nov = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC).timestamp()
    dec = datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC).timestamp()
    report = ledger.ingest(conn, [_tx("r1", "tx-1", dec), _tx("r2", "tx-2", nov)], now=100.0)
    assert report.accepted == 2 and report.late == 1
    assert ledger.period_totals(conn, "2026-11")["CNY"]["debit_cents"] == 10000
    assert ledger.period_totals(conn, "2026-12")["CNY"]["debit_cents"] == 10000


def test_rebuild_matches_incremental(conn: Any) -> None:
    batch = [
        _tx("r1", "tx-1", _ts(2026, 12, 5), 10000),
        _tx("r2", "tx-2", _ts(2026, 12, 6), 2500),
        _tx("r3", "tx-3", _ts(2026, 11, 30), 4000),
    ]
    ledger.ingest(conn, batch, now=100.0)
    before = {p: ledger.period_totals(conn, p) for p in ("2026-11", "2026-12")}
    rebuilt = ledger.rebuild(conn)
    assert rebuilt == 2
    after = {p: ledger.period_totals(conn, p) for p in ("2026-11", "2026-12")}
    assert after == before


def test_rebuild_reflects_journal_delete(conn: Any) -> None:
    ledger.ingest(conn, [_tx("r1", "tx-1", _ts(2026, 12, 5), 10000),
                         _tx("r2", "tx-2", _ts(2026, 12, 6), 2500)], now=100.0)
    with conn:
        conn.execute("DELETE FROM journal_entries WHERE external_id = 'tx-2'")
    assert ledger.rebuild(conn) == 1
    assert ledger.period_totals(conn, "2026-12")["CNY"] == {
        "debit_cents": 10000, "credit_cents": 10000, "entry_count": 2}


def test_db_unique_line_constraint(conn: Any) -> None:
    ledger.ingest(conn, [_tx("r1", "tx-1", _ts(2026, 12, 5))], now=100.0)
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.execute(
            "INSERT INTO journal_entries (source, external_id, line_no, account, direction, "
            "amount_cents, currency, event_time, period, ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("bank", "tx-1", 0, "cash", "debit", 100, "CNY", _ts(2026, 12, 5), "2026-12", 1.0),
        )


def test_reconcile_balanced_per_currency(conn: Any) -> None:
    ledger.ingest(conn, [
        _tx("r1", "tx-1", _ts(2026, 12, 5), 10000, "CNY"),
        _tx("r2", "tx-2", _ts(2026, 12, 5), 1200, "USD"),
    ], now=100.0)
    rec = ledger.reconcile(conn, "2026-12")
    assert rec["balanced"] is True
    assert rec["difference_cents"] == {"CNY": 0, "USD": 0}
    assert rec["currencies"]["USD"]["debit_cents"] == 1200
    assert ledger.reconcile(conn, "2026-10")["balanced"] is True


def test_reconcile_unknown_period_is_empty(conn: Any) -> None:
    rec = ledger.reconcile(conn, "2026-10")
    assert rec == {"period": "2026-10", "currencies": {}, "difference_cents": {}, "balanced": True}


def test_reconcile_detects_difference(conn: Any) -> None:
    ledger.ingest(conn, [_tx("r1", "tx-1", _ts(2026, 12, 5), 10000)], now=100.0)
    with conn:
        conn.execute("UPDATE period_totals SET credit_cents = credit_cents - 1 WHERE period='2026-12'")
    rec = ledger.reconcile(conn, "2026-12")
    assert rec["balanced"] is False
    assert rec["difference_cents"] == {"CNY": 1}
