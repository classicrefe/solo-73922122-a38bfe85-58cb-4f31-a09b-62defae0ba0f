# 车站失物招领 API（FastAPI + SQLite）

车站公布失物线索供失主找来，同时保留部分特征用于认领核对。保管员可公布/撤下特征；
失主可提交认领、多次补报特征；系统按“从未公开的特征答对至少两类”判定交还资格。

此外，**不知道失物号的旅客**可登记报失并凭报失号查询提醒：

- 报失单固定填写两类特征（类别 + 值），不绑定具体失物号；
- 每件未交还的失物，只有当前公告**同时包含**报失单的两类特征、且值都相符时才发提醒；
- 提醒给出**提醒号、失物号和该失物当前公开特征**；
- 任一匹配线索撤下（或失物交还），提醒立即消失；重新公布后发**新提醒号**；
  改动与这两类无关的线索不会另发提醒，也不改提醒号；
- 旅客凭报失号 + 提醒号逐条确认已读；确认已失效的提醒返回 409 退回，新提醒原样保留。

## 业务规则

| 规则 | 实现方式 |
| --- | --- |
| 公布/撤下特征由保管员操作 | `POST /items/{id}/publish`、`/unpublish`，撤下只改 `is_public` |
| 一经公开的类别永久退出核对，撤下也一样 | `features.ever_published` 置 1 后永不回退 |
| 一件失物可有多份认领，可补报特征 | `claims` + `claim_features`，补报按（认领,类别）覆盖 |
| 至少答对两类**从未公开**的特征才有资格 | 动态统计 `ever_published=0` 且类别、值均匹配的特征数，阈值 2 |
| 查认领只给交还资格 | 认领视图只含 `return_eligible`/`matched_never_published` 数量，不含核对明细 |
| 公告只显示当前公开项 | `/announcements` 仅返回未交还失物的 `is_public=1` 特征 |
| 交还时复核最新资格 | 交还事务内重新统计，资格不足返回 409 退回，不改现状 |
| 一件失物只能交还一次 | `returns.item_id UNIQUE` + `BEGIN IMMEDIATE` 串行化并发交还 |
| 同一认领重报交还返回原记录 | 命中既有交还记录时返回 200、`replayed=true`、原 `return_id` |
| 报失无需知道失物号 | `POST /reports` 只需两类特征，返回可口述的报失号（如 `R000001`） |
| 两类须同落在一件失物且值相符 | 两条 `is_public=1` 的特征 JOIN 同一 `item_id`，值逐项比对 |
| 提醒实时物化，不靠逐份报失单核对 | 公布/撤下/交还的事务内重算受影响失物的全部提醒 |
| 撤下即失效、重发新提醒号 | 失效提醒写 `cleared_at` 保留历史；重新命中插入新行，提醒号随之变化 |
| 无关线索变动不另发提醒 | 重算只比较“是否仍命中”，命中的保留原提醒行 |
| 逐条确认已读、幂等 | `POST /reports/{报失号}/alerts/{提醒号}/read`；重复确认 `already_read=true` |
| 确认失效提醒被退回 | 提醒 `cleared_at` 非空 → 409，不改动同失物的新提醒 |
| 重启后继续办理 | SQLite 文件落盘（Docker 卷 `/data`），启动时 `CREATE TABLE IF NOT EXISTS` |

## 目录结构

```
app/            FastAPI 应用（db.py 持久化/匹配、schemas.py 模型、main.py 接口）
tests/          pytest 端到端测试（25 个用例，含报失提醒与重启持久化）
scripts/smoke_test.py  对运行中服务的冒烟脚本
Dockerfile / docker-compose.yml
```

## Docker Compose 启动

```bash
docker compose up --build -d
# 打开交互文档（含报失与提醒接口）
open http://localhost:8000/docs     # 本机浏览器访问 /docs
docker compose logs -f
docker compose down                  # 数据保留在卷 lost_found_data 中
```

健康检查：`GET /health`。

## 本地直接运行（无 Docker 时）

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
# 数据库路径可用环境变量 LOST_AND_FOUND_DB 覆盖，默认 data/lostandfound.db
```

## /docs 试走流程

先在 `/items` 登记一件失物（如 `color=black`、`brand=decathlon`、`card=...`），
用 `publish` 公布 `brand=decathlon`。

**报失与提醒（不知道失物号）：**

1. `POST /reports`：`claimant` + 恰好两类 `features`（如 `color=black`、`brand=decathlon`）。
   此时只公开了 brand → 返回报失号 `R000001`，`alerts` 为空。
2. 保管员公布 `color=black` → `GET /reports/R000001` 立即出现一条提醒：
   `alert_no`（如 `A000001`）、`item_id`、`public_features`（失物当前公开特征）。
3. 公布或撤下 `card`（与报失两类无关）→ 提醒号不变。
4. 撤下 `brand` → `GET /reports/R000001` 的 `alerts` 清空；
   刚撤下的提醒此时确认已读会得到 409。
5. 重新公布 `brand` → 发**新**提醒（如 `A000002`）。
6. `POST /reports/R000001/alerts/A000002/read` → 200，`already_read=false`；
   再次调用 → 200，`already_read=true`，`read_at` 不变。未读列表不再显示该条。
7. 重启服务后重查：报失号、未读提醒与已读记录都保留。

**认领与交还（知道失物号或需要核验）：**

8. `POST /items/{id}/publish` / `unpublish` 调整公告；`GET /announcements` 只看到当前公开项。
9. `POST /items/{id}/claims` 认领，报已公开类别（不计）+ 1 类未公开 → 无资格；
   `POST /claims/{id}/features` 补报第 2 类未公开 → `return_eligible=true`。
10. `POST /returns` 资格不足的另一份认领 → 409 退回；合格认领 → 200 交还。
    再次同一认领 → 200 且 `replayed=true`，返回原记录。
11. 交还后 `GET /announcements` 不再列出该失物，指向它的提醒立即消失。

## 测试

```bash
pip install -r requirements.txt pytest httpx
pytest -q
python scripts/smoke_test.py http://127.0.0.1:8000
```

冒烟脚本覆盖：公告公布/撤下、报失两类匹配、撤下使提醒消失、重新公布发新提醒、
无关线索不改提醒号、迟到的已读被退回、已读幂等、认领补报资格、交还与重报。
跑前请使用干净数据库（脚本会登记并交还失物）。

## 说明与取舍

- 特征比较为类别、值精确匹配（去除首尾空白，大小写敏感）；同一失物/同一认领内类别不可重复。
- 报失单固定两类、类别需不同；登记后不可改单，可另登记一份报失单。
- 提醒的公开特征在查询时按失物当前公开项实时生成，因此无关线索变化会反映在
  同一条提醒的内容里，但不会生成新提醒号。
- 已交还的失物冻结：不再接受公布、撤下、认领、补报，也不再出现在公告与提醒中。
- 接口未加鉴权，默认部署在站内可信网络；如需对外暴露，应在反向代理或应用层加保管员认证。
- 报失号/提醒号为递增序号（`R000001`/`A000001`），如需防猜测可改为随机不可预测的编码。
