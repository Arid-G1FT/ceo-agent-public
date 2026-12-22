import importlib.util
import subprocess
import sys

import pytest


@pytest.mark.parametrize("action", ["peers", "inbox", "send", "ack", "resolve", "consume", "workspace"])
def test_scoped_helper_routes(monkeypatch, action):
    spec = importlib.util.spec_from_file_location("helper", "dsh-plugin/ceo-agent/scripts/ceo_agent.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.setattr(helper, "request", lambda *args: args)
    assert helper.v2_request("host", action, {"attempt_id": "aa", "lease_id": "bb"}) == (
        "POST", "/api/v2/host/attempts/aa/" + action, {"lease_id": "bb"})


def test_governance_can_be_imported_by_owner_commands():
    subprocess.run([sys.executable, "-B", "-c", "import services.control_plane.governance"], check=True)


@pytest.mark.parametrize("action", ["route-reserve", "route-settle"])
def test_model_helper_cannot_write_runtime_receipts(action):
    spec = importlib.util.spec_from_file_location("helper", "dsh-plugin/ceo-agent/scripts/ceo_agent.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    with pytest.raises(ValueError, match="unknown"):
        helper.v2_request("host", action, {"attempt_id": "aa"})
