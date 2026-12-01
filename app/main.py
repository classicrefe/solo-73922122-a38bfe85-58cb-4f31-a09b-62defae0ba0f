"""车站失物招领 FastAPI 应用。

业务规则：
1. 保管员可公布/撤下某项特征；一经公开（ever_published=1）永久进入“已公开”，
   撤下也不恢复，已公开类别永久退出认领核对。
2. 一件失物可有多份认领，认领人可多次补报特征（同类别覆盖）。
3. 至少答对两类“从未公开”的特征才具备交还资格。
4. 查询认领只回交还资格，不回具体核对明细；公告只显示当前公开项。
5. 交还时复核最新资格；一件失物只能交还一次；同一认领重报返回原记录，
   退回（冲突）不改变任何现状。
6. SQLite 落盘，重启后继续办理。
"""
from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from typing import List

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse

from . import db
from .schemas import (
    AnnouncementView,
    ClaimFeatureIn,
    ClaimFeatureView,
    ClaimIn,
    ClaimView,
    FeatureIn,
    FeatureView,
    ItemDetailView,
    ItemIn,
    ItemView,
    PublicFeatureView,
    ReturnRequest,
    ReturnView,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="车站失物招领 API",
    version="1.0.0",
    description="失物登记、特征公告、认领补报与资格交还；SQLite 持久化。",
    lifespan=lifespan,
)


def get_conn() -> sqlite3.Connection:
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


@app.get("/health", tags=["系统"])
def health():
    return {"status": "ok"}


# ---------- 序列化辅助 ----------

def _feature_view(row: sqlite3.Row) -> FeatureView:
    return FeatureView(
        category=row["category"],
        value=row["value"],
        ever_published=bool(row["ever_published"]),
        is_public=bool(row["is_public"]),
    )


def _public_views(conn: sqlite3.Connection, item_id: int) -> List[PublicFeatureView]:
    return [
        PublicFeatureView(category=r["category"], value=r["value"])
        for r in db.public_feature_rows(conn, item_id)
    ]


def _claim_view(conn: sqlite3.Connection, row: sqlite3.Row) -> ClaimView:
    feats = conn.execute(
        "SELECT category, value FROM claim_features WHERE claim_id = ? ORDER BY category",
        (row["id"],),
    ).fetchall()
    matched = db.count_never_published_matches(conn, row["id"])
    return ClaimView(
        id=row["id"],
        item_id=row["item_id"],
        claimant=row["claimant"],
        contact=row["contact"],
        note=row["note"],
        created_at=row["created_at"],
        features=[ClaimFeatureView(category=r["category"], value=r["value"]) for r in feats],
        matched_never_published=matched,
        return_eligible=db.is_eligible(matched),
        required_matches=db.REQUIRED_MATCHED_CATEGORIES,
    )


def _item_view(conn: sqlite3.Connection, row: sqlite3.Row) -> ItemView:
    return ItemView(
        id=row["id"],
        description=row["description"],
        registered_at=row["registered_at"],
        returned_at=row["returned_at"],
        public_features=_public_views(conn, row["id"]),
    )


def _get_item_or_404(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM lost_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"失物 {item_id} 不存在")
    return row


def _get_feature_or_404(conn: sqlite3.Connection, item_id: int, category: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM features WHERE item_id = ? AND category = ?",
        (item_id, category),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"失物 {item_id} 没有类别 {category} 的特征",
        )
    return row


def _assert_not_returned(conn: sqlite3.Connection, item_id: int) -> sqlite3.Row:
    item = _get_item_or_404(conn, item_id)
    if item["returned_at"] is not None:
        raise HTTPException(status_code=409, detail=f"失物 {item_id} 已交还，不可再办理")
    return item


# ---------- 失物登记 ----------

@app.post("/items", response_model=ItemDetailView, status_code=status.HTTP_201_CREATED,
          tags=["失物（保管员）"])
def register_item(payload: ItemIn, conn: sqlite3.Connection = Depends(get_conn)):
    cats = [f.category for f in payload.features]
    if len(cats) != len(set(cats)):
        raise HTTPException(status_code=422, detail="同一件失物的特征类别不可重复")
    now = db.utcnow_iso()
    cur = conn.execute(
        "INSERT INTO lost_items (description, registered_at) VALUES (?, ?)",
        (payload.description, now),
    )
    item_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO features (item_id, category, value) VALUES (?, ?, ?)",
        [(item_id, f.category, f.value) for f in payload.features],
    )
    conn.commit()
    row = _get_item_or_404(conn, item_id)
    return _detail(conn, row)


def _detail(conn: sqlite3.Connection, row: sqlite3.Row) -> ItemDetailView:
    feats = [
        _feature_view(r)
        for r in conn.execute(
            "SELECT * FROM features WHERE item_id = ? ORDER BY category", (row["id"],)
        ).fetchall()
    ]
    claims = [
        _claim_view(conn, r)
        for r in conn.execute(
            "SELECT * FROM claims WHERE item_id = ? ORDER BY id", (row["id"],)
        ).fetchall()
    ]
    return ItemDetailView(
        id=row["id"],
        description=row["description"],
        registered_at=row["registered_at"],
        returned_at=row["returned_at"],
        public_features=_public_views(conn, row["id"]),
        all_features=feats,
        claims=claims,
    )


@app.get("/items", response_model=List[ItemView], tags=["失物（保管员）"])
def list_items(conn: sqlite3.Connection = Depends(get_conn)):
    rows = conn.execute("SELECT * FROM lost_items ORDER BY id").fetchall()
    return [_item_view(conn, r) for r in rows]


@app.get("/items/{item_id}", response_model=ItemDetailView, tags=["失物（保管员）"])
def get_item(item_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    return _detail(conn, _get_item_or_404(conn, item_id))


# ---------- 公告：公布 / 撤下 ----------

@app.post("/items/{item_id}/publish", response_model=ItemDetailView, tags=["公告（保管员）"])
def publish_feature(item_id: int, payload: FeatureIn,
                    conn: sqlite3.Connection = Depends(get_conn)):
    _assert_not_returned(conn, item_id)
    row = _get_feature_or_404(conn, item_id, payload.category)
    if row["value"] != payload.value:
        raise HTTPException(
            status_code=422,
            detail=f"类别 {payload.category} 的特征值与登记不符，不能公布",
        )
    # 关键：ever_published 一旦置 1 永不回退
    conn.execute(
        "UPDATE features SET ever_published = 1, is_public = 1, "
        "published_at = COALESCE(published_at, ?), unpublished_at = NULL "
        "WHERE item_id = ? AND category = ?",
        (db.utcnow_iso(), item_id, payload.category),
    )
    conn.commit()
    return _detail(conn, _get_item_or_404(conn, item_id))


@app.post("/items/{item_id}/unpublish", response_model=ItemDetailView, tags=["公告（保管员）"])
def unpublish_feature(item_id: int, payload: FeatureIn,
                      conn: sqlite3.Connection = Depends(get_conn)):
    _assert_not_returned(conn, item_id)
    _get_feature_or_404(conn, item_id, payload.category)
    # 只撤当前公开状态；ever_published 保持 1 —— 该类别永久退出核对
    conn.execute(
        "UPDATE features SET is_public = 0, unpublished_at = ? "
        "WHERE item_id = ? AND category = ? AND is_public = 1",
        (db.utcnow_iso(), item_id, payload.category),
    )
    conn.commit()
    return _detail(conn, _get_item_or_404(conn, item_id))


@app.get("/announcements", response_model=List[AnnouncementView], tags=["公告"])
def list_announcements(conn: sqlite3.Connection = Depends(get_conn)):
    """对外公告：只显示当前公开（is_public=1）的特征。"""
    rows = conn.execute("SELECT * FROM lost_items ORDER BY id").fetchall()
    return [
        AnnouncementView(
            id=r["id"],
            description=r["description"],
            registered_at=r["registered_at"],
            returned_at=r["returned_at"],
            public_features=_public_views(conn, r["id"]),
        )
        for r in rows
    ]


# ---------- 认领与补报 ----------

@app.post("/items/{item_id}/claims", response_model=ClaimView,
          status_code=status.HTTP_201_CREATED, tags=["认领"])
def create_claim(item_id: int, payload: ClaimIn,
                 conn: sqlite3.Connection = Depends(get_conn)):
    _assert_not_returned(conn, item_id)
    cats = [f.category for f in payload.features]
    if len(cats) != len(set(cats)):
        raise HTTPException(status_code=422, detail="同一认领的特征类别不可重复")
    now = db.utcnow_iso()
    cur = conn.execute(
        "INSERT INTO claims (item_id, claimant, contact, note, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (item_id, payload.claimant, payload.contact, payload.note, now),
    )
    claim_id = cur.lastrowid
    conn.executemany(
        "INSERT INTO claim_features (claim_id, category, value, updated_at) "
        "VALUES (?, ?, ?, ?)",
        [(claim_id, f.category, f.value, now) for f in payload.features],
    )
    conn.commit()
    row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
    return _claim_view(conn, row)


@app.post("/claims/{claim_id}/features", response_model=ClaimView, tags=["认领"])
def supplement_features(claim_id: int, payload: ClaimFeatureIn,
                        conn: sqlite3.Connection = Depends(get_conn)):
    row = conn.execute("SELECT * FROM claims WHERE id = ?", (claim_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"认领 {claim_id} 不存在")
    _assert_not_returned(conn, row["item_id"])
    cats = [f.category for f in payload.features]
    if len(cats) != len(set(cats)):
        raise HTTPException(status_code=422, detail="同次补报的特征类别不可重复")
    now = db.utcnow_iso()
    # 同 (认领, 类别) 覆盖更新，允许认领人修正补报
    conn.executemany(
        "INSERT INTO claim_features (claim_id, category, value, updated_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(claim_id, category) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        [(claim_id, f.category, f.value, now) for f in payload.features],
    )
    conn.commit()
    return _claim_view(conn, row)


@app.get("/items/{item_id}/claims", response_model=List[ClaimView],
         tags=["认领"], summary="查认领（仅给交还资格，不给核对明细）")
def list_claims(item_id: int, conn: sqlite3.Connection = Depends(get_conn)):
    _get_item_or_404(conn, item_id)
    rows = conn.execute(
        "SELECT * FROM claims WHERE item_id = ? ORDER BY id", (item_id,)
    ).fetchall()
    return [_claim_view(conn, r) for r in rows]


# ---------- 交还 ----------

@app.post("/returns", response_model=ReturnView, tags=["交还"])
def return_item(payload: ReturnRequest, conn: sqlite3.Connection = Depends(get_conn)):
    # 立即拿写锁，串行化并发交还，保证“一件只能交还一次”
    conn.isolation_level = None
    conn.execute("BEGIN IMMEDIATE")
    try:
        claim = conn.execute(
            "SELECT * FROM claims WHERE id = ?", (payload.claim_id,)
        ).fetchone()
        if claim is None:
            conn.rollback()
            raise HTTPException(status_code=404,
                                detail=f"认领 {payload.claim_id} 不存在")
        item_id = claim["item_id"]
        item = conn.execute(
            "SELECT * FROM lost_items WHERE id = ?", (item_id,)
        ).fetchone()

        existing = conn.execute(
            "SELECT * FROM returns WHERE item_id = ?", (item_id,)
        ).fetchone()
        if existing is not None:
            conn.rollback()
            if existing["claim_id"] == payload.claim_id:
                # 同一认领重报：返回原记录，不改任何现状
                body = ReturnView(
                    return_id=existing["id"],
                    item_id=existing["item_id"],
                    claim_id=existing["claim_id"],
                    claimant=existing["claimant"],
                    matched_count=existing["matched_count"],
                    required_count=existing["required_count"],
                    returned_at=existing["returned_at"],
                    replayed=True,
                )
                return JSONResponse(status_code=200, content=body.model_dump())
            raise HTTPException(
                status_code=409,
                detail=f"失物 {item_id} 已交还给认领 {existing['claim_id']}，"
                       f"认领 {payload.claim_id} 的交还请求被退回，现状未改变",
            )

        # 交还时复核最新资格（公布历史可能在认领之后变化）
        matched = db.count_never_published_matches(conn, payload.claim_id)
        if not db.is_eligible(matched):
            conn.rollback()
            raise HTTPException(
                status_code=409,
                detail=(
                    f"资格不足：答对且从未公开的特征类别为 {matched} 类，"
                    f"至少需要 {db.REQUIRED_MATCHED_CATEGORIES} 类；交还请求退回，现状未改变"
                ),
            )

        now = db.utcnow_iso()
        cur = conn.execute(
            "INSERT INTO returns (item_id, claim_id, matched_count, required_count, "
            "returned_at, claimant) VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, payload.claim_id, matched,
             db.REQUIRED_MATCHED_CATEGORIES, now, claim["claimant"]),
        )
        return_id = cur.lastrowid
        conn.execute(
            "UPDATE lost_items SET returned_at = ?, returned_claim_id = ? WHERE id = ?",
            (now, payload.claim_id, item_id),
        )
        conn.commit()
        return ReturnView(
            return_id=return_id,
            item_id=item_id,
            claim_id=payload.claim_id,
            claimant=claim["claimant"],
            matched_count=matched,
            required_count=db.REQUIRED_MATCHED_CATEGORIES,
            returned_at=now,
            replayed=False,
        )
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise
