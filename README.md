# 车站失物招领 API（FastAPI + SQLite）

车站公布失物线索供失主找来，同时保留部分特征用于认领核对。保管员可公布/撤下特征；
失主可提交认领、多次补报特征；系统按“从未公开的特征答对至少两类”判定交还资格。

## 业务规则

| 规则 | 实现方式 |
| --- | --- |
| 公布/撤下特征由保管员操作 | `POST /items/{id}/publish`、`/unpublish`，撤下只改 `is_public` |
| 一经公开的类别永久退出核对，撤下也一样 | `features.ever_published` 置 1 后永不回退 |
| 一件失物可有多份认领，可补报特征 | `claims` + `claim_features`，补报按（认领,类别）覆盖 |
| 至少答对两类**从未公开**的特征才有资格 | 动态统计 `ever_published=0` 且类别、值均匹配的特征数，阈值 2 |
| 查认领只给交还资格 | 认领视图只含 `return_eligible`/`matched_never_published` 数量，不含核对明细 |
| 公告只显示当前公开项 | `/announcements` 仅返回 `is_public=1` 的特征 |
| 交还时复核最新资格 | 交还事务内重新统计，资格不足返回 409 退回，不改现状 |
| 一件失物只能交还一次 | `returns.item_id UNIQUE` + `BEGIN IMMEDIATE` 串行化并发交还 |
| 同一认领重报交还返回原记录 | 命中既有交还记录时返回 200、`replayed=true`、原 `return_id` |
| 重启后继续办理 | SQLite 文件落盘（Docker 卷 `/data`），启动时 `CREATE TABLE IF NOT EXISTS` |

## 目录结构

```
app/            FastAPI 应用（db.py 持久化层、schemas.py 模型、main.py 接口）
tests/          pytest 端到端测试（13 个用例）
scripts/smoke_test.py  对运行中服务的冒烟脚本
Dockerfile / docker-compose.yml
```

## Docker Compose 启动

```bash
docker compose up --build -d
# 打开交互文档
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

## /docs 试走流程（与 scripts/smoke_test.py 一致）

1. `POST /items` 登记失物，带 4 类特征（color/brand/card/scratch）。
2. `POST /items/{id}/publish` 公布 color；`GET /announcements` 只看到 color。
3. `POST /items/{id}/unpublish` 撤下 color；公告清空，但详情中 `ever_published=true`。
4. `POST /items/{id}/claims` 认领，报 color（已公开，不计）+ brand（1 类）→ 无资格。
5. `POST /claims/{id}/features` 补报 card → 2 类未公开答对 → `return_eligible=true`。
6. `POST /returns` 资格不足的另一份认领 → 409 退回；合格认领 → 200 交还。
7. 再次 `POST /returns` 同一认领 → 200 且 `replayed=true`，返回原记录。
8. 重启服务后重查/重报，数据与资格不变。

## 测试

```bash
pip install pytest httpx
pytest -q
python scripts/smoke_test.py http://127.0.0.1:8000
```

## 说明与取舍

- 特征比较为类别、值精确匹配（去除首尾空白，大小写敏感）；同一失物/同一认领内类别不可重复。
- 已交还的失物冻结：不再接受公布、撤下、认领、补报。
- 接口未加鉴权，默认部署在站内可信网络；如需对外暴露，应在反向代理或应用层加保管员认证。
