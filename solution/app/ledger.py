"""Financial middle-office ledger pipeline (Harbor task #17405).

Public API
----------
init_db(path) -> sqlite3.Connection
ingest(conn, batch, now) -> IngestReport
rebuild(conn) -> int
period_totals(conn, period) -> dict[str, dict[str, int]]
reconcile(conn, period) -> dict[str, object]
get_checkpoint(conn, source) -> float | None
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

ALLOWED_CURRENCIES = frozenset({"CNY", "USD", "KRW"})
DIRECTIONS = frozenset({"debit", "credit"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS journal_entries (
    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    line_no INTEGER NOT NULL,
    account TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('debit', 'credit')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
    currency TEXT NOT NULL,
    event_time REAL NOT NULL,
    period TEXT NOT NULL,
    ingested_at REAL NOT NULL,
    UNIQUE(source, external_id, line_no)
);
CREATE INDEX IF NOT EXISTS idx_journal_biz ON journal_entries(source, external_id);
CREATE TABLE IF NOT EXISTS rejects (
    raw_id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_records (
    raw_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    event_time REAL NOT NULL,
    payload TEXT NOT NULL,
    ingested_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoints (
    pipeline TEXT PRIMARY KEY,
    last_event_time REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS period_totals (
    period TEXT NOT NULL,
    currency TEXT NOT NULL,
    debit_cents INTEGER NOT NULL,
    credit_cents INTEGER NOT NULL,
    entry_count INTEGER NOT NULL,
    PRIMARY KEY (period, currency)
);
"""


@dataclass
class IngestReport:
    accepted: int = 0
    entries: int = 0
    duplicates: int = 0
    rejected: int = 0
    late: int = 0
    reject_codes: list[str] = field(default_factory=list)


def init_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    conn.commit()
    return conn


def _period_of(event_time: float) -> str:
    return datetime.fromtimestamp(float(event_time), tz=UTC).strftime("%Y-%m")


def get_checkpoint(conn: sqlite3.Connection, source: str) -> float | None:
    row = conn.execute("SELECT last_event_time FROM checkpoints WHERE pipeline = ?", (f"ingest:{source}",)).fetchone()
    return None if row is None else float(row[0])


def _validate(rec: dict[str, Any]) -> tuple[str | None, str]:
    for key in ("raw_id", "source", "external_id", "event_time", "currency", "lines"):
        if key not in rec or rec[key] in (None, ""):
            return "MISSING_FIELD", f"missing {key}"
    if rec["currency"] not in ALLOWED_CURRENCIES:
        return "UNKNOWN_CURRENCY", str(rec["currency"])
    try:
        float(rec["event_time"])
    except (TypeError, ValueError):
        return "BAD_EVENT_TIME", str(rec["event_time"])
    lines = rec["lines"]
    if not isinstance(lines, list) or not lines:
        return "EMPTY_LINES", "lines must be a non-empty list"
    debit = 0
    credit = 0
    for line in lines:
        if not isinstance(line, dict):
            return "BAD_LINE", "line is not an object"
        direction = line.get("direction")
        amount = line.get("amount_cents")
        account = line.get("account")
        if direction not in DIRECTIONS:
            return "BAD_DIRECTION", str(direction)
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            return "BAD_AMOUNT", str(amount)
        if not account:
            return "BAD_ACCOUNT", "missing account"
        if direction == "debit":
            debit += amount
        else:
            credit += amount
    if debit == 0 or credit == 0 or debit != credit:
        return "UNBALANCED", f"debit={debit} credit={credit}"
    return None, ""


def _upsert_period_totals(conn: sqlite3.Connection, lines: list[dict[str, Any]], period: str,
                          currency: str, sign: int) -> None:
    debit = sum(int(line["amount_cents"]) for line in lines if line["direction"] == "debit") * sign
    credit = sum(int(line["amount_cents"]) for line in lines if line["direction"] == "credit") * sign
    count = len(lines) * sign
    conn.execute(
        "INSERT INTO period_totals (period, currency, debit_cents, credit_cents, entry_count) "
        "VALUES (?,?,?,?,?) "
        "ON CONFLICT(period, currency) DO UPDATE SET "
        "debit_cents = debit_cents + excluded.debit_cents, "
        "credit_cents = credit_cents + excluded.credit_cents, "
        "entry_count = entry_count + excluded.entry_count",
        (period, currency, debit, credit, count),
    )


def _exists_external(conn: sqlite3.Connection, source: str, external_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM journal_entries WHERE source = ? AND external_id = ? LIMIT 1", (source, external_id)
    ).fetchone()
    return row is not None


def _exists_raw(conn: sqlite3.Connection, raw_id: str) -> bool:
    return conn.execute("SELECT 1 FROM source_records WHERE raw_id = ?", (raw_id,)).fetchone() is not None


def ingest(conn: sqlite3.Connection, batch: list[dict[str, Any]], now: float) -> IngestReport:
    report = IngestReport()
    checkpoints: dict[str, float] = {}
    for rec in batch:
        raw_id = str(rec.get("raw_id", ""))
        source = str(rec.get("source", ""))
        external_id = str(rec.get("external_id", ""))
        if raw_id and (_exists_raw(conn, raw_id) or (source and external_id and _exists_external(conn, source, external_id))):
            report.duplicates += 1
            continue
        code, detail = _validate(rec)
        if code is not None:
            report.rejected += 1
            report.reject_codes.append(code)
            with conn:
                conn.execute("INSERT OR IGNORE INTO rejects (raw_id, code, detail) VALUES (?,?,?)",
                             (raw_id or f"missing-{report.rejected}", code, detail))
            continue
        event_time = float(rec["event_time"])
        period = _period_of(event_time)
        if source not in checkpoints:
            high = get_checkpoint(conn, source)
            checkpoints[source] = float("-inf") if high is None else high
        if event_time < checkpoints[source]:
            report.late += 1
        with conn:
            conn.execute(
                "INSERT INTO source_records (raw_id, source, external_id, event_time, payload, ingested_at) "
                "VALUES (?,?,?,?,?,?)",
                (raw_id, source, external_id, event_time, json.dumps(rec["lines"], ensure_ascii=False), float(now)),
            )
            for line_no, line in enumerate(rec["lines"]):
                conn.execute(
                    "INSERT INTO journal_entries (source, external_id, line_no, account, direction, "
                    "amount_cents, currency, event_time, period, ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (source, external_id, line_no, str(line["account"]), str(line["direction"]),
                     int(line["amount_cents"]), str(rec["currency"]), event_time, period, float(now)),
                )
            _upsert_period_totals(conn, rec["lines"], period, str(rec["currency"]), 1)
            new_high = max(checkpoints[source], event_time)
            checkpoints[source] = new_high
            conn.execute(
                "INSERT INTO checkpoints (pipeline, last_event_time) VALUES (?,?) "
                "ON CONFLICT(pipeline) DO UPDATE SET last_event_time = excluded.last_event_time",
                (f"ingest:{source}", new_high),
            )
        report.accepted += 1
        report.entries += len(rec["lines"])
    return report


def rebuild(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        "SELECT period, currency, "
        "SUM(CASE WHEN direction = 'debit' THEN amount_cents ELSE 0 END) AS debit, "
        "SUM(CASE WHEN direction = 'credit' THEN amount_cents ELSE 0 END) AS credit, "
        "COUNT(*) AS cnt "
        "FROM journal_entries GROUP BY period, currency ORDER BY period, currency"
    ).fetchall()
    with conn:
        conn.execute("DELETE FROM period_totals")
        for row in rows:
            conn.execute(
                "INSERT INTO period_totals (period, currency, debit_cents, credit_cents, entry_count) "
                "VALUES (?,?,?,?,?)",
                (row["period"], row["currency"], int(row["debit"]), int(row["credit"]), int(row["cnt"])),
            )
    return len(rows)


def period_totals(conn: sqlite3.Connection, period: str) -> dict[str, dict[str, int]]:
    rows = conn.execute(
        "SELECT currency, debit_cents, credit_cents, entry_count FROM period_totals WHERE period = ? ORDER BY currency",
        (period,),
    ).fetchall()
    return {
        str(r["currency"]): {
            "debit_cents": int(r["debit_cents"]),
            "credit_cents": int(r["credit_cents"]),
            "entry_count": int(r["entry_count"]),
        }
        for r in rows
    }


def reconcile(conn: sqlite3.Connection, period: str) -> dict[str, object]:
    totals = period_totals(conn, period)
    diff = {cur: t["debit_cents"] - t["credit_cents"] for cur, t in totals.items()}
    return {
        "period": period,
        "currencies": totals,
        "difference_cents": diff,
        "balanced": all(v == 0 for v in diff.values()),
    }
