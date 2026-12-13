# 验收复现指南（VERIFICATION）

三条验收标准均可离线复现：不需要 PostgreSQL、Redis 或任何外部服务。
测试使用临时 SQLite 文件与可注入时钟（`tests/conftest.py::FakeClock`），因此「10 秒窗口」
「乱序时间戳」都可确定性复现，不依赖真实等待或机器时间。

## 环境与依赖

- Python 3.11+（开发与验证使用 3.14）
- 依赖见 `requirements.txt`（FastAPI / SQLAlchemy 2 / Alembic / psycopg / redis / pytest / httpx）
- 生产运行时：PostgreSQL 16（`DATABASE_URL`）、Redis（`REDIS_URL`，用于 10 秒限流）
- 访问要求：仅需读取本仓库；无第三方账号、无密钥、无外网调用

## 一键复现

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -v
```

期望结果：`16 passed`（完整输出见 `TEST_OUTPUT.txt`）。

## 逐条验收的复现命令与判定

### 验收 1：乱序写入保存 client_ts 较晚的一次

```bash
python -m pytest -v tests/test_out_of_order.py::test_out_of_order_write_keeps_later_client_ts
```

步骤：先写 `client_ts=01:00:30, position=300`；`clock.advance(11)` 越过限流窗口；
再写更早的 `client_ts=01:00:10, position=120`。
判定：第二次返回 `200`、`applied=false`、`reason=stale_client_ts`，且库内 `position_sec=300`、
`max_position_sec=300`、`last_played_at=01:00:30` 均未被旧写入覆盖；随后更新的
`client_ts=01:02:00` 仍被接受（`applied=true`，`position_sec=420`）。

相关用例：`test_equal_client_ts_is_ignored`（等值时间戳同样忽略）、
`test_max_position_never_decreases_when_seeking_back`（回拖只改 position，不改 max）。

### 验收 2：10 秒内第二次写入返回 202 且数据库不变

```bash
python -m pytest -v tests/test_throttle.py::test_second_write_within_window_returns_202_without_mutation
```

步骤：第一次写入（200）→ `clock.advance(3)` 仍在窗口内 → 第二次写入。
判定：第二次 `202`、`reason=rate_limited`、`persisted=false`、`Retry-After: 10`；
表行数仍为 1；`position_sec / max_position_sec / completed / last_played_at / updated_at`
五个字段与写入前快照逐一相等（即完全未触库）；`clock.advance(8)`（累计 11 秒）后同一请求
返回 200 并落库。

相关用例：`test_throttle_is_scoped_per_episode_and_user`（不同节目/不同用户不共享窗口）。

### 验收 3：position_sec 达到时长 90% → completed=true

```bash
python -m pytest -v tests/test_completion.py
```

判定：`899/1000` → `completed=false`；`900/1000` → `completed=true` 且 `completed_at` 非空；
`891/990`（恰好 90%，整数比较 `pos*10 >= dur*9`）→ `completed=true`；
`ended=true` 可在 90% 之前直接完成；完成后回拖到 `100/1000` 仍为 `completed=true`。

## 手工接口验证（可选，需本机启动服务）

```bash
export DATABASE_URL=sqlite+pysqlite:////tmp/verify.db
alembic upgrade head
uvicorn app.main:app --port 8000 &

curl -s -X PUT localhost:8000/api/mini/podcast/episodes/ep-1/progress \
  -H 'X-User-Id: user-001' -H 'Content-Type: application/json' \
  -d '{"position_sec":950,"duration_sec":1000,"client_ts":"2026-12-13T01:00:00+00:00"}'
# -> applied=true, completed=true

curl -s -o /dev/null -w '%{http_code}\n' -X PUT localhost:8000/api/mini/podcast/episodes/ep-1/progress \
  -H 'X-User-Id: user-001' -H 'Content-Type: application/json' \
  -d '{"position_sec":960,"duration_sec":1000,"client_ts":"2026-12-13T01:00:05+00:00"}'
# -> 202（窗口内第二次写入）

curl -s 'localhost:8000/api/mini/podcast/progress?episode_ids=ep-1' -H 'X-User-Id: user-001'
# -> position_sec 仍为 950，未被 202 的写入改变
```

## 迁移校验

```bash
export DATABASE_URL=sqlite+pysqlite:////tmp/verify.db
alembic upgrade head
alembic check     # -> No new upgrade operations detected
alembic downgrade base
```
