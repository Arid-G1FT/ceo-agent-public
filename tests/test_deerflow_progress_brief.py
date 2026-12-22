import json
import pytest


def test_public_report_enforces_five_facts_and_csv():
    from scripts.deerflow_progress_contract import FACTS, validate_outputs
    brief = "# 进度简报\n" + "\n".join(detail for _, _, detail in FACTS) + "\n未经人工抽验"
    csv = "事项,状态,事实\n" + "\n".join(",".join(row) for row in FACTS)
    validate_outputs(brief, csv)
    for bad in (brief.replace("269", "296"), brief.replace("未经人工抽验", "")):
        with pytest.raises(ValueError):
            validate_outputs(bad, csv)
    with pytest.raises(ValueError):
        validate_outputs(brief, csv.replace("尚待", "已完成"))


def test_deepseek_only_sees_selected_public_content_and_tool_names():
    from scripts.deerflow_progress_contract import NAMES, TASK, project_payload
    hidden = "LOCAL_METADATA_MUST_STAY_HERE"
    wire = TASK + "\nCreate and present each approved output file:\nnot-sent\nCEO Agent work-order context (JSON):\n" + hidden
    schemas = [{"type":"function","function":{"name":name,"description":hidden,"parameters":{}}}
               for name in ("write_approved_file", "present_files")]
    payload = {"messages":[{"role":"system","content":hidden},{"role":"user","content":wire}],
               "model":"deepseek-v4-pro","tools":schemas,"max_tokens":1600}
    first = project_payload(payload, wire)
    assert hidden not in json.dumps(first) and "not-sent" not in json.dumps(first)
    assert first["messages"][-1]["content"] == TASK
    with pytest.raises(ValueError):
        project_payload(payload, wire + "wrong")
    msg = {"role":"assistant","tool_calls":[{"type":"function","id":"call_1","function":{"name":"present_files",
           "arguments":json.dumps({"filepaths":["/mnt/user-data/outputs/"+n for n in NAMES]})}}]}
    history = [*payload["messages"],msg,{"role":"tool","tool_call_id":"call_1","content":"Successfully presented files"}]
    second = project_payload({**payload,"messages":history},wire)
    assert "/mnt/" not in json.dumps(second) and hidden not in json.dumps(second)
    assert json.loads(second["messages"][-2]["tool_calls"][0]["function"]["arguments"]) == {"filepaths":NAMES}
    with pytest.raises(ValueError):
        project_payload({**payload,"tools":[*schemas,{"function":{"name":"extra"}}]},wire)
