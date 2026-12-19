# 验收复现指南（VERIFICATION）

## 真实服务验收（返工第 1 轮）

买家要求在 PostgreSQL 16 与 Redis 上验证全部用例。接口、业务逻辑与迁移不变；
测试通过 `DATABASE_URL` / `REDIS_URL` 选择真实模式，先执行 Alembic 迁移，
不使用 `Base.metadata.create_all`、SQLite 或内存限流替代真实服务。

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
set -o pipefail
./scripts/verify-integration.sh 2>&1 | tee TEST_OUTPUT.txt
```

依赖：Python 3.11+、Docker、官方 postgres:16 与 redis:7-alpine 镜像；无第三方账号。
脚本使用独立临时容器和本机随机端口，执行真实 `alembic upgrade head` / `current` / `check`，
打印服务版本，然后执行全量 pytest。完整实际输出见 `TEST_OUTPUT.txt`。
外部专用测试服务的配置方法见 README 第 2 节，切勿使用生产库。

以下单独测试命令应在配置好真实服务、执行迁移后运行；`clock.advance` 在真实模式使用 `time.sleep`，
实际等待 Redis 键自然过期，不模拟或人为清除正在验证的限流键。

## 逐条验收的复现命令与判定

### 验收 1：乱序写入保存 client_ts 较晚的一次

```bash
python -m pytest -v tests/test_out_of_order.py::test_out_of_order_write_keeps_later_client_ts
```

步骤：先写 `client_ts=01:00:30, position=300`；`clock.advance(11)` 越过限流窗口；
再写更早的 `client_ts=01:00:10, position=120`。
判定：第二次返回 `200`、`applied=false`、`reason=stale_client_ts`，且库内 `position_sec=300`、
`max_position_sec=300`、`last_played_at=01:00:30` 均未被旧写入覆盖；真实模式还断言 SQL 包含 `FOR UPDATE`。随后更新的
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
以及所有其他字段与写入前快照逐一相等，并断言 202 请求无 SQL；真实模式检查 Redis 中键值、TTL 和自然过期；`clock.advance(8)`（累计 11 秒）后同一请求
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
export DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/podcast_test
export REDIS_URL=redis://localhost:6379/0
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
export DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/podcast_test
export REDIS_URL=redis://localhost:6379/0
alembic upgrade head
alembic check     # -> No new upgrade operations detected
 # 如需回滚，仅在专用测试库中运行 alembic downgrade base
```
