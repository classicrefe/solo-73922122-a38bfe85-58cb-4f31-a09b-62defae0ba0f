"""SQLite 持久化层：建表、连接、资格核对与报失提醒。

设计要点：
- features.ever_published 一旦置 1 永不回退（撤下只改 is_public），
  公开过的类别永久退出认领核对。
- 每件失物、每份认领的特征类别唯一；补报按 (claim_id, category) 覆盖。
- returns.item_id 唯一，保证一件失物只能交还一次。
- 报失单固定两类特征，不绑定失物号；提醒按“当前公告同时命中这两类”物化，
  撤下即失效，重新公布生成新提醒号；无关线索变化不生成新提醒。
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterable, Iterator

DEFAULT_DB_PATH = os.environ.get(
    "LOST_AND_FOUND_DB", os.path.join("data", "lostandfound.db")
)

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS lost_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    description   TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    returned_at   TEXT,
    returned_claim_id INTEGER
);

CREATE TABLE IF NOT EXISTS features (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id        INTEGER NOT NULL REFERENCES lost_items(id),
    category       TEXT NOT NULL,
    value          TEXT NOT NULL,
    ever_published INTEGER NOT NULL DEFAULT 0,
    is_public      INTEGER NOT NULL DEFAULT 0,
    published_at   TEXT,
    unpublished_at TEXT,
    UNIQUE(item_id, category)
);

CREATE TABLE IF NOT EXISTS claims (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id    INTEGER NOT NULL REFERENCES lost_items(id),
    claimant   TEXT NOT NULL,
    contact    TEXT,
    note       TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claim_features (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id   INTEGER NOT NULL REFERENCES claims(id),
    category   TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(claim_id, category)
);

CREATE TABLE IF NOT EXISTS returns (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id             INTEGER NOT NULL UNIQUE REFERENCES lost_items(id),
    claim_id            INTEGER NOT NULL REFERENCES claims(id),
    matched_count       INTEGER NOT NULL,
    required_count      INTEGER NOT NULL,
    returned_at         TEXT NOT NULL,
    claimant            TEXT NOT NULL
);

-- 报失单：旅客不知失物号，凭报失号查询；固定绑两类特征（类别 + 值）。
CREATE TABLE IF NOT EXISTS reports (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    report_no        TEXT NOT NULL UNIQUE,
    claimant         TEXT NOT NULL,
    contact          TEXT,
    category_a       TEXT NOT NULL,
    value_a          TEXT NOT NULL,
    category_b       TEXT NOT NULL,
    value_b          TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

-- 提醒：同一报失单对同一失物同一时刻至多一条有效提醒（偏唯一索引保证）；
-- 失效后保留历史行，重新命中时另插入新行，因此提醒号会变化。
-- 提醒的公开特征在查询时按失物当前公开项实时生成，无关线索变动不改提醒号。
CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id   INTEGER NOT NULL REFERENCES reports(id),
    item_id     INTEGER NOT NULL REFERENCES lost_items(id),
    created_at  TEXT NOT NULL,
    cleared_at  TEXT,               -- 线索撤下/交还后失效
    read_at     TEXT                -- 旅客逐条确认已读
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_active_unique
    ON alerts(report_id, item_id) WHERE cleared_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_alerts_report ON alerts(report_id, cleared_at);
CREATE INDEX IF NOT EXISTS idx_alerts_item ON alerts(item_id, cleared_at);
"""

# 答对多少类“从未公开”的特征才具备交还资格
REQUIRED_MATCHED_CATEGORIES = 2


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DEFAULT_DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: str | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def normalize(text: str) -> str:
    """特征类别/值统一去首尾空白后原样比较（大小写敏感）。"""
    return text.strip()


def count_never_published_matches(conn: sqlite3.Connection, claim_id: int) -> int:
    """认领特征中，与失物特征同类别同值、且该类别从未公开过的类别数。"""
    row = conn.execute(
        """
        SELECT COUNT(*) AS n
        FROM claim_features cf
        JOIN features f
          ON f.item_id = (SELECT item_id FROM claims WHERE id = ?)
         AND f.category = cf.category
         AND f.value = cf.value
         AND f.ever_published = 0
        WHERE cf.claim_id = ?
        """,
        (claim_id, claim_id),
    ).fetchone()
    return int(row["n"])


def is_eligible(matched: int) -> bool:
    return matched >= REQUIRED_MATCHED_CATEGORIES


def public_feature_rows(conn: sqlite3.Connection, item_id: int) -> Iterable[sqlite3.Row]:
    return conn.execute(
        "SELECT category, value FROM features WHERE item_id = ? AND is_public = 1 "
        "ORDER BY category",
        (item_id,),
    ).fetchall()


@contextmanager
def write_txn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """立即拿写锁的事务：公告变更与提醒物化必须原子完成。"""
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


# ---------- 报失提醒 ----------

def report_no_for(new_id: int) -> str:
    """对外报失号：固定前缀 + 6 位序号，便于口述登记。"""
    return f"R{new_id:06d}"


def alert_no_for(alert_id: int) -> str:
    return f"A{alert_id:06d}"


def matching_item_ids(conn: sqlite3.Connection, report: sqlite3.Row) -> set[int]:
    """当前公告同时包含报失单两类特征且值都相符的失物（仍在库、未交还）。

    两类必须落在同一件失物上；只要其中一类未公开或值不符，就不算命中。
    """
    row = conn.execute(
        """
        SELECT i.id
        FROM lost_items i
        JOIN features fa ON fa.item_id = i.id AND fa.is_public = 1
             AND fa.category = ? AND fa.value = ?
        JOIN features fb ON fb.item_id = i.id AND fb.is_public = 1
             AND fb.category = ? AND fb.value = ?
        WHERE i.returned_at IS NULL
        """,
        (report["category_a"], report["value_a"],
         report["category_b"], report["value_b"]),
    ).fetchall()
    return {r["id"] for r in row}


def publish_alert(conn: sqlite3.Connection, report_id: int, item_id: int,
                  now: str) -> None:
    """在写事务内保证同一报失单/失物只有一条有效提醒。"""
    conn.execute(
        "INSERT INTO alerts (report_id, item_id, created_at) VALUES (?, ?, ?)",
        (report_id, item_id, now),
    )


def clear_alerts_for_item(conn: sqlite3.Connection, item_id: int, now: str) -> int:
    cur = conn.execute(
        "UPDATE alerts SET cleared_at = ? WHERE item_id = ? AND cleared_at IS NULL",
        (now, item_id),
    )
    return cur.rowcount


def clear_alerts_for_report(conn: sqlite3.Connection, report_id: int, now: str) -> int:
    cur = conn.execute(
        "UPDATE alerts SET cleared_at = ? WHERE report_id = ? AND cleared_at IS NULL",
        (now, report_id),
    )
    return cur.rowcount


def resync_item_alerts(conn: sqlite3.Connection, item_id: int, now: str) -> None:
    """公告变化后重算该失物对全部报失单的提醒。

    - 仍命中：保留原提醒（即使其他无关线索变了，也不另发提醒）；
    - 新命中：发新提醒；
    - 不再命中：旧提醒失效（cleared_at），历史行保留。
    调用方须处于 write_txn 内。
    """
    reports = conn.execute("SELECT * FROM reports").fetchall()
    for report in reports:
        active = conn.execute(
            "SELECT id FROM alerts WHERE report_id = ? AND item_id = ? "
            "AND cleared_at IS NULL",
            (report["id"], item_id),
        ).fetchone()
        hit = item_id in matching_item_ids(conn, report)
        if hit and active is None:
            publish_alert(conn, report["id"], item_id, now)
        elif not hit and active is not None:
            conn.execute(
                "UPDATE alerts SET cleared_at = ? WHERE id = ?", (now, active["id"])
            )


def resync_report_alerts(conn: sqlite3.Connection, report_id: int,
                         now: str) -> set[int]:
    """登记报失单后，为当前已命中的失物逐件发提醒。"""
    report = conn.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    hits = matching_item_ids(conn, report)
    for item_id in hits:
        active = conn.execute(
            "SELECT id FROM alerts WHERE report_id = ? AND item_id = ? "
            "AND cleared_at IS NULL",
            (report_id, item_id),
        ).fetchone()
        if active is None:
            publish_alert(conn, report_id, item_id, now)
    return hits


def active_alert_rows(conn: sqlite3.Connection, report_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM alerts WHERE report_id = ? AND cleared_at IS NULL "
        "ORDER BY id",
        (report_id,),
    ).fetchall()
