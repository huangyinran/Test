# AI Agent 项目搭建与工作流实现指南

更新时间：2026-08-10

## 一、当前项目基础

当前项目已经具备以下基础能力：

- FastAPI 后端。
- 单页 Web 前端。
- SQLite 会话和消息持久化。
- 多轮对话及上下文恢复。
- Responses API 工具调用循环。
- 工作目录绑定和文件路径隔离。
- 目录查询、UTF-8 文件读取及文件覆写工具。

因此不需要推倒重来。下一阶段应该在现有项目上逐步增加：

1. 可控工作流。
2. 知识库检索。
3. 工具权限和人工审批。
4. 执行状态、审计记录与失败恢复。

核心原则：

> 模型负责理解、判断和生成；程序负责流程、权限、状态和安全。

不要只依赖一段很长的提示词要求模型遵守流程。关键流程必须由后端代码、状态机和权限检查强制执行。

## 二、推荐整体架构

```text
用户 / Web 前端
       │
       ▼
FastAPI API
       │
       ▼
工作流引擎 Workflow Engine
       │
       ├── 加载 Agent 规则
       ├── 判断当前步骤
       ├── 检索知识库
       ├── 调用模型
       ├── 执行工具
       ├── 验证结果
       └── 等待人工确认
              │
              ▼
      Responses API / Agents SDK
              │
       ┌──────┼────────┐
       ▼      ▼        ▼
   文件工具  知识库   业务工具
             RAG      API/MCP
```

建议先实现一个 Agent。只有不同任务确实需要不同权限、提示词或评估标准时，再拆分为规划 Agent、执行 Agent、审核 Agent 等角色。

## 三、Agent 的三个核心层次

### 1. Agent 规则

规则需要明确：

- Agent 的角色。
- 可以执行的操作。
- 禁止执行的操作。
- 哪些情况必须询问用户。
- 输出必须满足的格式。

建议将规则保存为独立文件：

```text
agent_config/
├── identity.md
├── policies.md
├── output_rules.md
└── workflows/
    └── project_build.yaml
```

规则示例：

```markdown
# policies.md

- 修改文件前必须生成变更计划。
- 删除文件、执行命令、覆盖已有文件必须获得用户确认。
- 回答业务问题前必须查询知识库。
- 没有检索到依据时必须明确说明，不得编造。
- 工具失败后最多重试两次。
```

这些规则既要提供给模型，也要由后端强制检查。例如，在用户未确认时，后端不能允许调用真正写入文件的工具。

### 2. Agent 工具

工具是 Agent 真正执行操作的能力，例如：

- `list_files`
- `read_file`
- `search_knowledge`
- `propose_file_change`
- `apply_file_change`
- `run_command`
- `query_database`
- `call_business_api`

工具参数应使用严格的 JSON Schema：

```python
{
    "type": "function",
    "name": "search_knowledge",
    "description": "搜索内部知识库，回答业务问题前使用",
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "top_k": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10
            }
        },
        "required": ["query"],
        "additionalProperties": False
    },
    "strict": True
}
```

Responses API 可以使用 function calling、文件搜索和远程 MCP，并可通过 `tool_choice` 引导或限制工具选择。

官方文档：

- [Using tools](https://developers.openai.com/api/docs/guides/tools)
- [Function calling](https://developers.openai.com/api/docs/guides/function-calling)

### 3. 工作流

工作流需要明确：

- 当前执行到哪个步骤。
- 当前步骤允许调用哪些工具。
- 满足哪些条件才能进入下一步。
- 哪些步骤必须人工确认。
- 失败、取消或重试时如何转换状态。

可以先用 YAML 描述流程：

```yaml
id: project_build
version: 1

steps:
  - id: understand
    type: llm
    output_schema: RequirementAnalysis

  - id: retrieve_rules
    type: knowledge_search
    required: true

  - id: create_plan
    type: llm
    output_schema: ExecutionPlan

  - id: approve_plan
    type: human_approval

  - id: execute
    type: tool_loop
    allowed_tools:
      - list_files
      - read_file
      - propose_file_change

  - id: approve_changes
    type: human_approval

  - id: apply_changes
    type: deterministic
    allowed_tools:
      - apply_file_change

  - id: verify
    type: tool
    tool: run_tests

  - id: report
    type: llm
    output_schema: FinalReport
```

后端程序负责读取 YAML 并决定下一步。模型不能自行从 `create_plan` 跳过审批，直接进入 `apply_changes`。

## 四、知识库的实现方式

知识库一般采用 RAG：

```text
原始文档
  → 文本解析
  → 文本分段 Chunk
  → Embedding
  → 向量数据库
  → 相似度检索
  → 将相关内容提供给模型
```

### 方案 A：OpenAI File Search

适合快速完成第一版：

1. 上传 PDF、Markdown、Word 等资料。
2. 创建 Vector Store。
3. 将文件加入 Vector Store。
4. 等待文件索引状态变成 `completed`。
5. 调用 Responses API 时启用 `file_search`。

```python
response = client.responses.create(
    model=model,
    input=user_message,
    tools=[
        {
            "type": "file_search",
            "vector_store_ids": [vector_store_id],
        }
    ],
)
```

优点是开发速度快；缺点是文档需要上传，并且当前使用的中转站未必支持 Files、Vector Stores 和 File Search。

官方文档：

- [File Search 指南](https://developers.openai.com/api/docs/guides/tools-file-search#how-to-use)

### 方案 B：自建 RAG

考虑到项目目前使用中转站，最终更适合支持自建 RAG：

```text
knowledge/
├── raw/             原始资料
├── parser.py        文档解析
├── chunker.py       文本分段
├── indexer.py       建立索引
└── retriever.py     检索接口
```

向量数据库选择：

- 小型本地项目：Chroma 或 FAISS。
- 需要权限控制和复杂过滤：PostgreSQL + pgvector。
- 云端或大规模数据：Qdrant、Pinecone、Milvus。

建议将检索能力统一封装：

```python
class KnowledgeService:
    def search(
        self,
        query: str,
        collection_id: str,
        top_k: int = 5,
        filters: dict | None = None,
    ) -> list[KnowledgeChunk]:
        ...
```

每条检索结果应保留来源信息：

```python
class KnowledgeChunk:
    content: str
    document_id: str
    title: str
    page: int | None
    score: float
    metadata: dict
```

这样前端可以展示答案来自哪个文件、哪一页，而不是只显示无法验证的生成结果。

## 五、确保 Agent 必须读取知识库

不要只在提示词里写“回答前请查询知识库”。对于关键业务，应该由工作流强制执行检索：

```python
async def run_answer_workflow(state):
    if not state.retrieval_completed:
        chunks = knowledge.search(state.user_input)
        state.retrieved_chunks = chunks
        state.retrieval_completed = True
        save_state(state)

    response = await call_model(
        user_input=state.user_input,
        knowledge=state.retrieved_chunks,
    )
    return response
```

检索策略可以分成两种：

- 强制检索：制度问答、合同审核、业务规则检查等任务必须检索。
- 自主检索：普通问答由模型判断是否调用 `search_knowledge`。

对于关键流程，应优先采用强制检索。模型自主选择工具并不保证每次一定会调用知识库。

## 六、让工作流真正可控

### 1. 工作流状态机

建议增加以下数据表：

```text
workflow_runs
- id
- conversation_id
- workflow_id
- workflow_version
- current_step
- status
- input_json
- state_json
- created_at
- updated_at

workflow_events
- id
- run_id
- step_id
- event_type
- input_json
- output_json
- created_at

approvals
- id
- run_id
- step_id
- action
- payload_json
- status
- approved_by
- created_at
```

工作流状态可以包括：

```text
pending
running
waiting_for_approval
completed
failed
cancelled
```

### 2. 结构化输出

不要让模型仅通过自然语言表示下一步操作。要求模型输出符合 Schema 的结构化对象：

```json
{
  "summary": "需要修改登录逻辑",
  "operations": [
    {
      "type": "update_file",
      "path": "app/auth.py",
      "reason": "增加令牌过期检查"
    }
  ],
  "requires_approval": true
}
```

后端使用 Pydantic 验证。格式不合法时，应要求模型修正或终止当前步骤。

### 3. 工具权限分层

建议将工具分为：

- 只读工具：可以直接执行，例如知识检索、目录查看、读取文件。
- 可恢复写操作：执行前展示 diff，并允许用户撤销。
- 高风险操作：必须人工批准，例如删除文件、终端命令、发送外部消息。
- 禁止操作：完全不向模型注册。

### 4. 文件修改预览

当前项目的 `write_file` 会直接完整覆盖文件，这是最优先需要改进的部分。

推荐流程：

```text
propose_change
    ↓
生成统一 diff
    ↓
用户确认
    ↓
apply_change
    ↓
运行测试
```

## 七、当前项目的建议开发顺序

### 第一阶段：可控的单 Agent

- 保留现有 Responses API 工具循环。
- 增加统一的 Agent 系统规则。
- 将工具拆分为只读工具和写入工具。
- 增加 `propose_file_change`。
- 增加 diff 展示和用户确认。
- 记录每次工具调用及执行结果。

### 第二阶段：知识库

- 增加知识库和文档管理接口。
- 第一版支持 Markdown、TXT 和 PDF。
- 根据中转站能力选择 File Search 或自建 RAG。
- 增加 `search_knowledge` 工具。
- 在前端展示检索来源和引用。
- 对必须使用知识库的任务增加强制检索步骤。

### 第三阶段：工作流引擎

- 增加 `workflow_runs`、`workflow_events` 和 `approvals`。
- 使用 YAML 定义工作流。
- 实现步骤执行器和状态转换。
- 支持暂停、恢复、失败重试和取消。
- 在页面显示当前步骤和执行历史。

### 第四阶段：评估与生产安全

- 为每个工作流准备测试样例。
- 测试知识检索和引用是否正确。
- 测试 Agent 是否可能跳过审批。
- 测试工具失败、空检索和恶意文档等情况。
- 增加费用、耗时、工具调用和错误监控。
- 固定工作流版本，使历史任务可以复现。

## 八、建议的最小可用版本

第一版只需要实现一个完整闭环：

```text
用户提出项目需求
→ Agent 读取工作目录
→ 强制检索知识库中的项目规范
→ 输出实施计划
→ 用户批准
→ Agent 生成文件 diff
→ 用户批准
→ 后端应用 diff
→ 运行测试
→ 返回修改结果和知识来源
```

这个闭环比一开始堆叠多 Agent、长期记忆和复杂自主规划更容易验证，也更有实际价值。

## 九、下一项建议实施任务

结合当前代码，建议下一项开发任务为：

> 实现工作流状态表、修改提案、diff 展示和人工确认，再接入知识库。

原因是知识库接入后，可以直接成为工作流中的强制步骤，而不是一个可能被模型忽略的可选工具。

建议按以下顺序动手：

1. 检查当前 `app/agent.py` 的工具调用循环。
2. 将 `write_file` 拆成 `propose_file_change` 和 `apply_file_change`。
3. 为修改提案增加数据库表和 API。
4. 在前端展示 diff，并提供批准与拒绝按钮。
5. 批准后应用修改并记录事件。
6. 完成上述闭环后实现 `KnowledgeService`。

