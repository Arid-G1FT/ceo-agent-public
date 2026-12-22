import pytest

from scripts.master_deerflow_context_probe import verify_compaction


def states():
    before = {"checkpoint_id": "before", "values": {"messages": [{"content": "scope_A"}, {"content": "read scope_A"},
                                                               {"content": "complete"}]}}
    after = {"checkpoint_id": "after", "parent_checkpoint_id": "before",
             "values": {"messages": [{"content": "scope_A"}, {"content": "complete"}], "summary_text": "read scope_A"}}
    receipt = {"thread_id": "thread-A", "compacted": True, "summary_updated": True, "checkpoint_id": "after",
               "removed_message_count": 1, "preserved_message_count": 2}
    return before, after, receipt


def test_scoped_compaction_evidence_checks_facts_and_checkpoint_lineage():
    result = verify_compaction("thread-A", "scope_A", "scope_B", *states())
    assert result["removed_message_count"] == 1 and result["summary_sha256"]


@pytest.mark.parametrize("case", ["wrong_thread", "unrelated_checkpoint", "unchanged_head", "cross_project_before",
                                  "cross_project_after", "wrong_counts", "missing_summary_fact", "lost_request"])
def test_synthetic_scope_proof_rejects_weak_compaction_receipts(case):
    before, after, receipt = states()
    if case == "wrong_thread":
        receipt["thread_id"] = "thread-B"
    elif case == "unrelated_checkpoint":
        after["parent_checkpoint_id"] = "other"
    elif case == "unchanged_head":
        before["checkpoint_id"] = after["checkpoint_id"] = "before"
    elif case == "cross_project_before":
        before["values"]["messages"][0]["content"] += " scope_B"
    elif case == "cross_project_after":
        after["values"]["summary_text"] += " scope_B"
    elif case == "wrong_counts":
        receipt["removed_message_count"] = 9
    elif case == "missing_summary_fact":
        after["values"]["summary_text"] = "generic response"
    elif case == "lost_request":
        after["values"]["messages"][0]["content"] = "other"
    with pytest.raises(ValueError):
        verify_compaction("thread-A", "scope_A", "scope_B", before, after, receipt)
