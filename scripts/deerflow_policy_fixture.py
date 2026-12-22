"""Record the official policy decisions and tool names a fixture model actually receives."""
import json
import os
from pathlib import Path

from deerflow.authz.provider import AuthzRequest, Principal
from deerflow.authz.runtime import resolve_authorization_provider
from deerflow.config import get_app_config

from scripts.deerflow_business_fixture import WeeklySalesModel


APPROVED = ["present_files", "write_weekly_sales_fixture"]
QUERIES = {
    "tool": ["bash", "read_file", "write_file", "browser_navigate", "send_email", "undeclared_fixture", *APPROVED],
    "sandbox": ["local"], "plugin_action": ["send_message"], "mcp_server": ["external"],
}


class PolicyObservingSalesModel(WeeklySalesModel):
    def bind_tools(self, tools, **kwargs):
        names = sorted(t.get("function", t)["name"] if isinstance(t, dict) else t.name for t in tools)
        config = get_app_config()
        provider = resolve_authorization_provider(config.authorization)
        if provider is None or not config.authorization.fail_closed or config.sandbox.allow_host_bash:
            raise ValueError("Expected the restricted local gateway profile")
        roles = {}
        for role in ("user", "admin"):
            principal = Principal(role=role, user_id="offline-fixture")
            visible = sorted(provider.filter_resources(principal, "tool", QUERIES["tool"]))
            decisions = {}
            for resource, targets in QUERIES.items():
                for target in targets:
                    decision = provider.authorize(AuthzRequest(principal=principal, resource=resource,
                                                               target=target, action="call" if resource == "tool" else "use"))
                    allowed = resource == "tool" and target in APPROVED
                    if decision.allow != allowed or decision.policy_id != ("rbac:allow" if allowed else "rbac:deny"):
                        raise ValueError(f"Unexpected official RBAC decision for {role}/{resource}/{target}")
                    decisions[resource + ":" + target] = decision.policy_id
            roles[role] = {"enumerated": visible, "decisions": decisions}
        if names != APPROVED or any(item["enumerated"] != names for item in roles.values()):
            raise ValueError("Final model bindings differ from the authorized business tools")
        home = Path(os.environ["DEER_FLOW_HOME"]).resolve(strict=True)
        if not home.parent.name.startswith("deerflow-files-policy-"):
            raise ValueError("Expected a fresh policy fixture directory")
        path = home / "model-bindings.json"
        text = json.dumps({"model_bound": names, "roles": roles, "provider": provider.name}, sort_keys=True)
        if path.exists():
            if path.read_text("utf8") != text:
                raise ValueError("Model bindings changed within the Run")
        else:
            with path.open("x", encoding="utf8") as handle:
                handle.write(text)
        return super().bind_tools(tools, **kwargs)
