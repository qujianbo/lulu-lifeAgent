# 生活管家 Agent

微信公众号生活管家 Agent 后端工程。

## 本地启动

```bash
cp .env.example .env
uv sync --dev
uv run uvicorn app.main:app --reload
```

健康检查：

```bash
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
```

本地后端调试接口：

```bash
open http://127.0.0.1:8000/debug/chat

curl http://127.0.0.1:8000/api/local/deepseek/ping

curl -X POST http://127.0.0.1:8000/api/local/chat \
  -H 'content-type: application/json' \
  -d '{"message":"明早 8 点待办：带身份证"}'
```

如果 `.env` 配置了 `ADMIN_TOKEN`，调试接口需要增加：

```bash
-H "x-admin-token: $ADMIN_TOKEN"
```

本机没有 Docker 或数据库时，`/readyz` 里的 `database`、`redis` 可能显示 `failed`；这表示依赖未连通，不影响先调通 DeepSeek 和本地 Agent 接口。

## LangSmith Agent 监控

LangSmith 默认关闭。创建 LangSmith 项目并确认对话数据的上传与保留策略后，在 `.env` 配置：

```text
LANGSMITH_ENABLED=true
LANGSMITH_API_KEY=你的 key
LANGSMITH_PROJECT=life-agent-local
LANGSMITH_AGENT_VERSION=本次发布版本或 Git commit
LANGSMITH_USER_HASH_SALT=用于用户标识脱敏的随机强密钥
LANGSMITH_JUDGE_SAMPLE_RATE=0.10
```

开启后，每次聊天会生成 `life_agent_chat` Trace。聊天响应包含 `session_id` 和
`trace_id`；同一浏览器会话复用 `session_id`，并映射为 LangSmith 的 `thread_id`。
用户满意度反馈通过 `trace_id` 关联到具体回复。关闭 LangSmith 时聊天行为保持不变，
`trace_id` 返回 `null`。

### Token、成本与 Prometheus 指标

DeepSeek 响应中的 `prompt_tokens`、`completion_tokens` 和 `total_tokens` 会按一次
Agent 请求累计（包含 Planner 和最终回答的多次调用），并输出到聊天接口的
`llm_metrics`、LangSmith Trace 和消息日志。

`GET /metrics` 输出 Prometheus 格式指标，包括 HTTP 请求量/延迟、Agent 延迟、
LLM 调用量/token/估算费用和工具调用状态。费用估算默认为 0，需根据实际
模型价格配置：

```text
DEEPSEEK_INPUT_COST_PER_MILLION_USD=0
DEEPSEEK_OUTPUT_COST_PER_MILLION_USD=0
```

## 日志与 LLM 调用边界

应用保留 Python `logging` 作为统一门面，并将所有标准库日志交给
`Loguru` 管理。Loguru 通过 `enqueue=True` 提供非阻塞队列，并原生负责 JSON、
rotation 和 retention。Web 与 Scheduler 分别写入 `LOG_DIR/web` 和
`LOG_DIR/scheduler`，避免独立进程争用同一轮转文件。可配置：

```text
LOG_LEVEL=INFO
LOG_DIR=logs
LOG_MAX_BYTES=20971520
LOG_RETENTION=10 days
```

DeepSeek `chat` 由 Around 装饰器统一包装，使用 `tenacity` 对超时、网络错误、
HTTP 408/409/429 和 5xx 进行带随机抖动的指数退避。日志只记录模型、尝试次数、
耗时、token 和错误分类，不记录 prompt 正文。

```text
LLM_MAX_ATTEMPTS=3
LLM_RETRY_BASE_SECONDS=0.5
LLM_RETRY_MAX_SECONDS=8
```

## Docker Compose

```bash
docker compose up --build
```

MVP 初期目标是在阿里云轻量应用服务器上用 Docker Compose 部署所有服务。

## 阿里云服务器部署

服务器首次部署：

```bash
git clone git@github.com:qujianbo/lulu-lifeAgent.git
cd lulu-lifeAgent
cp .env.example .env
```

编辑服务器本地 `.env`，至少补充：

```text
APP_ENV=prod
POSTGRES_PASSWORD=换成强密码
DATABASE_URL=postgresql+asyncpg://life_agent:同一个强密码@postgres:5432/life_agent
REDIS_URL=redis://redis:6379/0
DEEPSEEK_API_KEY=你的 key
DEEPSEEK_MODEL=deepseek-v4-pro
ADMIN_TOKEN=换成强 token
PUBLIC_BASE_URL=https://你的域名
BRIEFING_RSS_URLS=https://36kr.com/feed,https://sspai.com/feed,https://www.solidot.org/index.rss,https://feeds.feedburner.com/ruanyifeng,https://www.technologyreview.com/feed/
BRIEFING_RSS_TIMEOUT_SECONDS=8
```

启动和迁移：

```bash
docker compose up -d --build postgres redis
docker compose run --rm migrate
docker compose up -d --build app scheduler
```

验证：

```bash
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz
curl -H "x-admin-token: $ADMIN_TOKEN" http://127.0.0.1:8000/api/local/deepseek/ping
curl -H "x-admin-token: $ADMIN_TOKEN" \
  -H 'content-type: application/json' \
  -X POST http://127.0.0.1:8000/api/local/chat \
  -d '{"message":"明早 8 点待办：带身份证"}'
curl -H "x-admin-token: $ADMIN_TOKEN" http://127.0.0.1:8000/api/local/briefing/preview
```

后续更新代码：

```bash
git pull
docker compose run --rm migrate
docker compose up -d --build app scheduler
```

本地一键同步并重启服务器：

```bash
scripts/deploy_server.sh
```

脚本会同步代码、执行迁移、重启 `app scheduler`，并检查 `/healthz` 和 `/debug/chat`。

依赖或 Dockerfile 变更时使用：

```bash
scripts/deploy_server.sh --build
```

手动备份服务器 PostgreSQL：

```bash
scripts/backup_postgres.sh
```

服务器冒烟测试：

```bash
scripts/smoke_server.sh
```

PostgreSQL 和 Redis 只绑定服务器本机 `127.0.0.1`，不要对公网开放。FastAPI 当前暴露 `8000` 端口，正式接入域名时建议放到 Nginx/Caddy 后面。

## 成本口径

MVP 启动成本需要单独计入微信公众号认证费用：300 元/年。云资源费用另算，包括阿里云轻量应用服务器、域名/证书、备份空间，以及后续 DeepSeek API 调用费用。

## 接入顺序

当前优先在本地调通后端接口、DeepSeek 调用、数据库迁移和核心业务功能。微信公众号服务器回调、菜单、标签和主动推送放到后续联调阶段接入。

## RSS 资讯源

`BRIEFING_RSS_URLS` 使用英文逗号分隔多个 RSS/Atom URL。MVP 建议先覆盖：

- 科技/创业：`https://36kr.com/feed`
- 数字生活：`https://sspai.com/feed`
- 开源/安全/科技快讯：`https://www.solidot.org/index.rss`
- 技术周刊：`https://feeds.feedburner.com/ruanyifeng`
- 国际科技/AI：`https://www.technologyreview.com/feed/`

可选扩展：

- 36氪文章：`https://36kr.com/feed-article`
- 36氪快讯/财经：`https://36kr.com/feed-newsflash`
- Hacker News：`https://hnrss.org/frontpage`
- Wired：`https://www.wired.com/feed/rss`

## 镜像版本策略

生产镜像锁定到小版本，避免浮动 tag 自动变化导致构建或运行行为漂移。

当前基础镜像：

- `python:3.11.15-slim-bookworm`
- `postgres:16.14-alpine`
- `redis:7.4.9-alpine`
- `ghcr.io/astral-sh/uv:0.5.30`

升级策略：

- Patch 版本可在本地测试、迁移测试和冒烟测试通过后升级。
- Minor/Major 版本升级需要单独评估兼容性，尤其是 PostgreSQL 和 Redis。
- 数据库镜像升级前必须先备份数据卷。
- 生产发布时保留上一版镜像和数据库备份，便于回滚。

### Web 聊天流式响应

`/chat` 使用 `POST /api/beta/chat/stream`，请求 JSON 为
`{"message":"你好","session_id":null}`，通过登录 Cookie 鉴权。
响应类型为 `text/event-stream`，前端使用 `fetch` 读取 POST 响应流：

- `status`：处理状态，`{"message":"正在思考与处理…"}`。
- `delta`：最终回答的文本增量，`{"content":"你好"}`。规划和工具参数不推送给前端。
- `done`：完整的 `LocalChatResponse`，包括 `content`、`session_id`、`trace_id`；会话事务保存成功后才发送。
- `error`：流内失败，`{"message":"…"}`。收到后停止读取，保留可见的部分回答。
- 等待生成时每 15 秒发送 SSE 注释心跳。鉴权、请求校验失败仍返回 HTTP 错误。

最终回答通过 DeepSeek/LiteLLM 的模型流直接推送；澄清问题和直接工具回复以单个
`delta` 返回。原有 `/api/beta/chat` 和本地调试 JSON 接口保留兼容。
停止生成或断开连接会取消当前生成任务、关闭模型连接，并回滚尚未提交的数据库事务；
已完成的外部操作不保证撤回。不自动重试聊天请求，也不支持 `Last-Event-ID` 断点续传，
刷新后以服务端已保存的历史为准。

反向代理须关闭该接口的响应缓冲和缓存，并允许长连接；服务端已设置
`X-Accel-Buffering: no` 和 `Cache-Control: no-cache, no-transform`。
代理读取超时应大于 15 秒心跳间隔。部署后可用已登录的 Cookie 配合 `curl -N`
检查事件是否逐条到达。

相关回归检查：

```bash
uv run pytest -q tests/test_chat_stream.py tests/test_deepseek_provider.py tests/test_agent_graph.py
node --test tests/test_chat_ui.cjs
```

## 按需加载 Skills

设置 `SKILLS_ENABLED=true`，将技能放在 `skills/<name>/SKILL.md`，或用
`SKILLS_DIRECTORIES` 指定多个逗号分隔的目录（相对路径基于进程工作目录）。
文件以 YAML frontmatter 开始，包含 `name` 和 `description`，正文为 Markdown 指令。
`description` 应写明适用任务与关键词，支持 YAML 多行描述。

启动时只读取元数据并建立倒排索引；每轮按当前用户消息匹配名称与描述，
仅将选中技能正文提供给规划器和回答模型。中文使用 jieba 搜索引擎模式分词，英文保留完整单词及技能名；
这不是语义检索，可通过描述补充同义词，或使用 `$name` 显式优先选择技能。
没有匹配时不加载。默认最多 3 个、正文总计 12000 字符，可分别用
`SKILLS_MAX_LOADED` 和 `SKILLS_CHARACTER_BUDGET` 调整。
超过剩余预算的技能跳过，不截断指令。技能不会新增可调用工具或权限。

元数据索引在重启后更新，正文每次按需读取。重复名称优先使用前面的目录，
无效文件跳过并记录日志；引用文件与脚本不会自动加载或执行。
