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


# ---------- 报失与提醒（旅客不知失物号） ----------

def _publish(c, item_id, category, value):
    r = c.post(f"/items/{item_id}/publish",
               json={"category": category, "value": value})
    assert r.status_code == 200, r.text
    return r


def _unpublish(c, item_id, category, value):
    r = c.post(f"/items/{item_id}/unpublish",
               json={"category": category, "value": value})
    assert r.status_code == 200, r.text
    return r


def _report(c, features, claimant="张三"):
    r = c.post("/reports", json={"claimant": claimant, "contact": "138",
                                 "features": features})
    assert r.status_code == 201, r.text
    return r.json()


def test_report_needs_both_public_features(client):
    """只有当前公告同时含报失单两类特征（值都相符）才发提醒。"""
    c, _ = client
    item_id = _register(c)  # color/brand/card/scratch
    _publish(c, item_id, "color", "black")

    # 只公开了一类 → 报两类也不发提醒
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    assert rep["report_no"].startswith("R")
    assert rep["alerts"] == [] and rep["unread_alerts"] == 0

    # 公开第二类，且值相符 → 新查询立即出现一条提醒
    _publish(c, item_id, "brand", "decathlon")
    rep = c.get(f"/reports/{rep['report_no']}").json()
    assert len(rep["alerts"]) == 1
    alert = rep["alerts"][0]
    assert alert["alert_no"].startswith("A")
    assert alert["item_id"] == item_id
    assert alert["read_at"] is None
    assert alert["public_features"] == [
        {"category": "brand", "value": "decathlon"},
        {"category": "color", "value": "black"},
    ]
    assert rep["unread_alerts"] == 1


def test_report_requires_exactly_two_distinct_categories(client):
    c, _ = client
    r = c.post("/reports", json={"claimant": "张三", "features": [
        {"category": "color", "value": "black"},
    ]})
    assert r.status_code == 422
    r = c.post("/reports", json={"claimant": "张三", "features": [
        {"category": "color", "value": "black"},
        {"category": "color", "value": "red"},
    ]})
    assert r.status_code == 422


def test_report_value_must_match_both(client):
    """值不符的线索不能凑数：两类都必须值相符。"""
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "white"},     # 值不符
        {"category": "brand", "value": "decathlon"},
    ])
    assert rep["alerts"] == []


def test_unpublish_clears_and_republish_issues_new_alert(client):
    """任一匹配线索撤下 → 提醒消失；重新公布 → 新提醒号（可能的已读记录不复活）。"""
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    alert_no = rep["alerts"][0]["alert_no"]

    # 已读
    r = c.post(f"/reports/{rep['report_no']}/alerts/{alert_no}/read")
    assert r.status_code == 200 and r.json()["already_read"] is False
    assert c.get(f"/reports/{rep['report_no']}").json()["alerts"] == []

    # 撤下多条线索中的一条 → 提醒消失
    _unpublish(c, item_id, "brand", "decathlon")
    assert c.get(f"/reports/{rep['report_no']}").json()["alerts"] == []

    # 重新公布 → 新提醒号
    _publish(c, item_id, "brand", "decathlon")
    rep2 = c.get(f"/reports/{rep['report_no']}").json()
    assert len(rep2["alerts"]) == 1
    new_no = rep2["alerts"][0]["alert_no"]
    assert new_no != alert_no
    assert rep2["alerts"][0]["read_at"] is None


def test_unpublish_other_irrelevant_feature_keeps_alert(client):
    """撤下/公布与报失两类无关的线索，不另发提醒、不改变提醒号。"""
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    alert_no = rep["alerts"][0]["alert_no"]

    # 公开/撤下无关线索
    _publish(c, item_id, "card", "library-7788")
    _unpublish(c, item_id, "card", "library-7788")
    rep2 = c.get(f"/reports/{rep['report_no']}").json()
    assert [a["alert_no"] for a in rep2["alerts"]] == [alert_no]


def test_late_read_on_cleared_alert_rejected_new_alert_kept(client):
    """迟到的已读：失效提醒确认被退回；新提醒保留不受影响。"""
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    old_no = rep["alerts"][0]["alert_no"]

    _unpublish(c, item_id, "color", "black")   # 老提醒失效
    _publish(c, item_id, "color", "black")     # 新提醒
    new_rep = c.get(f"/reports/{rep['report_no']}").json()
    new_no = next(a["alert_no"] for a in new_rep["alerts"])
    assert new_no != old_no

    # 迟到的已读请求：409 退回，且新提醒仍在、仍未读
    r = c.post(f"/reports/{rep['report_no']}/alerts/{old_no}/read")
    assert r.status_code == 409
    rep3 = c.get(f"/reports/{rep['report_no']}").json()
    assert [a["alert_no"] for a in rep3["alerts"]] == [new_no]
    assert rep3["alerts"][0]["read_at"] is None

    # 确认新提醒成功
    r = c.post(f"/reports/{rep['report_no']}/alerts/{new_no}/read")
    assert r.status_code == 200


def test_alert_read_idempotent(client):
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    alert_no = rep["alerts"][0]["alert_no"]
    r1 = c.post(f"/reports/{rep['report_no']}/alerts/{alert_no}/read").json()
    r2 = c.post(f"/reports/{rep['report_no']}/alerts/{alert_no}/read").json()
    assert r1["already_read"] is False and r2["already_read"] is True
    assert r1["read_at"] == r2["read_at"]
    assert r2["item_id"] == item_id


def test_report_created_after_match_alerts_immediately(client):
    """两类已同时在公告中时，登记报失即刻得到提醒。"""
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    assert len(rep["alerts"]) == 1
    assert rep["alerts"][0]["item_id"] == item_id
    assert rep["unread_alerts"] == 1


def test_read_nonexistent_or_wrong_report_404(client):
    c, _ = client
    assert c.post("/reports/R999999/alerts/A000001/read").status_code == 404
    rep = _report(c, [
        {"category": "brand", "value": "decathlon"},
        {"category": "card", "value": "library-7788"},
    ])
    # 提醒号不存在于该报失单
    assert c.post(f"/reports/{rep['report_no']}/alerts/A000999/read").status_code == 404


def test_multiple_items_matching_report_each_get_alert(client):
    """多件失物同时命中同一份报失单：各自一条提醒。"""
    c, _ = client
    a = _register(c)
    b = client[0].post("/items", json={
        "description": "黑色钱包",
        "features": [
            {"category": "brand", "value": "decathlon"},
            {"category": "card", "value": "library-7788"},
        ],
    }).json()["id"]
    for it in (a, b):
        _publish(c, it, "brand", "decathlon")
        _publish(c, it, "card", "library-7788")
    rep = _report(c, [
        {"category": "brand", "value": "decathlon"},
        {"category": "card", "value": "library-7788"},
    ])
    assert {x["item_id"] for x in rep["alerts"]} == {a, b}
    assert len({x["alert_no"] for x in rep["alerts"]}) == 2


def test_returned_item_disappears_from_announcement_and_alerts(client):
    """交还办完后，公告与新查询立即不再列出该失物，相关提醒失效。"""
    c, _ = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    alert_no = rep["alerts"][0]["alert_no"]

    claim_id = _claim(c, item_id, [
        {"category": "card", "value": "library-7788"},
        {"category": "scratch", "value": "left-strap"},
    ])
    r = c.post("/returns", json={"claim_id": claim_id})
    assert r.status_code == 200

    assert all(a["id"] != item_id for a in c.get("/announcements").json())
    assert c.get(f"/reports/{rep['report_no']}").json()["alerts"] == []
    r = c.post(f"/reports/{rep['report_no']}/alerts/{alert_no}/read")
    assert r.status_code == 409


def test_report_data_survives_restart(client, tmp_path, monkeypatch):
    c, db_file = client
    item_id = _register(c)
    _publish(c, item_id, "color", "black")
    _publish(c, item_id, "brand", "decathlon")
    rep = _report(c, [
        {"category": "color", "value": "black"},
        {"category": "brand", "value": "decathlon"},
    ])
    alert_no = rep["alerts"][0]["alert_no"]
    c.post(f"/reports/{rep['report_no']}/alerts/{alert_no}/read")

    import importlib
    from app import db as db_mod
    from app import main as main_mod
    monkeypatch.setenv("LOST_AND_FOUND_DB", str(db_file))
    importlib.reload(db_mod)
    importlib.reload(main_mod)
    main_mod.db = db_mod
    from fastapi.testclient import TestClient
    with TestClient(main_mod.app) as c2:
        rep2 = c2.get(f"/reports/{rep['report_no']}").json()
        assert rep2["report_no"] == rep["report_no"]
        assert rep2["alerts"] == []          # 已读提醒不会重新冒出
        assert rep2["unread_alerts"] == 0
        # 再确认同一提醒仍幂等
        r = c2.post(f"/reports/{rep['report_no']}/alerts/{alert_no}/read")
        assert r.status_code == 200 and r.json()["already_read"] is True
