"""端到端冒烟脚本：对运行中的服务依次走一遍公开业务流。

覆盖：公告公布/撤下 → 认领补报 → 资格核对 → 交还 → 重报；
以及报失与提醒：两类特征匹配 → 撤下提醒消失 → 重新公布发新提醒 →
无关线索不改提醒号 → 迟到的已读请求被退回 → 新提醒可逐条确认已读。

用法：
    python scripts/smoke_test.py [base_url]
默认 http://127.0.0.1:8000
"""
import sys

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ok = "[OK]"
fail = "[FAIL]"


def check(name, cond, detail=""):
    print(f"{ok if cond else fail} {name} {detail}")
    if not cond:
        sys.exit(1)


def publish(c, item_id, category, value):
    r = c.post(f"/items/{item_id}/publish",
               json={"category": category, "value": value})
    check(f"公布 {category}={value}", r.status_code == 200)
    return r


def unpublish(c, item_id, category, value):
    r = c.post(f"/items/{item_id}/unpublish",
               json={"category": category, "value": value})
    check(f"撤下 {category}={value}", r.status_code == 200)
    return r


def report_alerts(c, report_no):
    return c.get(f"/reports/{report_no}").json()["alerts"]


def main() -> None:
    c = httpx.Client(base_url=BASE, timeout=10)

    r = c.get("/health")
    check("健康检查", r.status_code == 200 and r.json()["status"] == "ok")

    # 1. 登记失物（4 类特征）
    r = c.post("/items", json={
        "description": "黑色双肩包",
        "features": [
            {"category": "color", "value": "black"},
            {"category": "brand", "value": "decathlon"},
            {"category": "card", "value": "library-7788"},
            {"category": "scratch", "value": "left-strap"},
        ],
    })
    check("登记失物", r.status_code == 201)
    item_id = r.json()["id"]
    print(f"     item_id={item_id}")

    # 2. 公布 color；公告只出现 color
    publish(c, item_id, "color", "black")
    r = c.get("/announcements")
    ann = next(a for a in r.json() if a["id"] == item_id)
    check("公告仅显示当前公开项",
          ann["public_features"] == [{"category": "color", "value": "black"}])

    # 3. 撤下 color；公告清空，但 ever_published 保持 1
    r = unpublish(c, item_id, "color", "black")
    color = next(f for f in r.json()["all_features"] if f["category"] == "color")
    check("撤下后 is_public=0 且 ever_published=1",
          (not color["is_public"]) and color["ever_published"])
    ann = next(a for a in c.get("/announcements").json() if a["id"] == item_id)
    check("撤下后公告不再显示", ann["public_features"] == [])

    # -------------------- 报失与提醒 --------------------
    # 4. 只公布 brand（color 此前已撤下）：报失单（color + brand 两类）不满足两类，不发提醒
    publish(c, item_id, "brand", "decathlon")
    r = c.post("/reports", json={
        "claimant": "张三", "contact": "13800000000",
        "features": [
            {"category": "color", "value": "black"},
            {"category": "brand", "value": "decathlon"},
        ],
    })
    check("登记报失单", r.status_code == 201)
    report_no = r.json()["report_no"]
    check("仅公开一类 → 无提醒", r.json()["alerts"] == [])
    print(f"     report_no={report_no}")

    # 5. 公布 color 后，两类同在该失物上 → 立即出现一条提醒
    publish(c, item_id, "color", "black")
    alerts = report_alerts(c, report_no)
    check("公告同时命中两类 → 发提醒", len(alerts) == 1)
    alert_no = alerts[0]["alert_no"]
    check("提醒含提醒号/失物号/当前公开特征",
          alerts[0]["item_id"] == item_id
          and {f["category"] for f in alerts[0]["public_features"]}
          == {"color", "brand"})
    check("新提醒未读", alerts[0]["read_at"] is None)

    # 6. 无关线索（card）公布/撤下：提醒号不变、不另发
    publish(c, item_id, "card", "library-7788")
    unpublish(c, item_id, "card", "library-7788")
    alerts = report_alerts(c, report_no)
    check("无关线索变动不另发提醒",
          [a["alert_no"] for a in alerts] == [alert_no])

    # 7. 撤下匹配线索 brand → 提醒立即消失
    unpublish(c, item_id, "brand", "decathlon")
    check("撤下匹配线索 → 提醒消失", report_alerts(c, report_no) == [])

    # 8. 重新公布 → 新提醒号（不是原提醒号）
    publish(c, item_id, "brand", "decathlon")
    alerts = report_alerts(c, report_no)
    check("重新公布 → 发新提醒", len(alerts) == 1)
    new_no = alerts[0]["alert_no"]
    check("新提醒号不同于旧提醒号", new_no != alert_no,
          f"old={alert_no} new={new_no}")

    # 9. 迟到的已读请求（旧提醒号）：409 退回，新提醒原样保留
    r = c.post(f"/reports/{report_no}/alerts/{alert_no}/read")
    check("确认失效提醒被退回(409)", r.status_code == 409)
    alerts = report_alerts(c, report_no)
    check("退回不误伤新提醒",
          [a["alert_no"] for a in alerts] == [new_no]
          and alerts[0]["read_at"] is None)

    # 10. 凭报失号 + 新提醒号逐条确认已读；重复确认幂等
    r = c.post(f"/reports/{report_no}/alerts/{new_no}/read")
    check("确认新提醒已读", r.status_code == 200
          and r.json()["already_read"] is False)
    check("已读后不再出现在未读列表", report_alerts(c, report_no) == [])
    r = c.post(f"/reports/{report_no}/alerts/{new_no}/read")
    check("重复确认已读幂等", r.status_code == 200
          and r.json()["already_read"] is True)

    # -------------------- 认领与交还 --------------------
    # 11. 另登记一件失物专走认领/交还流（item1 已公开三类线索，不再适合凑资格）
    r = c.post("/items", json={
        "description": "黑色钱包",
        "features": [
            {"category": "color", "value": "black"},
            {"category": "brand", "value": "decathlon"},
            {"category": "card", "value": "library-7788"},
            {"category": "scratch", "value": "left-strap"},
        ],
    })
    check("登记第二件失物", r.status_code == 201)
    item2 = r.json()["id"]
    print(f"     item2={item2}")

    publish(c, item2, "color", "black")
    publish(c, item2, "brand", "decathlon")
    r = c.post("/reports", json={
        "claimant": "李四", "contact": "13900000000",
        "features": [
            {"category": "color", "value": "black"},
            {"category": "brand", "value": "decathlon"},
        ],
    })
    check("第二件失物也发提醒", r.status_code == 201
          and any(a["item_id"] == item2 for a in r.json()["alerts"]))
    report2_no = r.json()["report_no"]

    # 12. 认领：只用从未公开的 card/scratch，先答对 1 类 → 不合格
    r = c.post(f"/items/{item2}/claims", json={
        "claimant": "张三", "contact": "13800000000",
        "features": [
            {"category": "scratch", "value": "left-strap"},
        ],
    })
    check("创建认领", r.status_code == 201)
    claim_id = r.json()["id"]
    check("仅 1 类未公开答对 → 无资格",
          r.json()["return_eligible"] is False
          and r.json()["matched_never_published"] == 1)

    # 13. 补报第 2 类未公开特征 → 合格
    r = c.post(f"/claims/{claim_id}/features", json={"features": [
        {"category": "card", "value": "library-7788"}
    ]})
    check("补报后 2 类未公开答对 → 有资格",
          r.status_code == 200 and r.json()["return_eligible"] is True)

    # 14. 资格不足的另一份认领带不走
    r = c.post(f"/items/{item2}/claims", json={
        "claimant": "王五",
        "features": [{"category": "scratch", "value": "right-strap"}],
    })
    other_claim = r.json()["id"]
    r = c.post("/returns", json={"claim_id": other_claim})
    check("资格不足交还被退回(409)且现状不变", r.status_code == 409)
    check("失物仍未交还",
          c.get(f"/items/{item2}").json()["returned_at"] is None)

    # 15. 合格认领交还成功
    r = c.post("/returns", json={"claim_id": claim_id})
    check("交还成功", r.status_code == 200 and r.json()["replayed"] is False,
          f"matched={r.json()['matched_count']}")
    return_id = r.json()["return_id"]

    # 16. 同一认领重报 → 原记录
    r = c.post("/returns", json={"claim_id": claim_id})
    check("同一认领重报返回原记录(replayed=true)",
          r.status_code == 200 and r.json()["replayed"] is True
          and r.json()["return_id"] == return_id)

    # 17. 其他认领再交还 → 冲突退回
    r = c.post("/returns", json={"claim_id": other_claim})
    check("一件失物只能交还一次(409)", r.status_code == 409)

    # 18. 交还办完后新查询立即反映：该失物退出公告、其提醒失效；
    #     另一件失物的提醒不受影响。
    check("交还后失物退出公告",
          all(a["id"] != item2 for a in c.get("/announcements").json()))
    check("交还后该失物的提醒失效",
          all(a["item_id"] != item2 for a in report_alerts(c, report2_no)))
    check("同报失单下其他在库失物的提醒不受影响",
          any(a["item_id"] == item_id for a in report_alerts(c, report2_no)))

    print(f"\n全部冒烟检查通过，item_id={item_id}、item2={item2}、"
          f"report_no={report_no}；可重启服务后重跑本脚本验证持久化。")
    print("提示：若重跑，请换用新的报失单特征组合或新数据库，避免命中上一轮已交还的失物。")


if __name__ == "__main__":
    main()
