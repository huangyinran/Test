import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.db import Database
from app.main import app


class FakeAgent:
    def reply(self, workspace, model, effort, messages, create_proposal, allowed_tools=None):
        assert Path(workspace).is_dir()
        assert model == "test-model"
        assert effort == "high"
        return f"已收到：{messages[-1]['content']}"


class ProposalAgent:
    def reply(self, workspace, model, effort, messages, create_proposal, allowed_tools=None):
        create_proposal("result.txt", "生成测试结果", "new content\n", "--- a/result.txt\n+++ b/result.txt\n", None)
        return "已生成修改提案，等待批准。"


class EventAgent:
    def reply(self, workspace, model, effort, messages, create_proposal, allowed_tools=None, on_event=None):
        on_event({"type": "tool_started", "tool": "read_file"})
        on_event({"type": "tool_finished", "tool": "read_file", "result": "ok"})
        return "流式任务完成"


class FlakyEventAgent:
    def __init__(self): self.calls = 0
    def reply(self, workspace, model, effort, messages, create_proposal, allowed_tools=None, on_event=None):
        self.calls += 1
        if self.calls == 1: raise RuntimeError("临时执行失败")
        return "重试后完成"


def test_conversation_history_and_settings(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "test.db"))
    app.state.agent = FakeAgent()
    with TestClient(app) as client:
        created = client.post("/conversations", json={
            "title": "网站项目", "workspace_path": str(tmp_path),
            "model": "test-model", "reasoning_effort": "high",
        })
        assert created.status_code == 201
        cid = created.json()["id"]
        reply = client.post(f"/conversations/{cid}/messages", json={"content": "先检查项目"})
        assert reply.status_code == 201
        detail = client.get(f"/conversations/{cid}").json()
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
        assert detail["workspace_path"] == str(tmp_path.resolve())
        assert client.patch(f"/conversations/{cid}", json={"reasoning_effort": "low"}).status_code == 200


def test_frontend_and_runtime_are_served(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "frontend.db"))
    with TestClient(app) as client:
        assert "Agent Control Center" in client.get("/").text
        runtime = client.get("/runtime")
        assert runtime.status_code == 200
        assert "reasoning_efforts" in runtime.json()
        assert runtime.json()["models"]
        assert {"gpt-5.6", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"}.issubset(runtime.json()["models"])
        assert runtime.json()["default_workspace"]


def test_agent_cannot_escape_workspace(tmp_path: Path) -> None:
    from app.agent import ProjectAgent
    agent = ProjectAgent()
    root = agent._root(str(tmp_path))
    try:
        agent._resolve(root, "../outside.txt")
        raise AssertionError("path traversal was accepted")
    except ValueError:
        pass


def test_strict_function_schemas_require_every_property() -> None:
    from app.agent import ProjectAgent
    for tool in ProjectAgent.tool_definitions():
        schema = tool["parameters"]
        assert tool["strict"] is True
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"]), tool["name"]


def test_transient_upstream_errors_are_retried(monkeypatch) -> None:
    from types import SimpleNamespace
    from app.agent import ProjectAgent
    import app.agent as agent_module

    class FlakyResponses:
        def __init__(self): self.calls = 0
        def create(self, **kwargs):
            self.calls += 1
            if self.calls < 3: raise RuntimeError("status_code=500, upstream error: do request failed")
            return "ok"

    responses = FlakyResponses(); agent = ProjectAgent.__new__(ProjectAgent)
    agent.client = SimpleNamespace(responses=responses); agent.max_api_attempts = 5
    agent.retry_base_seconds = 0.1; agent.retry_max_seconds = 0.1
    monkeypatch.setattr(agent_module.time, "sleep", lambda _: None)
    events = []
    assert agent._create_response(events.append, model="test") == "ok"
    assert responses.calls == 3
    assert [event["type"] for event in events] == ["api_retry", "api_retry"]


def test_non_retryable_schema_error_fails_immediately(monkeypatch) -> None:
    from types import SimpleNamespace
    from app.agent import ProjectAgent

    class BadResponses:
        def __init__(self): self.calls = 0
        def create(self, **kwargs): self.calls += 1; raise RuntimeError("Invalid schema for function")

    responses = BadResponses(); agent = ProjectAgent.__new__(ProjectAgent)
    agent.client = SimpleNamespace(responses=responses); agent.max_api_attempts = 5
    agent.retry_base_seconds = 0.1; agent.retry_max_seconds = 0.1; events = []
    try: agent._create_response(events.append, model="test")
    except RuntimeError: pass
    else: raise AssertionError("schema error should fail")
    assert responses.calls == 1
    assert events[0]["type"] == "api_failed"


def test_completed_answer_always_contains_usage_guidance() -> None:
    from app.agent import ProjectAgent
    result = ProjectAgent._ensure_usage_guidance("任务已经完成。")
    assert "如何使用" in result
    assert ProjectAgent._ensure_usage_guidance(result) == result


def test_change_requires_approval_before_write(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "approval.db"))
    app.state.agent = ProposalAgent()
    with TestClient(app) as client:
        created = client.post("/conversations", json={
            "title": "审批测试", "workspace_path": str(tmp_path),
            "model": "test-model", "reasoning_effort": "medium",
        })
        cid = created.json()["id"]
        assert client.post(f"/conversations/{cid}/messages", json={"content": "创建结果"}).status_code == 201
        target = tmp_path / "result.txt"
        assert not target.exists()
        detail = client.get(f"/conversations/{cid}").json()
        proposal = detail["proposals"][0]
        assert proposal["status"] == "pending"
        blocked = client.post(f"/conversations/{cid}/messages", json={"content": "第二个任务"})
        assert blocked.status_code == 409
        assert "当前会话已有" in blocked.json()["detail"]
        assert detail["workflow_runs"][0]["status"] == "waiting_for_approval"
        events = client.get(f"/workflows/{detail['workflow_runs'][0]['id']}/events")
        assert events.status_code == 200
        assert any(event["event_type"] == "proposal_created" for event in events.json())
        approved = client.post(f"/proposals/{proposal['id']}/decision", json={"decision": "approve"})
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"
        assert target.read_text(encoding="utf-8") == "new content\n"
        completed = client.get(f"/conversations/{cid}").json()
        assert completed["workflow_runs"][0]["status"] == "completed"
        assert "任务完成报告" in completed["messages"][-1]["content"]
        assert "完成了什么要求" in completed["messages"][-1]["content"]
        assert "怎么解决的" in completed["messages"][-1]["content"]
        assert "现在如何进行操作" in completed["messages"][-1]["content"]


def test_rejected_change_is_not_written(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "reject.db"))
    app.state.agent = ProposalAgent()
    with TestClient(app) as client:
        cid = client.post("/conversations", json={
            "title": "拒绝测试", "workspace_path": str(tmp_path),
            "model": "test-model", "reasoning_effort": "medium",
        }).json()["id"]
        client.post(f"/conversations/{cid}/messages", json={"content": "创建结果"})
        proposal = client.get(f"/conversations/{cid}/proposals").json()[0]
        rejected = client.post(f"/proposals/{proposal['id']}/decision", json={"decision": "reject"})
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "rejected"
        assert not (tmp_path / "result.txt").exists()


def test_local_knowledge_search_returns_sources(tmp_path: Path) -> None:
    from app.knowledge import LocalKnowledgeService
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    (knowledge / "rules.md").write_text("发布生产环境前必须先运行自动测试。", encoding="utf-8")
    service = LocalKnowledgeService()
    results = service.search(tmp_path, "生产环境发布需要做什么？")
    assert results
    assert results[0].path == "knowledge/rules.md"
    assert "自动测试" in results[0].content


def test_knowledge_document_management_is_workspace_scoped(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "knowledge-api.db"))
    with TestClient(app) as client:
        cid = client.post("/conversations", json={
            "title": "知识库", "workspace_path": str(tmp_path),
            "model": "test-model", "reasoning_effort": "medium",
        }).json()["id"]
        saved = client.put(f"/conversations/{cid}/knowledge", json={
            "path": "rules/project.md", "content": "所有变更必须测试。",
        })
        assert saved.status_code == 200
        assert saved.json()[0]["path"] == "rules/project.md"
        assert (tmp_path / "knowledge" / "rules" / "project.md").is_file()
        loaded = client.get(f"/conversations/{cid}/knowledge-document/rules/project.md")
        assert loaded.status_code == 200
        assert loaded.json() == {"path": "rules/project.md", "content": "所有变更必须测试。"}
        escaped_read = client.get(f"/conversations/{cid}/knowledge-document/../outside.md")
        assert escaped_read.status_code in {400, 404}
        status = client.get(f"/conversations/{cid}/knowledge-index")
        assert status.status_code == 200
        assert status.json()["chunks"] == 1
        escaped = client.put(f"/conversations/{cid}/knowledge", json={
            "path": "../outside.md", "content": "bad",
        })
        assert escaped.status_code == 400
        assert not (tmp_path / "outside.md").exists()
        deleted = client.delete(f"/conversations/{cid}/knowledge/rules/project.md")
        assert deleted.status_code == 204
        assert not (tmp_path / "knowledge" / "rules" / "project.md").exists()


def test_workflow_definition_controls_tool_allowlist() -> None:
    from app.workflow import WorkflowDefinition
    workflow = WorkflowDefinition(Path("workflows/controlled_project_change.json"))
    assert workflow.version == 2
    assert workflow.validate_tool("inspect_and_plan", "propose_file_change")
    assert not workflow.validate_tool("inspect_and_plan", "write_file")


def test_hybrid_knowledge_index_can_use_embeddings(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from app.knowledge import LocalKnowledgeService

    class FakeEmbeddings:
        def create(self, model, input, encoding_format):
            values = input if isinstance(input, list) else [input]
            data = [SimpleNamespace(embedding=[1.0, 0.0] if "退款" in value else [0.0, 1.0]) for value in values]
            return SimpleNamespace(data=data)

    service = LocalKnowledgeService()
    service.embedding_model = "fake-embedding"
    service._client = SimpleNamespace(embeddings=FakeEmbeddings())
    knowledge = tmp_path / "knowledge"; knowledge.mkdir()
    (knowledge / "policy.md").write_text("退款申请需要提供订单编号。", encoding="utf-8")
    service.rebuild_index(tmp_path)
    results = service.search(tmp_path, "如何办理退款？")
    assert results and results[0].path == "knowledge/policy.md"
    assert service.index_status(tmp_path)["vector_status"] == "ready"


def test_batch_imports_text_and_docx_into_knowledge(tmp_path: Path) -> None:
    from io import BytesIO
    from docx import Document

    app.state.db = Database(str(tmp_path / "import.db"))
    with TestClient(app) as client:
        cid = client.post("/conversations", json={
            "title": "导入", "workspace_path": str(tmp_path),
            "model": "test-model", "reasoning_effort": "medium",
        }).json()["id"]
        document = Document(); document.add_paragraph("DOCX 中的审批制度")
        buffer = BytesIO(); document.save(buffer)
        response = client.post(f"/conversations/{cid}/knowledge/import", files=[
            ("files", ("rules.txt", "必须先测试".encode("utf-8"), "text/plain")),
            ("files", ("policy.docx", buffer.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
        ])
        assert response.status_code == 200
        assert [item["status"] for item in response.json()] == ["imported", "imported"]
        imported = list((tmp_path / "knowledge" / "imported").glob("*.md"))
        assert len(imported) == 2
        assert any("审批制度" in path.read_text(encoding="utf-8") for path in imported)
        assert client.get(f"/conversations/{cid}/knowledge-index").json()["chunks"] == 2


def test_import_rejects_unsupported_files(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "unsupported.db"))
    with TestClient(app) as client:
        cid = client.post("/conversations", json={
            "title": "导入", "workspace_path": str(tmp_path),
            "model": "test-model", "reasoning_effort": "medium",
        }).json()["id"]
        response = client.post(f"/conversations/{cid}/knowledge/import", files={
            "files": ("payload.exe", b"binary", "application/octet-stream"),
        })
        assert response.status_code == 200
        assert response.json()[0]["status"] == "failed"


def test_message_stream_emits_tool_events_and_persists_reply(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "stream.db")); app.state.agent = EventAgent()
    with TestClient(app) as client:
        cid = client.post("/conversations", json={"title":"流式","workspace_path":str(tmp_path),"model":"test-model","reasoning_effort":"medium"}).json()["id"]
        with client.stream("POST", f"/conversations/{cid}/messages/stream", json={"content":"检查"}) as response:
            events = [json.loads(line) for line in response.iter_lines() if line]
        assert response.status_code == 200
        assert any(event["type"] == "tool_started" for event in events)
        assert any(event["type"] == "completed" for event in events)
        detail = client.get(f"/conversations/{cid}").json()
        assert "任务完成报告" in detail["messages"][-1]["content"]
        assert "流式任务完成" in detail["messages"][-1]["content"]
        run_id = detail["workflow_runs"][0]["id"]
        stored_events = client.get(f"/workflows/{run_id}/events").json()
        assert any(event["event_type"] == "tool_started" for event in stored_events)
        assert any(event["event_type"] == "tool_finished" for event in stored_events)


def test_failed_workflow_attempt_is_automatically_retried(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "workflow-retry.db")); flaky = FlakyEventAgent(); app.state.agent = flaky
    with TestClient(app) as client:
        cid = client.post("/conversations", json={"title":"自动重试","workspace_path":str(tmp_path),"model":"test-model","reasoning_effort":"medium"}).json()["id"]
        with client.stream("POST", f"/conversations/{cid}/messages/stream", json={"content":"检查"}) as response:
            events = [json.loads(line) for line in response.iter_lines() if line]
        assert response.status_code == 200
        assert flaky.calls == 2
        assert any(event["type"] == "workflow_retry" for event in events)
        assert any(event["type"] == "completed" for event in events)
        detail = client.get(f"/conversations/{cid}").json()
        assert detail["workflow_runs"][0]["status"] == "completed"
        assert "重试后完成" in detail["messages"][-1]["content"]


def test_running_workflow_can_be_cancelled(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "cancel.db"))
    with TestClient(app) as client:
        cid = client.post("/conversations", json={"title":"取消","workspace_path":str(tmp_path),"model":"test-model","reasoning_effort":"medium"}).json()["id"]
        stamp = "2026-08-10T00:00:00+00:00"; run_id = "run-cancel-test"
        app.state.db.create_workflow_run({"id":run_id,"conversation_id":cid,"workflow_id":"controlled_project_change","workflow_version":2,"current_step":"inspect_and_plan","status":"running","input_json":"{}","state_json":"{}","created_at":stamp,"updated_at":stamp})
        cancelled = client.post(f"/workflows/{run_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert client.post(f"/workflows/{run_id}/cancel").status_code == 409


def test_old_running_workflow_does_not_lock_newer_completed_session(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "stale-lock.db")); db.initialize()
    stamp1 = "2026-08-10T00:00:00+00:00"; stamp2 = "2026-08-10T00:01:00+00:00"
    conversation = {"id":"stale-conversation","title":"stale","workspace_path":str(tmp_path),"model":"test","reasoning_effort":"medium","created_at":stamp1,"updated_at":stamp2}
    db.create_conversation(conversation)
    base = {"conversation_id":conversation["id"],"workflow_id":"controlled_project_change","workflow_version":2,"input_json":"{}","state_json":"{}"}
    db.create_workflow_run({**base,"id":"old-running","current_step":"retrieve_knowledge","status":"running","created_at":stamp1,"updated_at":stamp1})
    db.create_workflow_run({**base,"id":"new-completed","current_step":"report","status":"completed","created_at":stamp2,"updated_at":stamp2})
    assert not db.has_active_workflow(conversation["id"])
    assert db.recover_interrupted_workflows(stamp2) == 1
    assert db.get_workflow_run("old-running")["status"] == "failed"
    assert db.list_workflow_events("old-running")[0]["event_type"] == "interrupted"


def test_dashboard_summarizes_history_and_conversation_can_be_deleted(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "dashboard.db")); app.state.agent = EventAgent()
    with TestClient(app) as client:
        cid = client.post("/conversations", json={"title":"仪表盘任务","workspace_path":str(tmp_path),"model":"test-model","reasoning_effort":"medium"}).json()["id"]
        with client.stream("POST", f"/conversations/{cid}/messages/stream", json={"content":"检查"}) as response:
            list(response.iter_lines())
        dashboard = client.get("/dashboard")
        assert dashboard.status_code == 200
        data = dashboard.json()
        assert data["conversations"] == 1
        assert data["messages"] == 2
        assert data["recent_workflows"][0]["title"] == "仪表盘任务"
        assert data["recent_workflows"][0]["progress"] == 100
        assert client.delete(f"/conversations/{cid}").status_code == 204
        assert client.get(f"/conversations/{cid}").status_code == 404
        assert client.get("/dashboard").json()["conversations"] == 0


def test_proposal_event_is_recorded_once(tmp_path: Path) -> None:
    app.state.db = Database(str(tmp_path / "event-once.db")); app.state.agent = ProposalAgent()
    with TestClient(app) as client:
        cid = client.post("/conversations", json={"title":"事件","workspace_path":str(tmp_path),"model":"test-model","reasoning_effort":"medium"}).json()["id"]
        client.post(f"/conversations/{cid}/messages", json={"content":"修改"})
        run_id = client.get(f"/conversations/{cid}").json()["workflow_runs"][0]["id"]
        events = client.get(f"/workflows/{run_id}/events").json()
        assert sum(event["event_type"] == "proposal_created" for event in events) == 1
