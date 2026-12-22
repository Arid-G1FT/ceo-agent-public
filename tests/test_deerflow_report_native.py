"""Exercise the pinned DeerFlow tools and compaction in their isolated SDK."""

from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".tools/deerflow-ec3f3d4/backend/.venv/Scripts/python.exe"
FILES = {"brief.md": {"max_bytes": 512, "content_type": "text/markdown"},
         "sales.csv": {"max_bytes": 256, "content_type": "text/csv"}}


def _sdk(case):
    result = subprocess.run([str(PYTHON), "-B", str(Path(__file__).resolve()), "--probe", case],
                            cwd=ROOT, capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == f"FIXED_REPORT_NATIVE_OK {case}"


def test_report_native_tools_and_independent_bytes():
    _sdk("tools")


def test_report_native_compaction_partition_and_scope():
    _sdk("compaction")


def _must_reject(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError("Expected rejection")


def _tools(adapter):
    import json
    import os
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from deerflow.tools.builtins.present_file_tool import present_file_tool
    from langchain.tools import ToolRuntime
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    from adapters.executors.deerflow.approved_files import write_approved_file
    from adapters.executors.deerflow.output_writer import POLICY_ENV, thread_outputs
    from packages.contracts.deerflow_report import verify_report_tools

    def provider_call(name, call_id, arguments):
        return {"role": "assistant", "content": "", "tool_calls": [{"id": call_id, "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}

    attempt = "ec00a7e7-bd6a-43c9-a97d-1d4e00d0b785"
    with TemporaryDirectory(prefix="deerflow-report-native-") as directory:
        home = Path(directory).resolve()
        root = thread_outputs(home, attempt)
        state = {"thread_data": {"outputs_path": str(root)}, "artifacts": []}
        config = {"configurable": {"thread_id": attempt}}
        reads = []

        def read_file(name, max_bytes):
            assert name in FILES and max_bytes == FILES[name]["max_bytes"]
            reads.append(name)
            with (root / name).open("rb") as source:
                return source.read(max_bytes + 1)

        def runtime(call_id):
            return ToolRuntime(state=state, context={"thread_id": attempt, "user_id": "default"}, config=config,
                               stream_writer=lambda _: None, tool_call_id=call_id, store=None)

        with patch.dict(os.environ, {"DEER_FLOW_HOME": str(home), POLICY_ENV: json.dumps({
            "attempt_id": attempt, "root": str(root), "files": FILES,
        })}):
            for name, text in {"brief.md": "# South\n", "sales.csv": "region,units\nSouth,17\n"}.items():
                call_id = f"write-{name.split('.')[0]}"
                arguments = {"name": name, "content": text}
                message = provider_call("write_approved_file", call_id, arguments)
                tool_result = write_approved_file.invoke({"type": "tool_call", "name": "write_approved_file", "id": call_id,
                                                         "args": {**arguments, "runtime": runtime(call_id)}})
                assert isinstance(tool_result, ToolMessage) and tool_result.name == "write_approved_file"
                observed = adapter.observe_report_tool(message, FILES, tool_result, read_file)
                assert observed["files"] == {name: text.encode()}
                assert verify_report_tools(message, FILES, [observed])["results"][0]["tool_call_id"] == call_id
                for changes in ({"tool_call_id": "old-call"}, {"name": "foreign-tool"}, {"status": "error"},
                                {"content": '{"bytes":1,"bytes":1}'}):
                    bad = tool_result.model_copy(update=changes)
                    before = len(reads)
                    _must_reject(lambda: adapter.observe_report_tool(message, FILES, bad, read_file))
                    assert len(reads) == before
                _must_reject(lambda: adapter.observe_report_tool(message, FILES, tool_result, lambda *_: b"tampered"))

            call_id = "present-both"
            message = provider_call("present_files", call_id, {"filepaths": ["sales.csv", "brief.md"]})
            paths = adapter.present_paths(message, FILES)
            assert paths == ["/mnt/user-data/outputs/sales.csv", "/mnt/user-data/outputs/brief.md"]
            _must_reject(lambda: adapter.present_paths(provider_call("present_files", call_id, {
                "filepaths": ["../sales.csv", "brief.md"]}), FILES))
            result = present_file_tool.func(runtime=runtime(call_id), filepaths=paths, tool_call_id=call_id)
            assert isinstance(result, Command) and result.update["artifacts"] == paths
            observed = adapter.observe_report_tool(message, FILES, result, read_file)
            assert [row["path"] for row in observed["result"]["files"]] == list(reversed(paths))
            assert verify_report_tools(message, FILES, [observed])["results"][0]["tool_call_id"] == call_id

            state["artifacts"] = paths  # Cumulative artifacts already present on a later call.
            failed = present_file_tool.func(runtime=runtime(call_id), filepaths=[str(root.parent / "outside.md")],
                                            tool_call_id=call_id)
            assert failed.update["messages"][0].status == "success"  # Native default also applies to error text.
            assert failed.update["messages"][0].content.startswith("Error:") and "artifacts" not in failed.update
            stale = Command(update={**failed.update, "artifacts": state["artifacts"]})
            old = present_file_tool.func(runtime=runtime("old-call"), filepaths=paths, tool_call_id="old-call")
            altered = Command(update={**result.update, "artifacts": list(reversed(paths))})
            missing = Command(update={"messages": result.update["messages"]})
            for candidate in (failed, stale, old, altered, missing):
                before = len(reads)
                _must_reject(lambda: adapter.observe_report_tool(message, FILES, candidate, read_file))
                assert len(reads) == before


async def _compaction(adapter):
    import asyncio
    from types import SimpleNamespace

    from deerflow.agents.middlewares.summarization_middleware import DeerFlowSummarizationMiddleware
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from langgraph.graph.message import REMOVE_ALL_MESSAGES

    ready, deliver, revisit = asyncio.Event(), asyncio.Event(), asyncio.Event()
    sent, inherited = {}, []

    async def later():
        await revisit.wait()
        return adapter.active_compaction()

    class SummarySender(BaseChatModel):
        @property
        def _llm_type(self):
            return "fixed-sdk-report-probe"

        def _generate(self, messages, **kwargs):
            raise AssertionError("The native summarizer must use the async sender")

        async def _agenerate(self, messages, **kwargs):
            source = adapter.active_compaction()
            marker = source["removed"][0]["id"].split("-")[0]
            assert marker not in sent
            sent[marker] = source
            inherited.append(asyncio.create_task(later()))
            if len(sent) == 2:
                ready.set()
            await deliver.wait()
            assert adapter.active_compaction() == source
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"Synthetic {marker} summary"))])

    def history(marker):
        return [SystemMessage(id=f"{marker}-system", content="System must survive."),
                HumanMessage(id=f"{marker}-user", content="Original request must survive."),
                AIMessage(id=f"{marker}-first", content="First approved write.", tool_calls=[{
                    "id": f"{marker}-write1", "name": "write_approved_file", "args": {"name": "brief.md", "content": "# sales"},
                    "type": "tool_call"}]),
                ToolMessage(id=f"{marker}-result1", tool_call_id=f"{marker}-write1", content="First JSON receipt."),
                AIMessage(id=f"{marker}-second", content="Second approved write.", tool_calls=[{
                    "id": f"{marker}-write2", "name": "write_approved_file", "args": {"name": "sales.csv", "content": "South,17"},
                    "type": "tool_call"}]),
                ToolMessage(id=f"{marker}-result2", tool_call_id=f"{marker}-write2", content="Second JSON receipt.")]

    sender = SummarySender()
    middleware = adapter.ReportSummarizationMiddleware(sender, token_counter=len)
    assert isinstance(middleware, DeerFlowSummarizationMiddleware)
    policy = middleware.release_policy_parameters()
    assert policy["keep"] == ["messages", 2] and policy["trim_tokens_to_summarize"] is None
    assert policy["trigger"] == ["messages", 5]
    try:
        middleware.compact_state({"messages": history("sync")}, SimpleNamespace(context={}))
    except RuntimeError:
        pass
    else:
        raise AssertionError("The report summary model may only run in its asynchronous scope")
    assert await middleware.abefore_model({"messages": history("short")[:4]}, SimpleNamespace(context={})) is None
    assert adapter.active_compaction() is None and not sent

    histories = {marker: history(marker) for marker in ("north", "south")}
    jobs = [asyncio.create_task(middleware.abefore_model({"messages": messages, "summary_text": f"Old {marker} summary"},
                                SimpleNamespace(context={"thread_id": marker}))) for marker, messages in histories.items()]
    await asyncio.wait_for(ready.wait(), timeout=8)
    assert adapter.active_compaction() is None
    deliver.set()
    for (marker, messages), update in zip(histories.items(), await asyncio.gather(*jobs), strict=True):
        assert isinstance(update["messages"][0], RemoveMessage) and update["messages"][0].id == REMOVE_ALL_MESSAGES
        assert update["messages"][1:] == [*messages[:2], *messages[-2:]]
        assert update["summary_text"] == f"Synthetic {marker} summary"
        assert sent[marker]["removed"] == [
            {"id": messages[2].id, "role": "assistant", "content": messages[2].content, "tool_calls": messages[2].tool_calls},
            {"id": messages[3].id, "role": "tool", "content": messages[3].content, "tool_call_id": messages[3].tool_call_id},
        ]
        assert sent[marker]["kept"] == [
            {"id": messages[0].id, "role": "system", "content": messages[0].content},
            {"id": messages[1].id, "role": "user", "content": messages[1].content},
            {"id": messages[4].id, "role": "assistant", "content": messages[4].content, "tool_calls": messages[4].tool_calls},
            {"id": messages[5].id, "role": "tool", "content": messages[5].content, "tool_call_id": messages[5].tool_call_id},
        ]
        assert sent[marker]["previous_summary"] == f"Old {marker} summary"
    revisit.set()
    assert await asyncio.gather(*inherited) == [None, None] and adapter.active_compaction() is None

    for corrupt in ({"id": None}, {"id": "bad-system"}, {"content": "x" * 27000}):
        messages = history("bad")
        messages[2] = messages[2].model_copy(update=corrupt)
        try:
            await middleware.abefore_model({"messages": messages}, SimpleNamespace(context={}))
        except ValueError:
            pass
        else:
            raise AssertionError("Unbounded or ambiguous native source was accepted")
        assert adapter.active_compaction() is None and set(sent) == {"north", "south"}



def test_report_model_replays_one_native_call_and_decodes_tools():
    _sdk("model")


async def _model(adapter):
    import asyncio
    from hashlib import sha256
    import json
    from types import SimpleNamespace
    from tempfile import TemporaryDirectory
    from unittest.mock import patch
    from uuid import uuid4

    from langchain_core.messages import HumanMessage
    from adapters.executors.deerflow import container_broker as box
    from packages.contracts.deerflow_context import canonical
    from scripts import deerflow_container_entry as entry

    attempt, run, task, checkpoint = map(str, (uuid4(), uuid4(), uuid4(), uuid4()))
    digest = sha256(b"synthetic approved prompt").hexdigest()
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        binding = dict(mode="report-broker", attempt_id=attempt, files=FILES, prompt_sha256=digest)
        runtime = SimpleNamespace(context={"thread_id": attempt, "run_id": run},
                                  execution_info=SimpleNamespace(task_id=task, checkpoint_id=checkpoint,
                                                                 thread_id=attempt, node_attempt=1))
        call = {"id": "write-one", "type": "function", "function": {"name": "write_approved_file",
               "arguments": canonical({"name": "brief.md", "content": "test"})}}
        raw = canonical({"id": "synthetic-id", "object": "chat.completion", "model": box.MODEL, "created": 1,
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": "", "tool_calls": [call]}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}}).encode()
        with patch.object(entry, "WORK", work), patch.object(entry, "_read_bootstrap", return_value=binding), \
             patch.object(adapter, "get_runtime", return_value=runtime):
            model = adapter.ReportBrokerChatModel(model=box.MODEL)
            messages = [HumanMessage(content="synthetic approved prompt", id="human-1")]
            pending = asyncio.create_task(model._agenerate(messages))
            for _ in range(100):
                request = box.pull_report_request(work, run_id=run, prompt_sha256=digest)
                if request is not None:
                    break
                await asyncio.sleep(.01)
            assert request["slot"] == 1 and request["purpose"] == "lead"
            box.push_report_response(work, box.make_report_response(request, raw), run_id=run, prompt_sha256=digest)
            first = (await pending).generations[0].message
            assert first.tool_calls[0]["args"] == {"name": "brief.md", "content": "test"}
            assert first.usage_metadata == {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}
            runtime.execution_info.node_attempt = 2
            result = await asyncio.wait_for(model._agenerate(messages), timeout=1)
            assert result.generations[0].message == first
            assert not (work / "report-request-2.json").exists()


def _probe(case):
    import asyncio
    import os

    os.environ.update(PYTHON_DOTENV_DISABLED="1", LANGSMITH_TRACING="false", OTEL_SDK_DISABLED="true")
    sys.path.insert(0, str(ROOT))
    from adapters.executors.deerflow import report_native

    if case == "tools":
        _tools(report_native)
    elif case == "model":
        asyncio.run(_model(report_native))
    else:
        asyncio.run(_compaction(report_native))
    print(f"FIXED_REPORT_NATIVE_OK {case}")


if __name__ == "__main__" and sys.argv[1:2] == ["--probe"]:
    _probe(sys.argv[2])
