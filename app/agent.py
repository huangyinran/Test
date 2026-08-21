import json
import difflib
import hashlib
import os
import random
import time
from pathlib import Path
from typing import Callable

from openai import OpenAI

from app.knowledge import LocalKnowledgeService


class ProjectAgent:
    def __init__(self) -> None:
        self.client = OpenAI(max_retries=0)
        self.knowledge = LocalKnowledgeService()
        self.max_api_attempts = max(1, int(os.getenv("AGENT_API_MAX_ATTEMPTS", "5")))
        self.retry_base_seconds = max(0.1, float(os.getenv("AGENT_RETRY_BASE_SECONDS", "1")))
        self.retry_max_seconds = max(self.retry_base_seconds, float(os.getenv("AGENT_RETRY_MAX_SECONDS", "12")))

    @staticmethod
    def _retryable_error(exc: Exception) -> bool:
        status = getattr(exc, "status_code", None)
        if status in {408, 409, 429} or isinstance(status, int) and status >= 500:
            return True
        name = type(exc).__name__.lower()
        if any(token in name for token in ("connection", "timeout", "ratelimit")):
            return True
        message = str(exc).lower()
        return any(token in message for token in ("upstream error", "status_code=500", "do request failed", "connection reset", "timed out", "timeout"))

    @staticmethod
    def _ensure_usage_guidance(text: str) -> str:
        if "如何使用" in text:
            return text
        return text + "\n\n### 如何使用\n\n- 如果本次产生了修改提案，请先在页面检查 Diff 并批准写入。\n- 按上文已经确认的启动或验证命令操作；如果上文没有给出具体命令，说明尚未从项目文件确认可靠用法，请让我继续读取 README 或启动配置后补充。"

    def _create_response(self, on_event: Callable[[dict], None] | None, **kwargs):
        for attempt in range(1, self.max_api_attempts + 1):
            try:
                return self.client.responses.create(**kwargs)
            except Exception as exc:
                retryable = self._retryable_error(exc)
                if not retryable or attempt >= self.max_api_attempts:
                    if on_event:
                        on_event({"type":"api_failed","attempt":attempt,"retryable":retryable,"error":str(exc)[:500]})
                    raise
                delay = min(self.retry_max_seconds, self.retry_base_seconds * (2 ** (attempt - 1)))
                delay *= random.uniform(0.8, 1.2)
                if on_event:
                    on_event({"type":"api_retry","attempt":attempt,"next_attempt":attempt + 1,"max_attempts":self.max_api_attempts,"delay_seconds":round(delay, 1),"error":str(exc)[:500]})
                time.sleep(delay)

    @staticmethod
    def _root(path: str) -> Path:
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("工作目录不存在或不是文件夹")
        return root

    @staticmethod
    def _resolve(root: Path, relative: str) -> Path:
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            raise ValueError("不允许访问工作目录之外的文件")
        return target

    @staticmethod
    def tool_definitions() -> list[dict]:
        return [
            {"type":"function","name":"list_files","description":"列出工作目录中的文件。列出根目录时 path 必须传入点号 .","parameters":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"],"additionalProperties":False},"strict":True},
            {"type":"function","name":"read_file","description":"读取工作目录内的 UTF-8 文本文件","parameters":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"],"additionalProperties":False},"strict":True},
            {"type":"function","name":"search_knowledge","description":"搜索工作目录 knowledge 文件夹内的知识资料，并返回带来源的相关内容。top_k 必须传入 1 到 10 的整数","parameters":{"type":"object","properties":{"query":{"type":"string"},"top_k":{"type":"integer","minimum":1,"maximum":10}},"required":["query","top_k"],"additionalProperties":False},"strict":True},
            {"type":"function","name":"propose_file_change","description":"提出创建或修改文本文件的完整内容。此工具只生成 diff 提案，不会写入文件；用户批准后由后端应用","parameters":{"type":"object","properties":{"path":{"type":"string"},"content":{"type":"string"},"reason":{"type":"string"}},"required":["path","content","reason"],"additionalProperties":False},"strict":True},
        ]

    @staticmethod
    def file_hash(content: str | None) -> str | None:
        return hashlib.sha256(content.encode("utf-8")).hexdigest() if content is not None else None

    @staticmethod
    def make_diff(path: str, old: str, new: str) -> str:
        return "".join(difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=f"a/{path}", tofile=f"b/{path}",
        )) or "（内容没有变化）"

    def _run_tool(
        self,
        root: Path,
        name: str,
        arguments: str,
        create_proposal: Callable[[str, str, str, str, str | None], str],
    ) -> str:
        args = json.loads(arguments or "{}")
        target = self._resolve(root, args.get("path", "."))
        if name == "list_files":
            if not target.is_dir():
                return "目录不存在"
            return "\n".join(str(p.relative_to(root)) for p in list(target.iterdir())[:200]) or "目录为空"
        if name == "read_file":
            if not target.is_file():
                return "文件不存在"
            return target.read_text(encoding="utf-8")[:100_000]
        if name == "search_knowledge":
            results = self.knowledge.search(root, args["query"], args.get("top_k", 5))
            return self.knowledge.format_results(results)
        if name == "propose_file_change":
            if target.exists() and not target.is_file():
                return "目标路径不是文本文件"
            old = target.read_text(encoding="utf-8") if target.exists() else ""
            relative = str(target.relative_to(root))
            new = args["content"]
            if old == new:
                return f"{relative} 无需修改，内容完全相同"
            proposal_id = create_proposal(
                relative, args.get("reason", "Agent 建议修改"), new,
                self.make_diff(relative, old, new),
                self.file_hash(old) if target.exists() else None,
            )
            return f"已创建修改提案 {proposal_id}（{relative}），等待用户批准；文件尚未写入"
        return "未知工具"

    def reply(
        self,
        workspace: str,
        model: str,
        effort: str,
        messages: list[dict[str, str]],
        create_proposal: Callable[[str, str, str, str, str | None], str],
        allowed_tools: set[str] | None = None,
        on_event: Callable[[dict], None] | None = None,
    ) -> str:
        root = self._root(workspace)
        tools = self.tool_definitions()
        if allowed_tools is not None:
            tools = [tool for tool in tools if tool["name"] in allowed_tools]
        instructions = f"""你是项目制作 Agent。当前固定工作目录是 {root}。
通过对话帮助用户制作这个目录中的项目。必须先检查相关文件，再提出修改。
你不能直接写文件。所有文件变更必须调用 propose_file_change 创建提案，等待用户在界面批准。
不要把“已创建提案”描述成“已经修改完成”。不要访问目录外。
涉及删除文件、运行命令或外部系统操作时，只能说明需要用户确认；当前没有这些工具。
如果依据不足，明确说明，不得编造。说明已检查的内容、提出的变更和仍待批准的事项。
任务完成时必须增加“如何使用”部分：根据实际项目说明启动命令、访问入口、验证方法或用户下一步操作。若修改仍待审批，要明确说明先批准 Diff，再执行这些使用步骤。不要编造不存在的命令。
保持上下文连续，使用用户的语言回答。"""
        input_items: list[dict] = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] in {"user", "assistant"}]
        latest_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        retrieved = self.knowledge.search(root, latest_user)
        if on_event:
            on_event({"type":"knowledge_retrieved","sources":[item.path for item in retrieved],"count":len(retrieved)})
        input_items.append({"role":"developer","content":"本次请求已由工作流强制执行知识库检索。以下是检索结果；若为空，请明确说明没有知识库依据。回答引用知识时标明来源。\n\n" + self.knowledge.format_results(retrieved)})
        for iteration in range(8):
            if on_event:
                on_event({"type":"model_started","iteration":iteration + 1})
            response = self._create_response(on_event, model=model, reasoning={"effort": effort}, instructions=instructions, input=input_items, tools=tools)
            calls = [item for item in response.output if item.type == "function_call"]
            if on_event:
                on_event({"type":"model_finished","iteration":iteration + 1,"tool_calls":len(calls)})
            if not calls:
                text = response.output_text or "模型没有返回文本内容。"
                return self._ensure_usage_guidance(text)
            input_items.extend(response.output)
            for call in calls:
                if on_event:
                    raw_args = json.loads(call.arguments or "{}")
                    safe_args = {key:value for key,value in raw_args.items() if key != "content"}
                    if "content" in raw_args:
                        safe_args["content_length"] = len(raw_args["content"])
                    on_event({"type":"tool_started","tool":call.name,"arguments":safe_args})
                try:
                    result = self._run_tool(root, call.name, call.arguments, create_proposal)
                except (ValueError, OSError, UnicodeError, json.JSONDecodeError, KeyError) as exc:
                    result = f"工具执行失败：{exc}"
                if on_event:
                    on_event({"type":"tool_finished","tool":call.name,"result":result[:500]})
                input_items.append({"type":"function_call_output","call_id":call.call_id,"output":result})
        return "工具调用次数达到上限，请继续发送消息完成任务。"
