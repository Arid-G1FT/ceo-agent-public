"""The control arms and blinded judge must keep their original preparation and budgets."""
import json

import pytest

from services.evaluation import pilot, study
from services.evaluation.llama import Journal
from tests.addendum.test_trial import Fixture


def run(client, folder, name, policy):
    case = next(c for c in pilot.corpus().cases if c.id == name)
    book = Journal(folder / (policy or "classic"), pilot.design()["limits"],
                   history={"requests": 0, "tokens": 0, "cash_micros": 0, "reserved": 0})
    stub = Fixture()
    kwargs = {"panel_policy": policy} if policy else {}
    raw = pilot.run_pair(client, book, stub, case, 1, **kwargs)
    study.replay(raw, pilot.run_pair(client, book, None, case, 1, **kwargs))
    assert book.totals()["reserved"] == 0
    return raw, [r["messages"][0]["content"] for r in stub.work]


@pytest.mark.parametrize("name", ["retry", "no_new"])
def test_control_prompt_parity_and_scoped_sources(lab, monkeypatch, tmp_path, name):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    old, before = run(lab.client, tmp_path, name, None)
    new, after = run(lab.client, tmp_path, name, "EVIDENCE_V2")
    assert len(before) == len(after)
    if name == "no_new":
        assert before == after
        return
    diffs = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert len(diffs) == 6
    first, second, x, y, m, n = [b for _, b in diffs]
    rule = pilot.design()["tasks"][name]
    for packet, shown, hidden in ((first, "rule", "change"), (second, "change", "rule")):
        assert rule[shown] in packet and rule[hidden] not in packet
        assert "封存首稿" in packet and "已覆盖" in packet
        assert "匿名选项" not in packet and "基准正文" not in packet
    assert all("指定质询" in t and rule["rule"] in t and rule["change"] in t for t in (x, y))
    assert all("反例" in t and "SURVIVES" in t for t in (m, n))
    c = new["arms"]["C"]
    assert len(c["cards"]) == 4 and len(c["calls"]) == len(old["arms"]["C"]["calls"])
    assert c["panel"]["outcome"] == "HELD"
    assert [card["mechanism"] for card in c["cards"][2:]] == [
        json.loads(t.splitlines()[-2])["当前"]["mechanism"] for t in (m, n)]
    assert not any("已覆盖" in msg or "指定质询" in msg for msg in after if "匿名评委" in msg)


def test_two_revisions_keep_slots_and_refutations_out_of_delivery(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    case = next(c for c in pilot.corpus().cases if c.id == "retry")
    book = Journal(tmp_path / "receipts", pilot.design()["limits"],
                   history={"requests": 0, "tokens": 0, "cash_micros": 0, "reserved": 0})
    stub = Fixture()
    originals, revisions = [], []

    def answer(body):
        result = stub(body)
        msg = result["choices"][0]["message"]
        data = json.loads(msg["content"])
        text = body["messages"][0]["content"]
        if "封存首稿" in text:
            originals.append(data["card"]["mechanism"])
        if "指定质询" in text:
            assert not any(v in text for v in revisions)
            data["revise"] = True
            data["card"]["mechanism"] = f"替换稿{len(revisions)}"
            revisions.append(data["card"]["mechanism"])
        if "verdict" in data:
            data["different"] = dict.fromkeys(data["different"], True)
            current = json.loads(text.splitlines()[-2])["当前"]
            data["verdict"] = "REFUTED" if current["mechanism"] == "替换稿0" else "UNRESOLVED"
        msg["content"] = json.dumps(data, ensure_ascii=False)
        return result

    raw = pilot.run_pair(lab.client, book, answer, case, 1, panel_policy="EVIDENCE_V2")
    study.replay(raw, pilot.run_pair(lab.client, book, None, case, 1, panel_policy="EVIDENCE_V2"))
    arm = raw["arms"]["C"]
    assert revisions == ["替换稿0", "替换稿1"]
    assert [c["mechanism"] for c in arm["cards"][2:]] == revisions
    assert arm["statuses"][2:] == ["REJECTED", "RESERVE"]
    assert arm["delivery"]["choice"] not in arm["codes"][2:]
    deliveries = [w["messages"][0]["content"] for w in stub.work if "担任唯一执行者" in w["messages"][0]["content"]]
    assert len(deliveries) == 3 and not any(v in "".join(deliveries) for v in revisions)
    blind = [w["messages"][0]["content"] for w in stub.work if "匿名评委" in w["messages"][0]["content"]]
    assert len(blind) == 4 and all(v in "".join(blind) for v in revisions)
    options = json.loads(blind[-1].splitlines()[-2])["匿名选项"]
    assert not set(originals) & set(options.values())
