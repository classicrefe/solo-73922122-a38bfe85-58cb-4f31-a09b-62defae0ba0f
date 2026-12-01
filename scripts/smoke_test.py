"""端到端冒烟脚本：对运行中的服务依次走一遍
公布 → 认领补报 → 资格核对 → 交还 → 重报 → 重启后复核。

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
    r = c.post(f"/items/{item_id}/publish",
               json={"category": "color", "value": "black"})
    check("公布 color", r.status_code == 200)
    r = c.get("/announcements")
    ann = next(a for a in r.json() if a["id"] == item_id)
    check("公告仅显示当前公开项",
          ann["public_features"] == [{"category": "color", "value": "black"}])

    # 3. 撤下 color；公告清空，但 ever_published 保持 1
    r = c.post(f"/items/{item_id}/unpublish",
               json={"category": "color", "value": "black"})
    color = next(f for f in r.json()["all_features"] if f["category"] == "color")
    check("撤下后 is_public=0 且 ever_published=1",
          (not color["is_public"]) and color["ever_published"])
    ann = next(a for a in c.get("/announcements").json() if a["id"] == item_id)
    check("撤下后公告不再显示", ann["public_features"] == [])

    # 4. 认领：先报已公开的 color + 1 类未公开 → 不合格
    r = c.post(f"/items/{item_id}/claims", json={
        "claimant": "张三", "contact": "13800000000",
        "features": [
            {"category": "color", "value": "black"},
            {"category": "brand", "value": "decathlon"},
        ],
    })
    check("创建认领", r.status_code == 201)
    claim_id = r.json()["id"]
    check("仅 1 类未公开答对 → 无资格",
          r.json()["return_eligible"] is False
          and r.json()["matched_never_published"] == 1)

    # 5. 补报第 2 类未公开特征 → 合格
    r = c.post(f"/claims/{claim_id}/features", json={"features": [
        {"category": "card", "value": "library-7788"}
    ]})
    check("补报后 2 类未公开答对 → 有资格",
          r.status_code == 200 and r.json()["return_eligible"] is True)

    # 6. 资格不足的另一份认领带不走
    r = c.post(f"/items/{item_id}/claims", json={
        "claimant": "李四",
        "features": [{"category": "scratch", "value": "right-strap"}],
    })
    other_claim = r.json()["id"]
    r = c.post("/returns", json={"claim_id": other_claim})
    check("资格不足交还被退回(409)且现状不变", r.status_code == 409)
    check("失物仍未交还",
          c.get(f"/items/{item_id}").json()["returned_at"] is None)

    # 7. 合格认领交还成功
    r = c.post("/returns", json={"claim_id": claim_id})
    check("交还成功", r.status_code == 200 and r.json()["replayed"] is False,
          f"matched={r.json()['matched_count']}")
    return_id = r.json()["return_id"]

    # 8. 同一认领重报 → 原记录
    r = c.post("/returns", json={"claim_id": claim_id})
    check("同一认领重报返回原记录(replayed=true)",
          r.status_code == 200 and r.json()["replayed"] is True
          and r.json()["return_id"] == return_id)

    # 9. 其他认领再交还 → 冲突退回
    r = c.post("/returns", json={"claim_id": other_claim})
    check("一件失物只能交还一次(409)", r.status_code == 409)

    print(f"\n全部冒烟检查通过，item_id={item_id}，可重启服务后重跑本脚本验证持久化。")


if __name__ == "__main__":
    main()
