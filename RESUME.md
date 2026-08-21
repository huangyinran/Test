# 项目进度恢复说明

更新时间：2026-08-10
当前版本：`0.7.5`

## 项目目标

构建一个本地项目制作 Agent。用户通过多轮对话让 Agent 在指定工作目录中检查、创建和修改项目文件；对话历史持久保存，可以新建、切换并继续已有会话。

## 当前完成状态

已将原“访谈转 PRD”原型重构为项目对话工作台：

- FastAPI 后端与无构建步骤的单页 Web 前端。
- SQLite 持久化会话及消息历史。
- 新建多个对话、切换对话、恢复完整上下文。
- 每个对话创建时固定绑定一个工作目录。
- Agent 可列出目录、读取 UTF-8 文本文件并提出文件修改提案。
- 文件修改不会由模型直接写入；前端展示统一 diff，由用户批准后才写入。
- 提案批准时校验原文件哈希，避免覆盖提案生成后发生的其他改动。
- 已增加工作流运行、事件和修改提案数据表，用于记录执行状态及审批过程。
- 每次用户请求在调用模型前强制检索工作目录下 `knowledge/` 中的 Markdown/TXT 知识资料。
- Agent 也可通过 `search_knowledge` 工具进行补充检索，结果包含来源路径。
- 工作流已抽取到版本化 JSON 定义，当前为 `controlled_project_change` v2。
- Agent 可用工具白名单来自工作流定义，流程状态转换由工作流服务统一处理。
- 页面新增知识库管理入口，可列出、保存和删除工作目录 `knowledge/` 下的文档。
- 知识文档 API 限制在绑定工作目录内，仅允许 `.md` 和 `.txt`，单个文档最多 2MB。
- 会话详情返回工作流运行记录，页面标题区域显示最近工作流的步骤和状态。
- 可通过 API 查询工作流运行及完整事件轨迹。
- 知识库已升级为持久化分块索引，索引保存在 `knowledge/.agent-index.json`。
- 配置 `OPENAI_EMBEDDING_MODEL` 后启用 Embeddings 向量检索，并与关键词分数混合排序。
- Embeddings 未配置或中转站调用失败时自动降级为关键词检索，不阻断 Agent。
- 知识库管理页面显示索引模式、分块数量和模型，并支持手动重建索引。
- 知识库页面支持批量上传 PDF、DOCX、Markdown 和 TXT，每批最多 20 个、单文件最多 10MB。
- PDF 按页提取文本，DOCX 提取非空段落；导入结果保存为 `knowledge/imported/*.md` 后进入索引。
- 导入文件名会净化并附加内容哈希，避免路径越界和同名内容互相覆盖。
- 批量导入按文件返回成功或失败，单个坏文件不会阻断整批其他文件。
- 消息执行新增 NDJSON 流式接口，前端实时显示工作流启动、工具开始/完成、提案创建、完成或失败状态。
- 流式执行在后台线程中完成，浏览器停止读取时仍会持久化最终消息和工作流结果。
- 页面执行期间提供取消按钮；取消状态不会被稍后返回的模型结果覆盖。
- 前端已重构为 Agent Control Center：左侧历史对话、中间交流与审批、右侧任务进度/事件时间线/设置。
- 顶部仪表盘展示对话数、消息数、活动工作流和待审批变更数。
- 支持会话重命名和删除；存在活动工作流时拒绝删除，且不会删除绑定工作目录文件。
- 新增跨会话最近任务列表、进度条和完整事件时间线。
- 修复同步消息路径重复记录 `proposal_created` 事件及流式路径漏记该事件的问题。
- SQLite 已启用 WAL、外键约束、10 秒 busy timeout，以适应流式后台线程并发写入。
- 执行期间右侧自动切换到实时事件日志，不再只显示进度条和最终结果。
- 实时日志展示知识检索来源、模型调用轮次、工具名称、安全过滤后的参数、工具结果摘要和提案路径。
- 工具事件同步写入 `workflow_events`，刷新页面后仍可恢复完整操作记录。
- 为避免泄露或产生超大日志，文件提案内容不直接写入事件参数，仅记录内容长度；工具结果摘要最多保留 500 字符。
- 针对中转站瞬时 500、429、连接失败、超时及 `upstream error/do request failed` 增加最多 5 次指数退避重试。
- 重试包含随机抖动并限制最大等待时间；每次重试写入实时日志和 `workflow_events`。
- Schema 400 等确定性错误不会重试；OpenAI SDK 内层重试已关闭，避免与 Agent 重试叠加。
- 实时执行日志和历史事件改为最新记录置顶；重新进入活动会话后每 2 秒轮询刷新事件。
- 同一会话严格限制一个活动工作流；`running` 或 `waiting_for_approval` 时前端锁定输入，后端同步/流式接口也返回 409。
- 重新进入活动会话后仍可取消任务；完成、失败、取消或处理完审批后才可发送下一任务。
- Agent 最终答复强制包含“如何使用”，优先给出实际启动、访问和验证方式；未确认命令时明确要求继续读取项目说明，不编造命令。
- 会话锁定只依据最新工作流状态，旧的异常 `running` 记录不会阻塞已经完成的新任务。
- 服务启动时自动将进程重启遗留的 `running` 工作流标记为 `failed/interrupted`，并写入 `server_restarted` 审计事件。
- 文件路径限制在绑定工作目录内，拒绝 `../` 等越界访问。
- 每个对话可独立设置模型及推理强度。
- 内置模型选项为 `gpt-5.6`、`gpt-5.6-sol`、`gpt-5.6-terra`、`gpt-5.6-luna`，并与 `AVAILABLE_MODELS` 自定义项合并。
- 未选择对话时可保存新对话的默认模型和推理强度（浏览器 localStorage）。
- 新建对话窗口自动填入当前项目目录。
- 左侧显示当前工作目录、脱敏后的 API 地址和余额状态。
- 可选接入中转站余额 JSON 接口。
- 当前自动测试结果：`20 passed`。

## 启动方式

在项目根目录运行：

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --reload
```

访问：

- 工作台：http://127.0.0.1:8000/
- API 文档：http://127.0.0.1:8000/docs
- 健康检查：http://127.0.0.1:8000/health

如前端没有更新，使用 `Ctrl + F5` 强制刷新。

运行测试：

```powershell
.\.venv\Scripts\pytest.exe -q
```

## 环境配置

`.env` 已存在且 KEY 已填写。不要显示、覆盖或提交该文件。

配置格式：

```env
OPENAI_API_KEY=中转站KEY
OPENAI_BASE_URL=https://中转站域名/v1
OPENAI_MODEL=gpt-5.6
AVAILABLE_MODELS=gpt-5.5,gpt-5.6
DATABASE_PATH=data/agent.db
# 可选；中转站支持 /v1/embeddings 时启用混合向量检索
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
```

余额查询是可选能力。中转站提供 JSON 余额接口时可增加：

```env
BALANCE_API_URL=https://中转站的余额接口
BALANCE_JSON_FIELD=balance
```

嵌套字段可以使用点路径，例如 `data.remaining`。

## 当前数据结构

### conversations

- `id`
- `title`
- `workspace_path`
- `model`
- `reasoning_effort`
- `created_at`
- `updated_at`

### messages

- `id`
- `conversation_id`
- `role`
- `content`
- `created_at`

### workflow_runs

- 工作流、版本、当前步骤和运行状态。
- 输入、状态及创建/更新时间。

### workflow_events

- 工作流每一步的开始、提案创建、批准或拒绝事件。

### change_proposals

- 目标路径、修改原因、完整新内容和统一 diff。
- 原文件哈希、审批状态及决定时间。

旧版 Interview/PRD 数据表没有被删除，但新版界面不再使用。

## 当前 API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/runtime` | 获取脱敏运行配置、模型列表和余额状态 |
| GET | `/conversations` | 获取会话列表 |
| POST | `/conversations` | 创建并绑定工作目录 |
| GET | `/conversations/{id}` | 获取会话及消息历史 |
| PATCH | `/conversations/{id}` | 更新标题、模型或推理强度 |
| POST | `/conversations/{id}/messages` | 发送消息并执行 Agent |
| GET | `/conversations/{id}/proposals` | 获取会话的文件修改提案 |
| POST | `/proposals/{id}/decision` | 批准并写入或拒绝修改提案 |
| GET | `/conversations/{id}/knowledge` | 获取当前项目的知识文档列表 |
| PUT | `/conversations/{id}/knowledge` | 创建或更新 Markdown/TXT 知识文档 |
| DELETE | `/conversations/{id}/knowledge/{path}` | 删除指定知识文档 |
| GET | `/conversations/{id}/workflows` | 获取会话的工作流运行记录 |
| GET | `/workflows/{id}/events` | 获取一次工作流的完整事件轨迹 |
| GET | `/conversations/{id}/knowledge-index` | 获取知识索引模式和分块状态 |
| POST | `/conversations/{id}/knowledge-index/rebuild` | 手动重建关键词/向量索引 |
| POST | `/conversations/{id}/knowledge/import` | 批量导入 PDF/DOCX/Markdown/TXT 并重建索引 |
| POST | `/conversations/{id}/messages/stream` | 以 NDJSON 实时返回工作流和工具执行事件 |
| POST | `/workflows/{id}/cancel` | 取消仍在运行或等待审批的工作流 |
| GET | `/dashboard` | 获取全局统计及最近工作流和进度 |
| DELETE | `/conversations/{id}` | 删除非活动会话及其历史数据，不删除项目文件 |

## 主要文件

- `app/main.py`：应用、运行信息及会话 API。
- `app/agent.py`：Responses API 调用和文件工具循环。
- `app/knowledge.py`：本地 Markdown/TXT 知识库检索及来源格式化。
- `app/workflow.py`：加载版本化工作流并统一处理状态转换和工具白名单。
- `workflows/controlled_project_change.json`：当前受控项目修改流程定义。
- `app/db.py`：SQLite 会话与消息持久化。
- `app/schemas.py`：Pydantic 请求及响应模型。
- `web/index.html`：Agent Control Center 三栏控制台结构。
- `web/app.js`：仪表盘、历史对话、交流、任务进度、事件时间线、审批和知识库交互。
- `web/styles.css`：控制台桌面及响应式移动端样式。
- `tests/test_api.py`：会话、工作流、审批、知识库、流式事件、仪表盘和路径隔离测试。

## 已知限制与风险

- 尚未使用真实中转站完成一次端到端工具调用；中转站必须兼容 Responses API 和 function tools。
- 已修复中转站严格 Function Schema 校验：所有 `strict: true` 工具的 `required` 现在完整包含 `properties` 中的字段。
- 当前批准提案后仍以完整内容写入目标文件，但已经有 diff、人工确认和过期检测。
- 扫描版 PDF 如果没有文字层将无法提取内容，尚未集成 OCR。
- DOCX 当前提取普通段落，尚未专门解析表格、页眉、页脚和批注。
- 向量检索依赖中转站兼容 `/v1/embeddings`；不兼容时状态显示 `fallback` 并使用关键词检索。
- 只处理 UTF-8 文本文件，不支持图片、二进制文件和终端命令。
- 旧版消息接口仍为同步调用；页面已切换到新的流式事件接口。
- 当前流式接口实时传输执行事件和最终回答，尚未实现模型文本逐 token 增量输出。
- 已发出的单次模型 HTTP 请求不能被立即中止；取消后会阻止继续执行和覆盖取消状态。
- 工作目录创建后不能修改，需要新建对话来绑定其他目录。
- 模型列表来自 `AVAILABLE_MODELS`，不会自动探测中转站可用模型。
- 余额接口不是统一标准，需要按中转站实际响应配置。
- 当前目录尚未初始化 Git；正式让 Agent 修改重要项目之前应先建立版本基线。
- 测试存在一条 FastAPI/Starlette TestClient 弃用警告，不影响通过。

## 建议下一步

1. 在页面创建测试对话，发送“先检查当前项目，不要修改”，验证真实中转站的 Responses 工具调用。
2. 验证中转站是否支持 `/v1/embeddings`；不支持时继续使用关键词降级，或切换本地 Embedding 模型。
3. 实现真正的模型文本逐 token 输出，并为模型与工具调用增加超时、重试和断线恢复。
4. 将当前单一工作流扩展为通用步骤执行器，支持多个版本化流程、暂停和恢复。
5. 增加安全的终端命令工具、命令白名单、执行超时和人工审批。
6. 初始化 Git，在 Agent 修改前后展示 Git diff，并提供可恢复的版本基线。
7. 增加上下文压缩和摘要，避免长会话重复发送完整历史。
8. 增加扫描 PDF OCR、DOCX 表格解析，以及大规模知识库的 pgvector/Chroma 方案。
9. 如需多人或远程部署，增加登录、工作区权限隔离、数据库迁移和生产部署配置。

## 下次恢复工作提示

```text
请读取项目根目录的 RESUME.md 和当前代码，恢复 Agent Control Center 0.7.0 的开发进度。不要读取或输出 .env 中的 KEY。先运行测试并检查工作区现状，再通过页面验证真实中转站的 Responses API、function tools 和可选 embeddings；之后从“建议下一步”继续。
```
