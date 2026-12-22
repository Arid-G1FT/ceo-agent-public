"""Contract-only test doubles, never registered as production model providers."""
from packages.contracts.v2 import MessageInput, RouteProposal


class MockKernel:
    def __init__(self):
        self.calls = []
        self.project_count = 0

    def call(self, action: str, payload: dict, command_id: str) -> dict:
        self.calls.append({"action": action, "payload": payload, "command_id": command_id})
        if action == "project":
            self.project_count += 1
            return {"project_id": f"mock-project-{self.project_count}", "status": "DRAFT"}
        if action == "snapshot":
            return {"projects": [], "decisions": [], "routines": [], "artifacts": [],
                    "reports": [], "attempts": []}
        return {"status": "RECORDED", "action": action}


class MockCoordinator:
    def __init__(self, kernel):
        self.kernel = kernel

    def dispatch(self, message: MessageInput, proposal: RouteProposal):
        message = MessageInput.model_validate(message)
        proposal = RouteProposal.model_validate(proposal)
        if proposal.route in ("project", "schedule", "tool_call", "decision"):
            return self.kernel.call(proposal.route, proposal.payload, message.dedupe_key)
        return {"route": proposal.route, "project_created": False}
