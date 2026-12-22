"""The official metered DeepSeek client with an outbound view limited to this public brief."""
import hashlib
import json
import os
from pathlib import Path

from deerflow.utils.messages import get_original_user_content_text
from langchain_core.messages import HumanMessage

from adapters.executors.deerflow.metered_deepseek import MeteredChatDeepSeek
from scripts.deerflow_progress_contract import PREFIX, project_payload, short_names


class PublicProgressDeepSeek(MeteredChatDeepSeek):
    def _get_request_payload(self, input_, **kwargs):
        selected = []
        for message in self._convert_input(input_).to_messages():
            if isinstance(message, HumanMessage):
                if message.additional_kwargs.get("hide_from_ui"):
                    continue
                source = get_original_user_content_text(message.content, message.additional_kwargs)
                message = HumanMessage(content=source)
            selected.append(message)
        raw = super()._get_request_payload(selected, **kwargs)
        users = [m["content"] for m in raw["messages"] if m["role"] == "user"]
        if len(users) != 1 or not isinstance(users[0], str) or (
                hashlib.sha256(users[0].encode()).hexdigest() != os.environ["CEO_PROGRESS_WIRE_SHA256"]):
            raise ValueError("Unexpected local WorkOrder content for public model")
        result = project_payload(raw, users[0])
        home = Path(os.environ["DEER_FLOW_HOME"]).resolve(strict=True)
        if not home.parent.name.startswith("deerflow-progress-"):
            raise ValueError("Expected the isolated approved progress Run")
        with (home / "outbound-public.jsonl").open("a", encoding="utf8") as audit:
            audit.write(json.dumps(result, ensure_ascii=False) + "\n")
        return result

    def _create_chat_result(self, *args, **kwargs):
        result = super()._create_chat_result(*args, **kwargs)
        for candidate in result.generations:
            for call in candidate.message.tool_calls:
                if call["name"] == "present_files":
                    names = short_names(call["args"].get("filepaths"))
                    call["args"] = {"filepaths": [PREFIX + n for n in names]}
        return result
