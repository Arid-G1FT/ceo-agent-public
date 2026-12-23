"""Synthetic child processes exercise the transport, never the real DSH SDK or model."""
import asyncio
import os
from pathlib import Path
import sys

import pytest
from services.control_plane.dsh_sdk_pipe import DshUnavailable, PrivateDshPipe, SdkInstall


def run_probe(path, case="happy", version="0.0.1"):
    async def go():
        install = SdkInstall(Path(sys.executable), Path(__file__).with_name("dsh_sdk_fixture.py"), version)
        seat = await PrivateDshPipe.start(install, directory=path, env={"PATH": os.defpath})
        try:
            return await seat.probe(provider=case, model="model", reasoning_effort="max", timeout=30)
        finally:
            assert not seat.live()
            assert seat._proc.returncode is not None
    return asyncio.run(go())


def test_synthetic_private_probe_has_no_authority(tmp_path):
    lead, worker = run_probe(tmp_path), run_probe(tmp_path)
    assert lead["session_id"] != worker["session_id"]
    assert lead["admitted"] is False and lead["write_authority"] == "NONE"
    assert lead["message_id"] == "host-message-id" and lead["turn"] == 1
    assert lead["usage"] == dict(status="OBSERVED", input_tokens=4, output_tokens=2)
    assert lead["provider_cost"] is None and "fake-role" not in str(lead)


@pytest.mark.parametrize("case", ["wrong-model", "peer", "approval", "mode-change", "no-actual-message",
                                  "no-terminal", "eof", "wrong-message-id", "wrong-turn", "wrong-effort"])
def test_incomplete_or_wrong_native_seat_never_yields_receipt(tmp_path, case):
    with pytest.raises(DshUnavailable):
        run_probe(tmp_path, case)


def test_expected_server_version_not_product_release_label(tmp_path):
    with pytest.raises(DshUnavailable, match="unexpected native runtime"):
        run_probe(tmp_path, version="0.2.2-rc.5")


def test_missing_provider_usage_is_not_zero(tmp_path):
    assert run_probe(tmp_path, "no-usage")["usage"] == {"status": "UNAVAILABLE"}


def test_closed_profile_is_not_an_arbitrary_overlay(tmp_path):
    import json
    from services.control_plane.dsh_sdk_profile import closed_profile, DISABLED
    cred, cwd, store = (tmp_path / n for n in ("provider", "work", "events"))
    for path in (cred, cwd, store):
        path.mkdir()
    args = dict(model={"id": "model", "name": "Test", "input": ["text"], "reasoningEfforts": {"off":None,"high":"high","max":"max"}}, key_env="OPENAI_API_KEY", credential_home=cred, work=cwd, store=store)
    rows = json.loads(closed_profile(**args))
    assert {r["id"] for r in rows if r.get("disabled")} == {"llm-deepseek", *DISABLED}
    route = rows[0]["insert"][0]["config"]["providers"]["openai-direct"]
    assert [m["id"] for m in route["models"]] == ["model"] and route["baseURL"] == "https://api.openai.com/v1"
    for overrides in (dict(key_env="not a key name"), dict(model="bad/id"), dict(store=cwd), dict(work=cred)):
        with pytest.raises(ValueError):
            closed_profile(**{**args, **overrides})
    (cwd / "prior.txt").write_text("unrelated workspace")
    with pytest.raises(ValueError):
        closed_profile(**args)
