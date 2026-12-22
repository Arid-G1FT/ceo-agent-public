"""Recorded protocol shapes only. These tests never connect to Codex."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.control_plane.codex_session import TurnFailure
from tests.addendum.test_native_planning import answer, channel, event


def snapshot(inputs=345, outputs=70, before=(0, 0)):
    def pair(i, o):
        return dict(inputTokens=i, outputTokens=o, totalTokens=i + o)
    return event("thread/tokenUsage/updated", tokenUsage=dict(
        last=pair(inputs, outputs), total=pair(inputs + before[0], outputs + before[1])))


def test_matching_updates_count_once_and_only_fresh_deltas_count():
    final, first, completed = answer()
    second = snapshot(52, 19, (345, 70))
    events = [first, deepcopy(first), final, completed,
              first, second, deepcopy(second), final, completed]
    client = channel(events)
    result = client.turn("seat", {})
    assert (result.usage.input_tokens, result.usage.output_tokens) == (345, 70)
    client.rpc = lambda *_: {"turn": {"id": "next"}}
    for packet in events:
        if packet["method"] == "turn/completed":
            packet["params"]["turn"]["id"] = "next"
        else:
            packet["params"]["turnId"] = "next"
    result = client.turn("seat", {})
    assert (result.usage.input_tokens, result.usage.output_tokens) == (52, 19)
    assert not events


def test_incremental_updates_are_checked_before_summing():
    final, first, completed = answer()
    result = channel([first, snapshot(32, 7, (345, 70)), final, completed]).turn("seat", {})
    assert (result.usage.input_tokens, result.usage.output_tokens) == (377, 77)


@pytest.mark.parametrize("invalid", [snapshot(1, 1), snapshot(-1, 2), snapshot(True, 2),
                                      snapshot(7, 7, (345, 72)), snapshot(2, 10, (343, 60)),
                                      event("thread/tokenUsage/updated", tokenUsage={})])
def test_incoherent_usage_consumes_terminal_without_applying_reply(invalid):
    final, first, completed = answer()
    events = [first, invalid, final, completed]
    with pytest.raises(TurnFailure) as problem:
        channel(events).turn("seat", {})
    assert not events and problem.value.reason == "USAGE_AMBIGUOUS"
    assert problem.value.usage.status == "UNAVAILABLE" and problem.value.usage.ref == "codex:turn"


@pytest.mark.parametrize("archived", [True, False])
def test_compaction_does_not_act_or_lose_the_terminal(archived):
    final, first, completed = answer()
    item = {"type":"contextCompaction", "id":"compact-1"}
    events = [first, deepcopy(first), final, completed]
    if archived:
        completed["params"]["turn"]["items"].append(item)
    else:
        events.insert(1, event("item/completed", item=item))
    with pytest.raises(TurnFailure) as problem:
        channel(events).turn("seat", {})
    assert problem.value.reason == "CONTEXT_COMPACTED" and not events
    assert problem.value.usage.input_tokens == 345


def test_compaction_resets_only_the_interrupted_review_pages(tmp_path, monkeypatch):
    from hashlib import sha256
    from services.control_plane import native_files
    path = tmp_path / "test.txt"
    data = b"x" * 8100
    path.write_bytes(data)
    monkeypatch.setattr(native_files, "get", lambda *args: {"order": {"task_id": "t", "project_id": "p"}})
    monkeypatch.setattr(native_files.governance, "workspace_destination", lambda *args: path)
    item = dict(task="t", attempt="a", status="APPLIED", action="more", result={}, actor="critic")
    log = [dict(item, action="files", result={"written":{"test.txt":sha256(data).hexdigest()}}), item]
    state = {"project_id":"p", "spec":{"reviewer":"critic"}, "engineering":{"execution":log}}
    def page():
        return native_files.verify_files(None, state, "t", "a")[1]["page"]

    assert page() == 2
    log.append(dict(item, status="REJECTED", failure="CONTEXT_COMPACTED", attempt="other", actor="other"))
    assert page() == 2
    log.append(dict(item, status="REJECTED", failure="CONTEXT_COMPACTED"))
    assert page() == 1
    log.append(item)
    assert page() == 2
    # The same reviewer may compact while answering a question between pages.
    log.append(dict(item, status="REJECTED", failure="CONTEXT_COMPACTED", attempt=None))
    assert page() == 1
    log.append(item)
    assert page() == 2
    log.append(dict(item, status="REJECTED", failure="UPSTREAM_UNAVAILABLE", compacted=True))
    assert page() == 1


def test_replayed_snapshot_alone_cannot_apply_a_later_response():
    final, first, completed = answer()
    client = channel([first, final, completed, first, final, completed])
    assert client.turn("seat", {}).usage.status == "OBSERVED"
    with pytest.raises(TurnFailure, match="native turn did not complete") as failure:
        client.turn("seat", {})
    assert failure.value.reason == "USAGE_AMBIGUOUS"


def test_conflict_cannot_turn_an_interruption_into_a_terminal_receipt():
    final, first, completed = answer()
    events = [first, snapshot(1, 1)]
    client = channel(events)

    def receive(deadline):
        if events:
            return events.pop(0)
        raise TimeoutError

    client.receive = receive
    with pytest.raises(TimeoutError):
        client.turn("seat", {})
    assert client.last_turn_failure == "TURN_OUTCOME_UNKNOWN"


@pytest.mark.parametrize("bad", [event("thread/tokenUsage/updated", threadId="other"),
    event("item/completed", turnId="stale", item={"type":"contextCompaction"}),
    event("item/completed", item={"type":"commandExecution"})])
def test_duplicate_updates_never_suppress_a_foreign_or_active_event(bad):
    final, first, completed = answer()
    with pytest.raises(HTTPException) as problem:
        channel([first, deepcopy(first), bad, final, completed]).turn("seat", {})
    assert problem.value.status_code == 403


@pytest.mark.parametrize("terminal", [True, False])
def test_failed_compaction_survives_private_broker(terminal):
    from services.control_plane.native_broker import Bank, Connected
    from tests.addendum.test_desktop_supervisor import link
    item = {"type":"contextCompaction", "id":"compact-1"}
    _, meter, end = answer()
    end["params"]["turn"].update(status="failed", items=[item] if terminal else [])
    events = [meter, end] if terminal else [event("item/completed", item=item), meter, end]
    client = channel(events)
    bank = Bank(None)
    bank.clients["private"] = client
    transport = link(bank)
    try:
        with pytest.raises(TurnFailure) as result:
            Connected(transport, "private").turn("seat", {})
        assert result.value.reason == "TURN_FAILED" and result.value.compacted
        assert result.value.usage.input_tokens == 345 and not events
    finally:
        transport.close()


@pytest.mark.parametrize("middle", ["same", "zero", "missing", "stale", "ambiguous"])
def test_stale_and_empty_updates_never_rebase_or_count_again(middle):
    queue = []
    client = channel(queue)

    def turn(i, *notifications):
        name = str(i)
        client.rpc = lambda *_: {"turn":{"id":name}}
        final, _, completed = answer()
        completed["params"]["turn"]["id"] = name
        for n in [*notifications, final]:
            n["params"]["turnId"] = name
            queue.append(n)
        queue.append(completed)
        return client.turn("seat", {})

    assert turn(1, snapshot()).usage.status == "OBSERVED"
    if middle == "missing":
        assert turn(2).usage.status == "UNAVAILABLE"
    else:
        sample = {"same": snapshot(), "zero": snapshot(0, 0, (345, 70)), "stale":snapshot(8, 4),
                  "ambiguous":snapshot(80, 2, (400, 90))}[middle]
        with pytest.raises(TurnFailure):
            turn(2, sample)
    with pytest.raises(TurnFailure) as problem:
        turn(3, snapshot())
    assert problem.value.reason == "USAGE_AMBIGUOUS" and not queue
    if middle != "ambiguous":
        fresh = turn(4, snapshot(40, 3, (345, 70)))
        assert (fresh.usage.input_tokens, fresh.usage.output_tokens) == (40, 3)
