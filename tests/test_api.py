"""业务规则端到端测试（FastAPI TestClient + 临时 SQLite）。"""
from fastapi.testclient import TestClient


def _register(client: TestClient, features=None):
    payload = {
        "description": "黑色双肩包",
        "features": features
        or [
            {"category": "color", "value": "black"},
            {"category": "brand", "value": "decathlon"},
            {"category": "card", "value": "library-7788"},
            {"category": "scratch", "value": "left-strap"},
        ],
    }
    r = client.post("/items", json=payload)
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---------- 登记与公告 ----------

def test_register_and_announcement_only_shows_public(client):
    c, _ = client
    item_id = _register(c)

    # 公告初始无公开特征
    r = c.get("/announcements")
    ann = next(a for a in r.json() if a["id"] == item_id)
    assert ann["public_features"] == []

    # 公布 color
    r = c.post(f"/items/{item_id}/publish",
               json={"category": "color", "value": "black"})
    assert r.status_code == 200
    detail = r.json()
    color = next(f for f in detail["all_features"] if f["category"] == "color")
    assert color["is_public"] is True and color["ever_published"] is True

    # 公告只显示当前公开项
    r = c.get("/announcements")
    ann = next(a for a in r.json() if a["id"] == item_id)
    assert ann["public_features"] == [{"category": "color", "value": "black"}]


def test_publish_wrong_value_rejected(client):
    c, _ = client
    item_id = _register(c)
    r = c.post(f"/items/{item_id}/publish",
               json={"category": "color", "value": "white"})
    assert r.status_code == 422
    detail = c.get(f"/items/{item_id}").json()
    assert all(not f["is_public"] for f in detail["all_features"])


def test_unpublish_keeps_ever_published_and_category_exits_check(client):
    c, _ = client
    item_id = _register(c)
    c.post(f"/items/{item_id}/publish",
           json={"category": "color", "value": "black"})
    r = c.post(f"/items/{item_id}/unpublish",
               json={"category": "color", "value": "black"})
    assert r.status_code == 200
    color = next(f for f in r.json()["all_features"] if f["category"] == "color")
    assert color["is_public"] is False
    assert color["ever_published"] is True  # 撤下也不恢复

    # 公告不再出现该特征
    ann = next(a for a in c.get("/announcements").json() if a["id"] == item_id)
    assert ann["public_features"] == []

    # 即使重新公布，ever_published 仍为 1，该类别永久退出核对
    c.post(f"/items/{item_id}/publish",
           json={"category": "color", "value": "black"})
    color = next(f for f in c.get(f"/items/{item_id}").json()["all_features"]
                 if f["category"] == "color")
    assert color["ever_published"] is True and color["is_public"] is True


# ---------- 认领、补报与资格 ----------

def _claim(c, item_id, features, claimant="张三"):
    r = c.post(f"/items/{item_id}/claims",
               json={"claimant": claimant, "contact": "138", "features": features})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_claim_needs_two_never_published_matches(client):
    c, _ = client
    item_id = _register(c)
    # 公布 color（退出核对）
    c.post(f"/items/{item_id}/publish",
           json={"category": "color", "value": "black"})

    # 答对 color（已公开，不算）+ brand（1 类未公开，答对）→ 不够
    claim_id = _claim(c, item_id, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    r = c.get(f"/items/{item_id}/claims")
    claim = next(x for x in r.json() if x["id"] == claim_id)
    assert claim["return_eligible"] is False
    assert claim["matched_never_published"] == 1
    # 查认领只给资格，不给核对明细键
    assert "matched_categories" not in claim

    # 补报第 2 类未公开特征 → 合格
    r = c.post(f"/claims/{claim_id}/features", json={"features": [
        {"category": "card", "value": "library-7788"}
    ]})
    assert r.status_code == 200
    assert r.json()["return_eligible"] is True
    assert r.json()["matched_never_published"] == 2


def test_wrong_feature_value_does_not_count(client):
    c, _ = client
    item_id = _register(c)
    claim_id = _claim(c, item_id, [
        {"category": "brand", "value": "nike"},            # 值错
        {"category": "card", "value": "library-7788"},     # 对
    ])
    claim = next(x for x in c.get(f"/items/{item_id}/claims").json()
                 if x["id"] == claim_id)
    assert claim["matched_never_published"] == 1
    assert claim["return_eligible"] is False

    # 补报覆盖错误的 brand
    r = c.post(f"/claims/{claim_id}/features", json={"features": [
        {"category": "brand", "value": "decathlon"}
    ]})
    assert r.json()["return_eligible"] is True


def test_supplement_same_category_overwrites(client):
    c, _ = client
    item_id = _register(c)
    claim_id = _claim(c, item_id, [{"category": "brand", "value": "nike"}])
    c.post(f"/claims/{claim_id}/features",
           json={"features": [{"category": "brand", "value": "decathlon"}]})
    feats = c.get(f"/items/{item_id}/claims").json()[0]["features"]
    assert feats == [{"category": "brand", "value": "decathlon"}]


def test_publishing_after_claim_revokes_eligibility(client):
    """资格是动态的：认领后公布某类别，该类别立即退出核对。"""
    c, _ = client
    item_id = _register(c)
    claim_id = _claim(c, item_id, [
        {"category": "brand", "value": "decathlon"},
        {"category": "card", "value": "library-7788"},
    ])
    assert c.get(f"/items/{item_id}/claims").json()[0]["return_eligible"] is True

    # 公布其中一类 → 只剩 1 类有效
    c.post(f"/items/{item_id}/publish",
           json={"category": "brand", "value": "decathlon"})
    claim = next(x for x in c.get(f"/items/{item_id}/claims").json()
                 if x["id"] == claim_id)
    assert claim["matched_never_published"] == 1
    assert claim["return_eligible"] is False


# ---------- 交还 ----------

def test_return_success_and_only_once(client):
    c, _ = client
    item_id = _register(c)
    claim_id = _claim(c, item_id, [
        {"category": "brand", "value": "decathlon"},
        {"category": "card", "value": "library-7788"},
    ])
    # 第二份认领（交还前创建，交还后即使合格也不能再交还）
    other = _claim(c, item_id, [
        {"category": "brand", "value": "decathlon"},
        {"category": "scratch", "value": "left-strap"},
    ], claimant="李四")

    r = c.post("/returns", json={"claim_id": claim_id})
    assert r.status_code == 200
    body = r.json()
    assert body["replayed"] is False
    assert body["matched_count"] == 2
    assert body["required_count"] == 2

    item = c.get(f"/items/{item_id}").json()
    assert item["returned_at"] is not None

    # 已交还的失物不允许新增认领/补报/公布
    r = c.post(f"/items/{item_id}/claims",
               json={"claimant": "王五", "features": []})
    assert r.status_code == 409
    r = c.post("/returns", json={"claim_id": other})
    assert r.status_code == 409
    assert "退回" in r.json()["detail"]


def test_return_rechecks_latest_eligibility(client):
    """交还时复核最新资格：补报合格后交还成功；不合格交还被退回且不改现状。"""
    c, _ = client
    item_id = _register(c)
    claim_id = _claim(c, item_id, [
        {"category": "brand", "value": "decathlon"}
    ])
    # 先不合格 → 退回
    r = c.post("/returns", json={"claim_id": claim_id})
    assert r.status_code == 409
    assert c.get(f"/items/{item_id}").json()["returned_at"] is None

    # 补报合格后交还
    c.post(f"/claims/{claim_id}/features", json={"features": [
        {"category": "card", "value": "library-7788"}
    ]})
    r = c.post("/returns", json={"claim_id": claim_id})
    assert r.status_code == 200 and r.json()["replayed"] is False

    # 同一认领重报 → 原记录，replayed=True
    r2 = c.post("/returns", json={"claim_id": claim_id})
    assert r2.status_code == 200
    assert r2.json()["replayed"] is True
    assert r2.json()["return_id"] == r.json()["return_id"]
    assert r2.json()["returned_at"] == r.json()["returned_at"]


def test_multiple_claims_on_one_item(client):
    c, _ = client
    item_id = _register(c)
    a = _claim(c, item_id, [{"category": "brand", "value": "decathlon"}],
               claimant="甲")
    b = _claim(c, item_id, [
        {"category": "brand", "value": "decathlon"},
        {"category": "card", "value": "library-7788"},
    ], claimant="乙")
    claims = c.get(f"/items/{item_id}/claims").json()
    assert {x["id"] for x in claims} == {a, b}
    eligible = {x["id"]: x["return_eligible"] for x in claims}
    assert eligible == {a: False, b: True}


# ---------- 持久化与校验 ----------

def test_data_survives_restart(client, tmp_path, monkeypatch):
    c, db_file = client
    item_id = _register(c)
    c.post(f"/items/{item_id}/publish",
           json={"category": "color", "value": "black"})
    claim_id = _claim(c, item_id, [
        {"category": "brand", "value": "decathlon"},
        {"category": "card", "value": "library-7788"},
    ])
    c.post("/returns", json={"claim_id": claim_id})

    # 模拟重启：用同一个数据库文件重新初始化连接层
    import importlib
    from app import db as db_mod
    from app import main as main_mod
    monkeypatch.setenv("LOST_AND_FOUND_DB", str(db_file))
    importlib.reload(db_mod)
    importlib.reload(main_mod)
    main_mod.db = db_mod
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as c2:
        item = c2.get(f"/items/{item_id}").json()
        assert item["returned_at"] is not None
        color = next(f for f in item["all_features"] if f["category"] == "color")
        assert color["ever_published"] is True
        claim = c2.get(f"/items/{item_id}/claims").json()[0]
        assert claim["return_eligible"] is True
        # 重报交还仍是原记录
        r = c2.post("/returns", json={"claim_id": claim_id})
        assert r.json()["replayed"] is True


def test_duplicate_category_on_register_rejected(client):
    c, _ = client
    r = c.post("/items", json={
        "description": "包",
        "features": [
            {"category": "color", "value": "black"},
            {"category": "color", "value": "red"},
        ],
    })
    assert r.status_code == 422


def test_404s(client):
    c, _ = client
    assert c.get("/items/999").status_code == 404
    item_id = _register(c)
    assert c.post(f"/items/{item_id}/publish",
                  json={"category": "nope", "value": "x"}).status_code == 404
    assert c.post("/returns", json={"claim_id": 999}).status_code == 404
    assert c.post("/claims/999/features",
                  json={"features": [{"category": "a", "value": "b"}]}).status_code == 404
