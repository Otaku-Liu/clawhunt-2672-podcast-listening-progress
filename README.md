# 收听进度存储与断点续听接口（ClawHunt #2672）

会员空间平台 · 创始人播客栏目 · 后端模块。实现会员收听进度存储，支撑「继续收听」与列表页进度展示。
**本表不作为统计口径**：收听统计以收听埋点为准。

技术栈：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16 / Redis（限流）。
验收测试使用真实 PostgreSQL 16 + Redis；无环境变量时也支持快速 SQLite 单元回归。

---

## 1. 安装与启动

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env        # 按需修改，全部配置只从环境变量读取
set -a && . ./.env && set +a

alembic upgrade head        # 建表
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

健康检查：`GET /healthz` → `{"status":"ok"}`
OpenAPI 文档：`http://localhost:8000/docs`

## 2. 测试

**验收模式（真实 PostgreSQL 16 + Redis）**：本机安装 Docker 后执行：

```bash
source .venv/bin/activate
set -o pipefail
./scripts/verify-integration.sh 2>&1 | tee TEST_OUTPUT.txt
```

脚本创建两个独立的临时容器，只绑定本机随机端口，通过 `DATABASE_URL`、`REDIS_URL` 连接；
先运行 `alembic upgrade head`，再检查迁移和运行全部 16 个测试，记录实际服务版本，退出时清理容器。
限流用真实 Redis `SET NX EX`，等待真实时间；验证 PostgreSQL `SELECT ... FOR UPDATE`、Redis TTL、
202 请求不执行 SQL 且所有数据库字段不变。完整真实输出见 `TEST_OUTPUT.txt`。

也可以使用自行启动的**专用空测试库**（PostgreSQL 16，库名必须以 `_test` 结尾；Redis 使用专用空实例或逻辑库）：

```bash
export DATABASE_URL='postgresql+psycopg://user:password@localhost:5432/podcast_test'
export REDIS_URL='redis://localhost:6379/0'
export PROGRESS_RATE_LIMIT_SECONDS=10
alembic upgrade head
python -m pytest -v
```

不要指向生产数据：测试会清理专用库内的测试行与 Redis 限流键。两环境变量均未设置时，可执行快速离线回归：

```bash
unset DATABASE_URL REDIS_URL
python -m pytest -v
```

离线模式使用临时 SQLite 和可注入时钟，不作为生产栈验收证据。

## 3. 环境变量

| 变量 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `DATABASE_URL` | 是（生产） | `sqlite+pysqlite:///./listening_progress.db` | 生产示例：`postgresql+psycopg://user:pass@host:5432/db` |
| `REDIS_URL` | 建议 | 空 | 限流用 Redis。为空时退化为进程内限流（仅单进程有效） |
| `PROGRESS_RATE_LIMIT_SECONDS` | 否 | `10` | 同一用户同一节目写入限流窗口 |
| `PROGRESS_BATCH_LIMIT` | 否 | `30` | 批量查询上限 |
| `PROGRESS_HISTORY_LIMIT` | 否 | `20` | 历史记录条数 |
| `SQL_ECHO` | 否 | `false` | 打印 SQL |

## 4. 数据模型：`listening_progress`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | UUID | 主键 |
| `org_id` / `site_id` | varchar(64) | 租户 / 站点 |
| `user_id` | varchar(64) | 会员 ID |
| `episode_id` | varchar(64) | 节目 ID |
| `position_sec` | int | 最近一次上报的位置（秒），可因回拖而减小 |
| `max_position_sec` | int | 历史最大位置（秒），**只增不减** |
| `completed` | bool | 是否听完 |
| `completed_at` | timestamptz | 首次置为完成的时间 |
| `last_played_at` | timestamptz | **已接受写入中最大的 client_ts**（用于乱序判定） |
| `created_at` / `created_by` / `updated_at` / `deleted_at` | — | 统一审计字段，软删除 |

约束：`UNIQUE(user_id, episode_id)`；索引 `(user_id, last_played_at)`。
迁移：`alembic/versions/0001_listening_progress.py`（`alembic upgrade head`）。

> 说明：表字段严格按任务清单实现，未额外增加 `client_ts` 列；乱序判定复用
> `last_played_at` 保存「已接受写入的最大 client_ts」，语义等价且不改变表结构。

## 5. 接口

### 5.1 `PUT /api/mini/podcast/episodes/{id}/progress`

```json
{"position_sec": 900, "duration_sec": 1000, "client_ts": "2026-12-13T01:00:11+00:00", "ended": false}
```

规则与顺序：

1. **访客**（无身份）→ `200`，`persisted=false`，不落库。
2. **限流**：同一 `user_id + episode_id` 每 10 秒只接受 1 次写入（Redis `SET NX EX`）；
   超出返回 **`202`**，`reason=rate_limited`，带 `Retry-After`，**不落库**。
3. **乱序**：`client_ts <= last_played_at` 的写入被完全忽略，返回 `200`、`applied=false`、
   `reason=stale_client_ts`，响应体回显库中现有状态，数据库不变。
4. **upsert**：`position_sec` 覆盖为本次值；`max_position_sec = max(旧值, 本次)`。
5. **完成**：`position_sec >= duration_sec * 0.9` 或 `ended=true` → `completed=true`，
   首次完成时写 `completed_at`；完成后不因回拖而回退。
6. `last_played_at = max(旧值, client_ts)`。

响应（200）：`{episode_id, applied, persisted, position_sec, max_position_sec, completed, completed_at, last_played_at}`

`client_ts` 必须带时区偏移（设备时钟差异需要显式时区）；`position_sec >= 0`、`duration_sec > 0`。

### 5.2 `GET /api/mini/podcast/progress?episode_ids=a,b,c`

批量查询，逗号分隔，去重后最多 **30** 个（超出或为空 → `422`）。按请求顺序返回，未收录的
节目直接省略。访客返回空列表。

```json
{"items":[{"episode_id":"a","position_sec":300,"max_position_sec":640,"completed":false,"completed_at":null,"last_played_at":"2026-12-13T01:00:30Z"}]}
```

### 5.3 `GET /api/mini/podcast/history`

当前用户最近 **20** 条记录，按 `last_played_at` 倒序（软删除记录不返回）。访客返回空列表。

## 6. 验收标准对照

| 验收标准 | 实现 | 测试 |
| --- | --- | --- |
| 1. 乱序两次写入保存 client_ts 较晚的一次 | `last_played_at` 作为水位线，旧 `client_ts` 直接忽略 | `tests/test_out_of_order.py::test_out_of_order_write_keeps_later_client_ts` / `test_equal_client_ts_is_ignored` |
| 2. 10 秒内第二次写入返回 202 且数据库不变 | Redis `SET NX EX 10`（无 Redis 时进程内限流），命中即返回 202 且不触库 | `tests/test_throttle.py::test_second_write_within_window_returns_202_without_mutation` |
| 3. position_sec ≥ 时长 90% → completed=true | 整数比较 `pos*10 >= dur*9`，并写 `completed_at` | `tests/test_completion.py::test_completed_at_90_percent` / `test_completion_boundary_rounding` |

附加覆盖：`max_position_sec` 只增不减、完成状态粘滞、`ended` 显式完成、批量顺序与 30 上限、
历史 20 条与按用户隔离、访客不落库、非法参数 422。

## 7. 范围与假设

**范围内**：模型与 Alembic 迁移、三个接口、10 秒限流、接口测试、README。

**不在范围内**：节目元数据/音频存储、收听埋点与统计、推荐、客户端播放器、后台管理界面。

假设（如需变更请告知）：

1. **身份**：`app/auth.py` 为 S2-IAM 的接口桩，信任网关注入的 `X-User-Id` / `X-Org-Id` /
   `X-Site-Id`（或 `Authorization: Bearer <subject>`）。接入真实 IAM 时只替换 `get_principal`，
   路由契约不变。
2. **访客**：按「访客请求不落库」实现为接受但返回 `persisted=false`（不是 401），便于小程序端
   在未登录态直接播放且不触发错误提示。若希望未登录写入返回 401，只需改一行。
3. **`ended` 字段**：任务描述提到「客户端上报 ended」，请求体中作为可选布尔字段提供；原生播放器
   结束时置 `true`，或直接上报 ≥90% 位置。
4. **`last_played_at`** 语义取「客户端播放时间戳（水位线）」，而非服务端接收时间；这样乱序判定
   与表结构（无 `client_ts` 列）都成立。
5. 时区：所有时间 UTC 存储，`client_ts` 必须带偏移。
6. 限流按「用户 + 节目」，跨设备共享窗口；`202` 语义为「已接受但不处理」，客户端无需重试。
7. 无 Redis 时使用进程内限流，仅在单进程部署下正确；生产请配置 `REDIS_URL`。
8. `episode_id` 为外部 ID（varchar 64），本模块不校验节目是否存在（节目服务由其他工单提供）。

## 8. 目录结构

```
app/
  main.py            # 应用工厂，挂载限流器
  config.py          # 环境变量配置
  db.py              # engine / session
  models.py          # listening_progress 模型
  schemas.py         # 请求响应模型
  auth.py            # S2-IAM 接口桩
  rate_limit.py      # Redis / 进程内限流
  routers/podcast.py # 三个接口
alembic/             # 迁移
tests/               # pytest 用例
```

## 9. 保密与数据

仓库内全部为虚构测试数据（`user-001`、`ep-100` 等），不含任何真实个人信息、企业信息或客户名称，
不含任何密钥；配置一律来自环境变量。
