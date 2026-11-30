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
DEEPSEEK_MODEL=deepseek-flash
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

## 人生避坑建议

在聊天首页点击「人生避坑建议」查看资料导览，也可以直接提问，例如“第一次租房，押金条款要留意什么？”或“请总结第 15 章”。答疑返回完整条目供模型阅读，并保留备注里的条件。整章总结基于章节导言和每个条目的摘录，全书导览使用每章的导言。回复末尾提供固定版本的原文链接。

默认随应用提供已建好的 SQLite FTS5 索引，聊天时在本地检索，无需访问 GitHub。生成回答沿用现有模型配置。索引内含条目正文、行号、版本和原许可证。原作是 eternity4719 的[《高性价比人生指南》](https://github.com/eternity4719/HowToLiveBetter)，正文依据 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用。本项目做了结构化、分词和摘要整理。初始快照为 [d2de3fc](https://github.com/eternity4719/HowToLiveBetter/tree/d2de3fc8da8c109f082b3551d4d26e0fbb01641d/book)。

可通过 `LIFE_ADVICE_ENABLED=false` 关闭入口和工具。`LIFE_ADVICE_TOP_K` 和 `LIFE_ADVICE_CONTEXT_CHARS` 默认分别为 5 和 8000。领域 skill 由现有 `SKILLS_ENABLED` 控制。更新时从项目根目录传入已核对的完整 commit SHA：

```bash
PYTHONPATH=src uv run python scripts/sync_life_advice.py <完整commit-SHA>
```

也可用 `--archive` 从该 commit 的 GitHub 源码归档离线构建，用 `--output` 指定索引输出位置。先在临时文件完成解析和索引，再替换目标文件。Docker 默认使用镜像内的快照；如需独立更新，将索引所在**目录**挂载为只读，并将 `LIFE_ADVICE_INDEX_PATH` 指向容器内文件。更新后新的查询读到新版本，已有回答的引用仍指向原版本。

## 旅行规划

在聊天里直接说需求即可，例如「下周五去杭州玩三天，两个人，预算五千，喜欢博物馆」。
Agent 会调用独立规划子 Agent 生成逐日行程，包含时间线、片区、交通、餐食、预算、
行前清单和「需你确认」事项。

- 规划过程通过 SSE `progress` 事件展示：外层工具调用、子 Agent 的步骤
  （`write_todos`）和内部工具（查天气、校验、定稿）。步骤由模型按任务自拟 3–7 步。
- 行程不落库：修改（「第 2 天下午换成室内」）会读取上一版重新生成，并提示「上一版不再保留」；
  超过最近 20 条会话消息后无法再改旧行程。
- 行程日期在 7 天内时注入中央气象台预报；查不到就明确说明，不编造。
- 开放时间、票价、预约要求统一标注「需你确认」，不冒充实时数据。

配置：

```text
TRAVEL_ENABLED=true
TRAVEL_MODEL=                 # 空则继承 DEEPSEEK_MODEL
TRAVEL_MAX_DAYS=7
TRAVEL_LLM_MAX_TOKENS=6000
TRAVEL_MAX_PLAN_CHARS=4000
TRAVEL_MAX_MODEL_CALLS=8
TRAVEL_WEB_SEARCH_ENABLED=false
TRAVEL_AGENT_TIMEOUT_SECONDS=120
```

子 Agent 使用 `langchain-deepseek` 的 `ChatDeepSeek`（会带入 `langchain-openai`），
只影响旅行模块；现有 `DeepSeekProvider` 与其他工具不变。新增回归检查：

```bash
uv run pytest -q tests/test_travel_plan.py tests/test_travel_service.py \
  tests/test_travel_tools.py tests/test_travel_agent.py tests/test_chat_stream.py
```

## 天气查询评测

[评测集](tests/fixtures/weather_eval.jsonl) 有 42 个中文样例。28 个有首步路由标注，26 个有工具结果标注，12 个同时覆盖两层。默认时间固定为北京时间 2026-11-20 16:30，可由单条样例覆盖。模拟站点报告按站点和日期生成，涵盖实况、昼夜预报、区县重名、失效数据，以及跨月和跨年的相对日期。

### 运行与比较

在项目根目录运行。默认执行注册的天气工具、工具治理和聊天的直接回复格式化，HTTP 请求由本地模拟数据源响应。基线报告写入本地 `logs/evals/`，常规 `pytest` 也覆盖全部离线工具样例。

```bash
PYTHONPATH=src uv run --frozen python -m scripts.eval_weather --output logs/evals/weather-before.json
# 完成改动后，在同一组样例上比较
PYTHONPATH=src uv run --frozen python -m scripts.eval_weather \
  --baseline logs/evals/weather-before.json --output logs/evals/weather-after.json
```

要测真实路由，在两次运行中都加 `--planner`，沿用项目的 DeepSeek 或 LiteLLM 配置。每个有路由标注的样例向模型发送问题、固定时钟和样例会话上下文，记录第一次规划决策。工具层继续使用标注入参和固定数据源评分，因此能分别定位选错工具、传错参数和工具自身的错误。

对比采用其他框架的候选实现时，可以用 `--predictions 路径` 导入它实际产生的首步决策 JSONL。每行含 `id`、`action`，工具调用附 `tool_name` 和 `arguments`，追问附 `question`。缺失预测计为失败。导入的决策与实时规划器的输出使用相同路由计分口径，报告通过 `planner_source` 标明预测来源。

### 指标与初始基线

| 指标 | 分母与判定 | 2026-11-20 基线 |
| --- | --- | --- |
| 工具整例通过率 `tool_case_pass` | 26 个工具样例，每个样例的状态和错误码、回复必含与禁含字段、HTTP 请求数及适用的专项检查全部通过 | 26/26 |
| 来源完整率 `tool_provenance` | 14 个成功样例，返回数据和实际回复中的站点链接、发布时间均与标注一致，回复注明北京时间 | 14/14 |
| 异常场景无读数率 `tool_no_reading` | 12 个失败、待消歧或缺指定日预报的样例，回复非空且不含带温度、湿度或风力单位的数字 | 12/12 |
| 首步路由准确率 `route_accuracy` | 28 个路由样例，工具名或决策动作匹配。追问须为显式追问且问题非空 | 待实测 |
| 天气召回率、参数正确率 `weather_recall`、`weather_arguments` | 18 个应查天气的样例，前者要求选中天气工具，后者还要求正确的唯一站点、实况或预报模式、日期偏移及显式省份约束 | 待实测 |
| 非天气路由正确避开率 `non_weather_specificity` | 10 个应追问、外查或转其他业务的样例，须给出有效决策并避开天气工具。具体目标是否正确另计入路由准确率 | 待实测 |
| 规划耗时与用量 | 真实规划器逐个样例的墙钟耗时 P95（含该例的重试），以及有用量记录的模型调用数和 token 总量。范围到首步决策为止 | 待实测 |

依据逐例失败 ID 查退化原因，报告同时给出指标的百分点变化。离线样例要求全部通过；真实模型先记录基线，再解释每项变化，尤其关注猜错城市、把失效报告当实况或把其他业务错送天气工具。退出码 1 表示离线用例失败、预测缺失或出错，或有相对基线新增的失败项；2 表示输入或配置不适用。基线对比会校验数据集指纹和评分规则版本，扩充样例后应让旧实现和候选实现各跑一次。变更打分口径时同步更新脚本内的 `REPORT_VERSION`。

## Deep Agents 主聊天试运行

设置 `DEEP_AGENT_ENABLED=true`，并配置现有 DeepSeek 或 LiteLLM 网关。打开后，
主聊天由 Deep Agents 规划和执行只读任务。任务可调用查询与行程生成工具，
计划及工具执行状态通过现有聊天界面展示。适合用「比较几种周末活动，
预算 300 元，资料不全就换一个候选」检验交付效果。

当前阶段的对话可协助拟定提醒或备忘，实际写入仍通过对应业务入口完成。
WebSocket 运行中干预、跨轮任务恢复和审批写入属于后续阶段。可关闭开关恢复旧主图。
