from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


Role = Literal["user", "assistant", "tool"]
ProposalStatus = Literal["pending", "approved", "rejected", "stale", "failed"]


class ConversationCreate(BaseModel):
    title: str = Field(default="新对话", min_length=1, max_length=120)
    workspace_path: str = Field(min_length=1)
    model: str | None = None
    reasoning_effort: Literal["low", "medium", "high"] = "medium"


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    model: str | None = None
    reasoning_effort: Literal["low", "medium", "high"] | None = None


class Conversation(BaseModel):
    id: str
    title: str
    workspace_path: str
    model: str
    reasoning_effort: str
    created_at: datetime
    updated_at: datetime


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=100_000)


class Message(BaseModel):
    id: str
    conversation_id: str
    role: Role
    content: str
    created_at: datetime


class ConversationDetail(Conversation):
    messages: list[Message]
    proposals: list["ChangeProposal"] = []
    workflow_runs: list["WorkflowRun"] = []


class ChangeProposal(BaseModel):
    id: str
    conversation_id: str
    workflow_run_id: str
    path: str
    reason: str
    diff: str
    status: ProposalStatus
    created_at: datetime
    decided_at: datetime | None = None


class ProposalDecision(BaseModel):
    decision: Literal["approve", "reject"]


class WorkflowRun(BaseModel):
    id: str
    conversation_id: str
    workflow_id: str
    workflow_version: int
    current_step: str
    status: Literal["pending", "running", "waiting_for_approval", "completed", "failed", "cancelled"]
    created_at: datetime
    updated_at: datetime


class KnowledgeDocument(BaseModel):
    path: str
    size: int
    updated_at: datetime


class KnowledgeDocumentWrite(BaseModel):
    path: str = Field(min_length=1, max_length=240)
    content: str = Field(max_length=2_000_000)


class KnowledgeImportResult(BaseModel):
    filename: str
    path: str | None = None
    characters: int = 0
    status: Literal["imported", "failed"]
    error: str | None = None


class RuntimeInfo(BaseModel):
    base_url: str
    default_workspace: str
    model: str
    models: list[str]
    reasoning_efforts: list[str]
    balance: str | float | None
    balance_status: str
