import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorkflowState:
    step: str
    status: str


class WorkflowDefinition:
    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self.id = data["id"]
        self.version = int(data["version"])
        self.initial_step = data["initial_step"]
        self.steps = data["steps"]
        if self.initial_step not in self.steps:
            raise ValueError("工作流初始步骤不存在")

    def start(self) -> WorkflowState:
        return WorkflowState(self.initial_step, "running")

    def after_agent(self, proposal_count: int) -> WorkflowState:
        return WorkflowState("approve_changes", "waiting_for_approval") if proposal_count else WorkflowState("report", "completed")

    def after_decision(self, has_pending: bool) -> WorkflowState:
        return WorkflowState("approve_changes", "waiting_for_approval") if has_pending else WorkflowState("report", "completed")

    def validate_tool(self, step: str, tool_name: str) -> bool:
        return tool_name in self.steps.get(step, {}).get("allowed_tools", [])
