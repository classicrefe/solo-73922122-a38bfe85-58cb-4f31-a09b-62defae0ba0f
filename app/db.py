"""SQLite 持久化层：建表、连接与资格核对。

设计要点：
- features.ever_published 一旦置 1 永不回退（撤下只改 is_public），
  公开过的类别永久退出认领核对。
- 每件失物、每份认领的特征类别唯一；补报按 (claim_id, category) 覆盖。
- returns.item_id 唯一，保证一件失物只能交还一次。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from typing import Iterable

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
"""

# 答对多少类“从未公开”的特征才具备交还资格
REQUIRED_MATCHED_CATEGORIES = 2


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
