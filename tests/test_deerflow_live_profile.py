from scripts.master_deerflow_run import gateway_config


def test_isolated_run_uses_metered_model_and_grants_no_native_tools(tmp_path):
    profile = gateway_config(tmp_path)
    model, = profile["models"]
    assert model["use"] == "adapters.executors.deerflow.metered_deepseek:MeteredChatDeepSeek"
    assert model["max_retries"] == 0 and "api_key" not in model
    assert profile["sandbox"]["allow_host_bash"] is False
    assert profile["authorization"]["enabled"] and profile["authorization"]["fail_closed"]
    roles = profile["authorization"]["provider"]["config"]["roles"]
    for role in ("admin", "user"):
        assert roles[role]["tools"] == {"allow": []}
        assert roles[role]["sandbox"] == {"allow": False}
    assert not profile["title"]["enabled"] and not profile["memory"]["enabled"]


def test_run_receipt_and_provider_must_agree():
    import pytest
    from scripts.master_deerflow_run import reconcile_run
    run = dict(total_input_tokens=29, total_output_tokens=4, total_tokens=33, llm_call_count=1)
    row = dict(provider="deepseek", model="deepseek-v4-pro", response_model="deepseek-v4-pro",
               input_tokens=29, output_tokens=4, tokens=33, http_status=200,
               reconciliation_status="SETTLED", attempt_id="a")
    assert reconcile_run(run, [row], "a")["total_tokens"] == 33
    for rows in ([], [dict(row, tokens=32)], [dict(row, attempt_id="b")], [dict(row, http_status=402)]):
        with pytest.raises(ValueError):
            reconcile_run(run, rows, "a")


def test_tool_round_only_exposes_one_lookup_and_uses_durable_events(tmp_path):
    config = gateway_config(tmp_path, tool_round=True)
    assert [tool["name"] for tool in config["tools"]] == ["lookup_synthetic_record"]
    assert config["run_events"]["backend"] == "db"
    for role in config["authorization"]["provider"]["config"]["roles"].values():
        assert role["tools"]["allow"] == ["lookup_synthetic_record"]
        assert role["sandbox"] == {"allow": False}


def test_gateway_respects_lower_operator_limits_and_rejects_fixture_ledgers(tmp_path, monkeypatch):
    import pytest
    from scripts import master_deerflow_run
    from scripts.master_deerflow_run import live_limits
    # Exercise the required canonical location in an isolated project, never a developer's real ledger.
    monkeypatch.setattr(master_deerflow_run, "ROOT", tmp_path)
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "63")
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "75000")
    monkeypatch.delenv("CEO_AGENT_LEDGER", raising=False)
    with pytest.raises(ValueError, match="ledger"):
        live_limits()
    (tmp_path / "data").mkdir()
    (tmp_path / "data/real-usage-ledger.json").write_text("{}", encoding="utf-8")
    assert live_limits() == {"CEO_AGENT_MAX_REQUESTS": "63", "CEO_AGENT_MAX_TOKENS": "75000"}
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "test.json"))
    with pytest.raises(ValueError, match="ledger"):
        live_limits()
