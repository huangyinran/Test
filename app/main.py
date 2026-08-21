import json
import os
import hashlib
from queue import Queue
from threading import Thread
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.agent import ProjectAgent
from app.db import Database
from app.knowledge import LocalKnowledgeService
from app.schemas import ChangeProposal, Conversation, ConversationCreate, ConversationDetail, ConversationUpdate, KnowledgeDocument, KnowledgeDocumentWrite, KnowledgeImportResult, Message, MessageCreate, ProposalDecision, RuntimeInfo
from app.workflow import WorkflowDefinition

load_dotenv()

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db.initialize()
    app.state.db.recover_interrupted_workflows(now())
    yield

app = FastAPI(title="Project Workspace Agent", version="0.7.5", lifespan=lifespan)
app.state.db = Database(os.getenv("DATABASE_PATH", "data/agent.db"))
app.state.agent = ProjectAgent()
app.state.knowledge = LocalKnowledgeService()
app.state.workflow = WorkflowDefinition(Path(__file__).parent.parent / "workflows" / "controlled_project_change.json")
app.mount("/static", StaticFiles(directory="web"), name="static")

def get_db(request: Request) -> Database: return request.app.state.db
def now() -> str: return datetime.now(UTC).isoformat()

def completion_report(requirement: str, proposals: list[dict], agent_summary: str | None = None) -> str:
    approved = [item for item in proposals if item["status"] == "approved"]
    rejected = [item for item in proposals if item["status"] == "rejected"]
    lines = ["任务完成报告", "", "完成了什么要求", requirement.strip()]
    if agent_summary:
        lines.extend(["", "怎么解决的", agent_summary.strip()])
    elif approved:
        lines.extend(["", "怎么解决的", *[f"- 已批准并写入 `{item['path']}`：{item['reason']}" for item in approved]])
    else:
        lines.extend(["", "怎么解决的", "- 本次没有写入文件；已完成检查或用户拒绝了待审批变更。"])
    if rejected:
        lines.extend([*[f"- 已按用户决定拒绝 `{item['path']}`，文件未写入。" for item in rejected]])
    lines.extend(["", "现在如何进行操作", "- 刷新或重新进入当前任务即可查看最终状态、消息和执行历史。", "- 如有已批准变更，请按项目原有启动与验证说明运行；未确认命令时先查看项目 README 或相关说明。"])
    return "\n".join(lines)

def workflow_requirement(db: Database, run: dict) -> str:
    try:
        message_id = json.loads(run["input_json"]).get("message_id")
        message = db.get_message(message_id) if message_id else None
        return message["content"] if message else "完成当前项目任务"
    except (TypeError, ValueError, json.JSONDecodeError):
        return "完成当前项目任务"

@app.get("/", include_in_schema=False)
def frontend() -> FileResponse: return FileResponse("web/index.html")

@app.get("/health")
def health() -> dict[str, str]: return {"status": "ok"}

@app.get("/runtime", response_model=RuntimeInfo)
def runtime() -> RuntimeInfo:
    raw = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    parts = urlsplit(raw)
    safe_url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    model = os.getenv("OPENAI_MODEL", "gpt-5.6-terra")
    builtin_models = ["gpt-5.6", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"]
    configured = os.getenv("AVAILABLE_MODELS", "gpt-5.5")
    models = list(dict.fromkeys([*builtin_models, *(item.strip() for item in configured.split(",") if item.strip())]))
    if model not in models:
        models.insert(0, model)
    balance = None
    balance_status = "未配置余额查询接口"
    balance_url = os.getenv("BALANCE_API_URL")
    if balance_url:
        try:
            req = UrlRequest(balance_url, headers={"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY', '')}"})
            with urlopen(req, timeout=5) as response:
                data = json.load(response)
            balance = data
            for key in os.getenv("BALANCE_JSON_FIELD", "balance").split("."):
                balance = balance[key]
            balance_status = "ok"
        except Exception:
            balance_status = "余额接口查询失败"
    return RuntimeInfo(base_url=safe_url, default_workspace=str(Path.cwd()), model=model, models=models, reasoning_efforts=["low","medium","high"], balance=balance, balance_status=balance_status)

@app.get("/conversations", response_model=list[Conversation])
def list_conversations(db: Database = Depends(get_db)): return db.list_conversations()


@app.get("/dashboard")
def dashboard(request: Request, db: Database = Depends(get_db)):
    data = db.dashboard_stats(); steps = list(request.app.state.workflow.steps)
    for run in data["recent_workflows"]:
        try: run["progress"] = round((steps.index(run["current_step"]) + 1) / len(steps) * 100)
        except ValueError: run["progress"] = 0
        if run["status"] == "completed": run["progress"] = 100
    return data

@app.post("/conversations", response_model=Conversation, status_code=201)
def create_conversation(payload: ConversationCreate, db: Database = Depends(get_db)):
    workspace = str(Path(payload.workspace_path).expanduser().resolve())
    if not Path(workspace).is_dir(): raise HTTPException(400, "工作目录不存在或不是文件夹")
    stamp = now()
    record = {"id":str(uuid4()),"title":payload.title,"workspace_path":workspace,"model":payload.model or os.getenv("OPENAI_MODEL","gpt-5.6-terra"),"reasoning_effort":payload.reasoning_effort,"created_at":stamp,"updated_at":stamp}
    db.create_conversation(record)
    return record

@app.get("/conversations/{conversation_id}", response_model=ConversationDetail)
def get_conversation(conversation_id: str, db: Database = Depends(get_db)):
    record = db.get_conversation(conversation_id)
    if not record: raise HTTPException(404, "对话不存在")
    return {**record,"messages":db.get_messages(conversation_id),"proposals":db.list_proposals(conversation_id),"workflow_runs":db.list_workflow_runs(conversation_id)}


@app.get("/conversations/{conversation_id}/workflows")
def list_workflows(conversation_id: str, db: Database = Depends(get_db)):
    if not db.get_conversation(conversation_id): raise HTTPException(404, "对话不存在")
    return db.list_workflow_runs(conversation_id)


@app.get("/workflows/{run_id}/events")
def list_workflow_events(run_id: str, db: Database = Depends(get_db)):
    return db.list_workflow_events(run_id)


@app.post("/workflows/{run_id}/cancel")
def cancel_workflow(run_id: str, db: Database = Depends(get_db)):
    run = db.get_workflow_run(run_id)
    if not run: raise HTTPException(404, "工作流不存在")
    if run["status"] in {"completed","failed","cancelled"}: raise HTTPException(409, "工作流已经结束")
    stamp = now(); db.update_workflow_run(run_id,run["current_step"],"cancelled",stamp)
    db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":run["current_step"],"event_type":"cancelled","input_json":"{}","output_json":"{}","created_at":stamp})
    return db.get_workflow_run(run_id)

@app.patch("/conversations/{conversation_id}", response_model=Conversation)
def update_conversation(conversation_id: str, payload: ConversationUpdate, db: Database = Depends(get_db)):
    changes = payload.model_dump(exclude_none=True); changes["updated_at"] = now()
    if not db.update_conversation(conversation_id, changes): raise HTTPException(404, "对话不存在")
    return db.get_conversation(conversation_id)


@app.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, db: Database = Depends(get_db)):
    if db.has_active_workflow(conversation_id): raise HTTPException(409, "请先完成、拒绝或取消该会话中的活动任务")
    if not db.delete_conversation(conversation_id): raise HTTPException(404, "对话不存在")
    return Response(status_code=204)

@app.post("/conversations/{conversation_id}/messages", response_model=Message, status_code=201)
def send_message(conversation_id: str, payload: MessageCreate, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    if db.has_active_workflow(conversation_id): raise HTTPException(409, "当前会话已有进行中或待审批任务，请等待完成、处理审批或取消后再发送")
    user = {"id":str(uuid4()),"conversation_id":conversation_id,"role":"user","content":payload.content,"created_at":now()}
    db.add_message(user)
    workflow = request.app.state.workflow
    initial = workflow.start()
    run_id = str(uuid4()); stamp = now()
    db.create_workflow_run({"id":run_id,"conversation_id":conversation_id,"workflow_id":workflow.id,"workflow_version":workflow.version,"current_step":initial.step,"status":initial.status,"input_json":json.dumps({"message_id":user["id"]}, ensure_ascii=False),"state_json":"{}","created_at":stamp,"updated_at":stamp})
    db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":initial.step,"event_type":"started","input_json":json.dumps({"content":payload.content},ensure_ascii=False),"output_json":"{}","created_at":stamp})
    proposal_ids: list[str] = []

    def create_proposal(path: str, reason: str, content: str, diff: str, base_hash: str | None) -> str:
        proposal_id = str(uuid4()); created_at = now()
        db.create_proposal({"id":proposal_id,"conversation_id":conversation_id,"workflow_run_id":run_id,"path":path,"reason":reason,"content":content,"diff":diff,"base_hash":base_hash,"status":"pending","created_at":created_at,"decided_at":None})
        db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":"propose_changes","event_type":"proposal_created","input_json":"{}","output_json":json.dumps({"proposal_id":proposal_id,"path":path},ensure_ascii=False),"created_at":created_at})
        proposal_ids.append(proposal_id)
        return proposal_id
    try:
        allowed_tools = set(workflow.steps["inspect_and_plan"]["allowed_tools"])
        try:
            content = request.app.state.agent.reply(conversation["workspace_path"], conversation["model"], conversation["reasoning_effort"], db.get_messages(conversation_id), create_proposal, allowed_tools)
        except Exception:
            if proposal_ids: raise
            retry_at = now()
            db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":"agent_call","event_type":"workflow_retry","input_json":"{}","output_json":json.dumps({"attempt":2,"max_attempts":2}),"created_at":retry_at})
            content = request.app.state.agent.reply(conversation["workspace_path"], conversation["model"], conversation["reasoning_effort"], db.get_messages(conversation_id), create_proposal, allowed_tools)
    except Exception as exc:
        db.update_workflow_run(run_id, "agent_call", "failed", now())
        raise HTTPException(502, f"Agent 调用失败：{exc}") from exc
    next_state = workflow.after_agent(len(proposal_ids))
    db.update_workflow_run(run_id, next_state.step, next_state.status, now())
    db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":next_state.step,"event_type":next_state.status,"input_json":"{}","output_json":json.dumps({"proposal_ids":proposal_ids}),"created_at":now()})
    final_content = content if proposal_ids else completion_report(payload.content, [], content)
    assistant = {"id":str(uuid4()),"conversation_id":conversation_id,"role":"assistant","content":final_content,"created_at":now()}
    db.add_message(assistant)
    return assistant


@app.post("/conversations/{conversation_id}/messages/stream")
def stream_message(conversation_id: str, payload: MessageCreate, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    if db.has_active_workflow(conversation_id): raise HTTPException(409, "当前会话已有进行中或待审批任务，请等待完成、处理审批或取消后再发送")
    workflow = request.app.state.workflow
    user = {"id":str(uuid4()),"conversation_id":conversation_id,"role":"user","content":payload.content,"created_at":now()}
    db.add_message(user)
    initial = workflow.start(); run_id = str(uuid4()); stamp = now()
    db.create_workflow_run({"id":run_id,"conversation_id":conversation_id,"workflow_id":workflow.id,"workflow_version":workflow.version,"current_step":initial.step,"status":initial.status,"input_json":json.dumps({"message_id":user["id"]}),"state_json":"{}","created_at":stamp,"updated_at":stamp})
    db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":initial.step,"event_type":"started","input_json":json.dumps({"content":payload.content},ensure_ascii=False),"output_json":"{}","created_at":stamp})
    events: Queue[dict] = Queue(); proposal_ids: list[str] = []
    def emit(event: dict) -> None: events.put(event)
    def agent_event(event: dict) -> None:
        run = db.get_workflow_run(run_id)
        if run and run["status"] == "cancelled": raise RuntimeError("工作流已取消")
        event_type = event.get("type", "agent_event")
        step = "retrieve_knowledge" if event_type == "knowledge_retrieved" else "inspect_and_plan"
        db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":step,"event_type":event_type,"input_json":json.dumps(event.get("arguments",{}),ensure_ascii=False),"output_json":json.dumps({key:value for key,value in event.items() if key not in {"type","arguments"}},ensure_ascii=False),"created_at":now()})
        emit(event)
    def create_proposal(path: str, reason: str, content: str, diff: str, base_hash: str | None) -> str:
        proposal_id = str(uuid4()); created_at = now()
        db.create_proposal({"id":proposal_id,"conversation_id":conversation_id,"workflow_run_id":run_id,"path":path,"reason":reason,"content":content,"diff":diff,"base_hash":base_hash,"status":"pending","created_at":created_at,"decided_at":None})
        db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":"propose_changes","event_type":"proposal_created","input_json":"{}","output_json":json.dumps({"proposal_id":proposal_id,"path":path},ensure_ascii=False),"created_at":created_at})
        proposal_ids.append(proposal_id); emit({"type":"proposal_created","proposal_id":proposal_id,"path":path})
        return proposal_id
    def worker() -> None:
        emit({"type":"workflow_started","run_id":run_id,"step":initial.step})
        try:
            allowed = set(workflow.steps["inspect_and_plan"]["allowed_tools"])
            try:
                content = request.app.state.agent.reply(conversation["workspace_path"],conversation["model"],conversation["reasoning_effort"],db.get_messages(conversation_id),create_proposal,allowed,agent_event)
            except Exception as first_exc:
                if proposal_ids: raise
                retry_at = now()
                db.add_workflow_event({"id":str(uuid4()),"run_id":run_id,"step_id":"agent_call","event_type":"workflow_retry","input_json":"{}","output_json":json.dumps({"attempt":2,"max_attempts":2,"error":str(first_exc)[:500]},ensure_ascii=False),"created_at":retry_at})
                emit({"type":"workflow_retry","attempt":2,"max_attempts":2,"error":str(first_exc)[:500]})
                content = request.app.state.agent.reply(conversation["workspace_path"],conversation["model"],conversation["reasoning_effort"],db.get_messages(conversation_id),create_proposal,allowed,agent_event)
            if db.get_workflow_run(run_id)["status"] == "cancelled":
                emit({"type":"cancelled"}); return
            state = workflow.after_agent(len(proposal_ids)); finished_at = now()
            db.update_workflow_run(run_id,state.step,state.status,finished_at)
            final_content = content if proposal_ids else completion_report(payload.content, [], content)
            assistant = {"id":str(uuid4()),"conversation_id":conversation_id,"role":"assistant","content":final_content,"created_at":finished_at}
            db.add_message(assistant); emit({"type":"completed","message":assistant,"workflow":{"step":state.step,"status":state.status}})
        except Exception as exc:
            if db.get_workflow_run(run_id)["status"] == "cancelled": emit({"type":"cancelled"})
            else: db.update_workflow_run(run_id,"agent_call","failed",now()); emit({"type":"failed","error":str(exc)})
        finally: emit({"type":"end"})
    Thread(target=worker, daemon=True).start()
    def generate():
        while True:
            event = events.get(); yield json.dumps(event, ensure_ascii=False) + "\n"
            if event["type"] == "end": break
    return StreamingResponse(generate(), media_type="application/x-ndjson")


@app.get("/conversations/{conversation_id}/proposals", response_model=list[ChangeProposal])
def list_proposals(conversation_id: str, db: Database = Depends(get_db)):
    if not db.get_conversation(conversation_id): raise HTTPException(404, "对话不存在")
    return db.list_proposals(conversation_id)


@app.post("/proposals/{proposal_id}/decision", response_model=ChangeProposal)
def decide_proposal(proposal_id: str, payload: ProposalDecision, request: Request, db: Database = Depends(get_db)):
    proposal = db.get_proposal(proposal_id)
    if not proposal: raise HTTPException(404, "修改提案不存在")
    if proposal["status"] != "pending": raise HTTPException(409, "该提案已经处理")
    decision_time = now()
    if payload.decision == "reject":
        db.decide_proposal(proposal_id, "rejected", decision_time)
    else:
        conversation = db.get_conversation(proposal["conversation_id"])
        if not conversation: raise HTTPException(404, "对话不存在")
        root = Path(conversation["workspace_path"]).resolve()
        target = (root / proposal["path"]).resolve()
        if target != root and root not in target.parents: raise HTTPException(400, "提案路径超出工作目录")
        current = target.read_text(encoding="utf-8") if target.exists() else None
        current_hash = hashlib.sha256(current.encode("utf-8")).hexdigest() if current is not None else None
        if current_hash != proposal["base_hash"]:
            db.decide_proposal(proposal_id, "stale", decision_time)
            db.update_workflow_run(proposal["workflow_run_id"], "approve_changes", "failed", decision_time)
            raise HTTPException(409, "文件在提案创建后已发生变化，请重新生成提案")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(proposal["content"], encoding="utf-8")
        except OSError as exc:
            db.decide_proposal(proposal_id, "failed", decision_time)
            db.update_workflow_run(proposal["workflow_run_id"], "apply_changes", "failed", decision_time)
            raise HTTPException(500, f"应用修改失败：{exc}") from exc
        db.decide_proposal(proposal_id, "approved", decision_time)
    has_pending = any(item["status"] == "pending" for item in db.list_proposals(proposal["conversation_id"]) if item["workflow_run_id"] == proposal["workflow_run_id"])
    next_state = request.app.state.workflow.after_decision(has_pending)
    db.update_workflow_run(proposal["workflow_run_id"], next_state.step, next_state.status, decision_time)
    db.add_workflow_event({"id":str(uuid4()),"run_id":proposal["workflow_run_id"],"step_id":"approve_changes","event_type":payload.decision,"input_json":json.dumps({"proposal_id":proposal_id}),"output_json":"{}","created_at":decision_time})
    if next_state.status == "completed":
        run = db.get_workflow_run(proposal["workflow_run_id"])
        run_proposals = [item for item in db.list_proposals(proposal["conversation_id"]) if item["workflow_run_id"] == proposal["workflow_run_id"]]
        report = completion_report(workflow_requirement(db, run), run_proposals)
        db.add_message({"id":str(uuid4()),"conversation_id":proposal["conversation_id"],"role":"assistant","content":report,"created_at":decision_time})
        db.add_workflow_event({"id":str(uuid4()),"run_id":proposal["workflow_run_id"],"step_id":"report","event_type":"report_created","input_json":"{}","output_json":json.dumps({"approved":sum(item["status"] == "approved" for item in run_proposals),"rejected":sum(item["status"] == "rejected" for item in run_proposals)}),"created_at":decision_time})
    return db.get_proposal(proposal_id)


@app.get("/conversations/{conversation_id}/knowledge", response_model=list[KnowledgeDocument])
def list_knowledge_documents(conversation_id: str, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    return request.app.state.knowledge.list_documents(Path(conversation["workspace_path"]))


@app.get("/conversations/{conversation_id}/knowledge-document/{document_path:path}")
def read_knowledge_document(conversation_id: str, document_path: str, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    try:
        content = request.app.state.knowledge.read_document(Path(conversation["workspace_path"]), document_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "知识库文档不存在") from exc
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "知识库文档不是有效的 UTF-8 文本") from exc
    return {"path": document_path, "content": content}


@app.get("/conversations/{conversation_id}/knowledge-index")
def knowledge_index_status(conversation_id: str, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    return request.app.state.knowledge.index_status(Path(conversation["workspace_path"]))


@app.post("/conversations/{conversation_id}/knowledge-index/rebuild")
def rebuild_knowledge_index(conversation_id: str, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    data = request.app.state.knowledge.rebuild_index(Path(conversation["workspace_path"]))
    return {"model": data.get("model"), "vector_status": data.get("vector_status"), "chunks": len(data.get("chunks", []))}


@app.put("/conversations/{conversation_id}/knowledge", response_model=list[KnowledgeDocument])
def write_knowledge_document(conversation_id: str, payload: KnowledgeDocumentWrite, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    try:
        request.app.state.knowledge.write_document(Path(conversation["workspace_path"]), payload.path, payload.content)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return request.app.state.knowledge.list_documents(Path(conversation["workspace_path"]))


@app.post("/conversations/{conversation_id}/knowledge/import", response_model=list[KnowledgeImportResult])
async def import_knowledge_documents(conversation_id: str, request: Request, files: list[UploadFile] = File(...), db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    if len(files) > 20: raise HTTPException(400, "每次最多上传 20 个文件")
    workspace = Path(conversation["workspace_path"])
    results = []
    for upload in files:
        filename = Path(upload.filename or "document").name
        raw = await upload.read(10_000_001)
        if len(raw) > 10_000_000:
            results.append({"filename":filename,"status":"failed","error":"文件超过 10MB"})
            continue
        try:
            results.append(request.app.state.knowledge.import_document(workspace, filename, raw))
        except Exception as exc:
            results.append({"filename":filename,"status":"failed","error":str(exc)})
    if any(result["status"] == "imported" for result in results):
        request.app.state.knowledge.rebuild_index(workspace)
    return results


@app.delete("/conversations/{conversation_id}/knowledge/{document_path:path}", status_code=204)
def delete_knowledge_document(conversation_id: str, document_path: str, request: Request, db: Database = Depends(get_db)):
    conversation = db.get_conversation(conversation_id)
    if not conversation: raise HTTPException(404, "对话不存在")
    try:
        request.app.state.knowledge.delete_document(Path(conversation["workspace_path"]), document_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "知识库文档不存在") from exc
    return Response(status_code=204)
