"""No weights, network, payment credentials or provider configuration in these tests."""
import sqlite3

import pytest

from services.evaluation.llama import CONTEXT, Journal, request_body, validate_assets


def journal(tmp, **changes):
    return Journal(tmp / "receipts.sqlite", dict(requests=2, tokens=CONTEXT + 15, **changes),
                   history={"requests": 76, "tokens": 93372, "cash_micros": 0, "reserved": 0})


def answer(request):
    return {"id": "receipt-1", "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
            "choices": [{"finish_reason": "stop", "message": {"content": '{"x":"ok"}'}}]}


def body():
    return request_body("test", {"type": "object", "properties": {"x": {"type": "string"}}}, 101)


def test_reserve_before_send_durable_resume_limits_and_no_double_charge(tmp_path):
    book = journal(tmp_path)
    def checked(request):
        explicit = journal(tmp_path)
        assert explicit.totals()["reserved"] == CONTEXT
        with pytest.raises(ValueError, match="outstanding"):
            explicit.call("another", "other", request, answer)
        return answer(request)
    a = book.call("sample.A", "draft", body(), checked)
    assert a.reply == {"x": "ok"} and a.input_tokens == 12 and a.output_tokens == 4
    resumed = journal(tmp_path)
    assert resumed.call("sample.A", "draft", body(), lambda r: pytest.fail("replayed")) == a
    assert resumed.totals() == {"requests": 77, "tokens": 93388, "cash_micros": 0, "reserved": 0}
    with pytest.raises(ValueError, match="conflict"):
        resumed.call("sample.A", "draft", {**body(), "seed": 68}, answer)
    with pytest.raises(ValueError, match="limit"):
        resumed.call("sample.A", "other", body(), answer)
    with pytest.raises(ValueError, match="conflict"):
        journal(tmp_path, revision="mismatch")


@pytest.mark.parametrize("bad", [{"prompt_tokens": True}, {"total_tokens": 17}, {"completion_tokens": -1},
                                 {"total_tokens": None}, {"total_tokens": 8204, "prompt_tokens": 8200}])
def test_unknown_or_excess_usage_locks_future_inference(tmp_path, bad):
    book = journal(tmp_path)
    reply = answer(None)
    reply["usage"].update(bad)
    with pytest.raises(ValueError):
        book.call("s", "0", body(), lambda r: reply)
    assert book.totals()["reserved"] == CONTEXT
    with pytest.raises(ValueError, match="outstanding"):
        journal(tmp_path).call("g", "0", body(), answer)


def test_truncated_or_invalid_answer_charged_then_explicit_retry_only(tmp_path):
    book = journal(tmp_path)
    reply = answer(None)
    reply["choices"][0]["finish_reason"] = "length"
    receipt = book.call("s", "0", body(), lambda r: reply)
    assert receipt.reply is None and receipt.output_tokens == 4
    assert book.totals()["reserved"] == 0 and book.totals()["tokens"] == 93388
    with pytest.raises(ValueError, match="duplicate"):
        book.call("other", "1", body(), answer)


def test_link_tampering_and_nonzero_history_rejected(tmp_path):
    book = journal(tmp_path)
    book.call("trial", "1", body(), answer)
    with sqlite3.connect(book.path) as db:
        db.execute("update calls set response = '{}'")
    with pytest.raises(ValueError):
        book.call("trial", "1", body(), answer)
    with pytest.raises(ValueError):
        Journal(tmp_path / "x", {}, history={"requests": 1, "tokens": 10, "cash_micros": 5, "reserved": 0})
    (tmp_path / "vulkan-b13171.zip").write_bytes(b"unknown-runtime")
    with pytest.raises(ValueError):
        validate_assets(tmp_path)


def test_recompute_cannot_reserve_a_missing_receipt(tmp_path):
    book = journal(tmp_path)
    with pytest.raises(ValueError, match="missing"):
        book.call("a", "open", body(), None)
    assert book.totals()["reserved"] == 0 and book.totals()["requests"] == 76


def test_launch_is_offline_and_browser_origins_restricted(tmp_path, monkeypatch):
    from services.evaluation import llama

    monkeypatch.setattr(llama, "validate_assets", lambda p: ("runtime", "weights"))
    monkeypatch.setenv("UNRELATED_VARIABLE", "never-inherit")

    def intercept(args, **kwargs):
        assert "UNRELATED_VARIABLE" not in kwargs["env"]
        assert all(flag in args for flag in ("--offline", "--no-ui", "--no-agent", "--no-slots"))
        assert args[args.index("--cors-origins") + 1] == f"http://127.0.0.1:{llama.PORT}"
        raise RuntimeError("launch checked")

    monkeypatch.setattr(llama.subprocess, "Popen", intercept)
    with pytest.raises(RuntimeError, match="launch checked"):
        with llama.local_model(tmp_path, tmp_path):
            pytest.fail("must not launch")
