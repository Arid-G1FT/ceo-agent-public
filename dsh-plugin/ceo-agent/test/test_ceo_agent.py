import importlib.util
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import call, patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "ceo_agent.py"
SPEC = importlib.util.spec_from_file_location("ceo_agent_plugin", SCRIPT)
ceo_agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ceo_agent)


class CeoAgentPluginTest(unittest.TestCase):
    def test_plan_rejection_gives_scoped_help_without_echoing_inputs_or_retrying(self):
        marker = "internal-only-detail"
        cases = [
            ([{"loc": ["body", "nodes", 2, "permissions"], "type": "list_type",
               "input": {"tools": [marker]}, "msg": marker}], "permissions.*字符串数组"),
            ("ordinary DSH tasks need an eligible non-root worker and a local charter", "执行.*charter.*复核"),
            ("DAG cycle or unknown dependency", "前置.*循环"),
            ("add one independent_reviewer under the worker's parent or an ancestor", "上级.*独立复核"),
            ("child permissions exceed parent", "上级.*权限"),
            ("secret-like content rejected; content not retained", "疑似凭据.*移除.*未保存"),
            ("duplicate plan key", "重复"),
            ("invalid node profile or parent", "角色.*上级"),
            ("unknown accountable node", "执行者"),
            ("native workspace requires a bound dispatch root", "工作目录.*绑定"),
            ([{"loc": ["body", "nodes", marker, "permissions"], "type": "list_type"}], "计划字段"),
            ({"message": marker}, "计划字段"),
            ("select an independent reviewer from this bound plan", "复核.*本计划.*profile.*independent_reviewer"),
            ("selected reviewer outside nearest eligible team", "最近.*复核.*不得跳过"),
            ([{"type": "extra_forbidden", "loc": ["body", "nodes", 0, marker], "input": marker}],
             "节点.*额外字段.*profile.*permissions"),
            ([{"type": "extra_forbidden", "loc": ["body", "nodes", marker, marker]}], "计划字段"),
            ([{"type": "extra_forbidden", "loc": ["body", "tasks", 0, marker]}], "计划字段"),
            ("quote the explicit start prerequisite for this task, not a separate request", "开工前提.*普通要求"),
            ("start conditions need a DSH thread that can receive new evidence", "原对话.*补证"),
            ("exclusive handoff needs a unique origin and recipient", "来源.*接收人"),
            ("selected input conflicts with the exclusive recipient", "指定接收人.*其他工单"),
            ("ambiguous source excerpt for this project", "原需求.*多次.*接收人"),
            ("invalid source excerpt for this project", "原需求.*原话"),
            ("source excerpts require an independent native text task", "纯文字.*上游"),
            ("reviewed inputs require native text tasks", "文本.*文件"),
            ("reviewed inputs require excerpts and one name per dependency", "reviewed_inputs.*dependencies.*excerpts"),
            ("reviewed inputs require excerpts and one name per selected dependency",
             "reviewed_inputs.*点名.*无开工条件.*全部.*dependencies.*有开工条件.*部分.*excerpts"),
            (marker, "计划字段"),
        ]
        body = {"project_id": "draft", "nodes": [{"key": marker}]}

        def rejected(raw, code=422):
            def fail(call, **kwargs):
                raise HTTPError(call.full_url, code, "Rejected", {}, BytesIO(raw))

            with patch("urllib.request.urlopen", side_effect=fail) as post, self.assertRaises(RuntimeError) as raised:
                ceo_agent.v2_request("host", "plan", body)
            post.assert_called_once()
            self.assertEqual(json.loads(post.call_args.args[0].data), {"nodes": body["nodes"]})
            message = str(raised.exception)
            self.assertNotIn(marker, message)
            return message

        for detail, help_text in cases:
            with self.subTest(help_text=help_text):
                raw = json.dumps({"detail": detail, "extra": marker}).encode()
                self.assertRegex(rejected(raw), "HTTP 422.*" + help_text)
        for raw in (b"not json " + marker.encode(), b"null", b"\xff"):
            self.assertRegex(rejected(raw), "422.*计划字段")

        for code, detail, help_text in [
            (403, "native root needs text in its declared tools", "根会话.*text"),
            (403, "native worker needs text in role permissions and any explicit tool list",
             "执行者.*text.*charter"),
            (403, "charter exceeds responsibility permissions", "charter.*权限"),
            (409, "one logical coordinating root required", "一个协调根"),
            (403, {"message": marker}, "核对.*权限"),
            (409, marker, "原项目状态"),
            (500, "DAG cycle or unknown dependency", "未确认.*原项目状态"),
        ]:
            with self.subTest(code=code, help_text=help_text):
                raw = json.dumps({"detail": detail, "extra": marker}).encode()
                message = rejected(raw, code)
                self.assertRegex(message, f"HTTP {code}.*{help_text}.*保留草稿.*不扩大授权.*不自动重试")
        self.assertRegex(rejected(b"not json " + marker.encode(), 503), "503.*未确认")

        with patch("urllib.request.urlopen") as post:
            post.return_value.__enter__.return_value.read.return_value = b'{"project_id":"draft"}'
            self.assertEqual(ceo_agent.v2_request("host", "plan", body), {"project_id": "draft"})
            post.assert_called_once()

    def test_plan_reviewer_conflict_explains_the_missing_assignment_once(self):
        raw = json.dumps({"detail": "ambiguous independent reviewer; no automatic creation", "extra": "private-text"}).encode()

        def fail(call, **kwargs):
            raise HTTPError(call.full_url, 409, "Conflict", {}, BytesIO(raw))

        with patch("urllib.request.urlopen", side_effect=fail) as post, self.assertRaises(RuntimeError) as raised:
            ceo_agent.v2_request("host", "plan", {"project_id": "draft"})
        post.assert_called_once()
        self.assertRegex(str(raised.exception), "409.*最近.*工单.*reviewer.*确认")
        self.assertNotIn("private-text", str(raised.exception))

    def test_send_recognizes_only_the_saved_message_for_this_thread(self):
        thread = "10000000-0000-4000-8000-000000000001"
        mid = "20000000-0000-4000-8000-000000000002"
        body = {"session_id": "local", "thread_id": thread, "content": "周日闭馆", "dedupe_key": "req"}
        saved = {"status": "UNCONFIGURED", "message_id": mid, "thread_id": thread, "message": "internal detail"}

        def send(detail, *, code=503, action="send"):
            def fail(call, **kwargs):
                raise HTTPError(call.full_url, code, "Unavailable", {}, BytesIO(detail))
            with patch("urllib.request.urlopen", side_effect=fail) as post:
                result = ceo_agent.v2_request("coordinator", action, body)
                post.assert_called_once()
                self.assertEqual(json.loads(post.call_args.args[0].data), body)
                return result

        receipt = json.dumps({"detail": saved}).encode()
        self.assertEqual(send(receipt), {
            "status": "SAVED_AWAITING_REPLY", "api_status": "UNCONFIGURED",
            "message_id": mid, "thread_id": thread,
        })
        with patch("urllib.request.urlopen") as post:
            answered = {"status": "RESPONDED", "message_id": mid, "content": "已经回复"}
            post.return_value.__enter__.return_value.read.return_value = json.dumps(answered).encode()
            self.assertEqual(ceo_agent.v2_request("coordinator", "send", body), answered)
            post.assert_called_once()
        for change in ({"thread_id": mid}, {"message_id": None}, {"message_id": "bad"},
                       {"status": "PROVIDER_ERROR"}, {"thread_id": None}):
            with self.subTest(change=change), self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                send(json.dumps({"detail": {**saved, **change}}).encode())
        for invalid in (b"not json", b"null", b'{"detail": []}', receipt.replace(b"internal detail", b"\xff")):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                send(invalid)
        with self.assertRaisesRegex(RuntimeError, "HTTP 409"):
            send(receipt, code=409)
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            send(receipt, action="thread")

    def test_scoped_lists_expose_only_their_actual_loopback_details(self):
        project = "10000000-0000-4000-8000-000000000001"
        with patch.dict("os.environ", {"CEO_AGENT_BASE_URL":"http://127.0.0.1:8137"}):
            for name, path in (("decisions","/api/v1/decisions?project_id=" + project),
                               ("artifacts","/api/v1/projects/" + project + "/artifacts")):
                args = [name, "--project-id", project] if name == "decisions" else [name, project]
                def lookup(method, endpoint):
                    return [] if endpoint == path else {"project_id": project}
                with patch.object(ceo_agent, "request", side_effect=lookup) as mocked:
                    result = ceo_agent.execute(ceo_agent.build_parser().parse_args(args))
                self.assertEqual(result["detail_url"], "http://127.0.0.1:8137" + path)
                self.assertEqual(result["authority"], "LOCAL_KERNEL")
                self.assertEqual(result["project_id"], project)
                self.assertEqual(result["items"], [])
                expected = [call("GET", path)]
                if name == "decisions":
                    expected.append(call("GET", "/api/v1/projects/" + project))
                self.assertEqual(mocked.call_args_list, expected)
        with patch.object(ceo_agent, "request", return_value=["existing"]):
            self.assertEqual(ceo_agent.execute(ceo_agent.build_parser().parse_args(["decisions"])), ["existing"])

    def test_old_local_kernel_empty_lists_verify_the_project(self):
        project = "10000000-0000-4000-8000-000000000001"
        for args in (["decisions", "--project-id", project], ["get-handoff", project]):
            with patch.object(ceo_agent, "request", side_effect=[[], RuntimeError("HTTP 404")]):
                with self.assertRaisesRegex(RuntimeError, "404"):
                    ceo_agent.execute(ceo_agent.build_parser().parse_args(args))

    def test_dashboard_launch_uses_fixed_https_and_only_project_id(self):
        project = "10000000-0000-4000-8000-000000000001"
        origin = "https://ceo-dashboard.example.invalid"
        url = f"{origin}/dashboard/#ticket={project}.1893456000.{'a'*32}.{'b'*64}"
        with patch.dict("os.environ", {"CEO_AGENT_DASHBOARD_ORIGIN": origin}), patch("http.client.HTTPSConnection") as connection:
            remote = connection.return_value
            response = remote.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"url": url, "expires_in": 120}).encode()
            result = ceo_agent.execute(ceo_agent.build_parser().parse_args(["open-dashboard", project]))
            self.assertEqual(result["url"], url)
            self.assertEqual(result["authority"], "CLOUD_KERNEL")
            connection.assert_called_once_with("ceo-dashboard.example.invalid", timeout=10)
            method, path = remote.request.call_args.args
            self.assertEqual((method, path), ("POST", "/dashboard/api/launch"))
            self.assertEqual(json.loads(remote.request.call_args.kwargs["body"]), {"project_id": project})
            self.assertEqual(remote.request.call_args.kwargs["headers"], {"Content-Type": "application/json"})
            response.status = 307
            with self.assertRaises(RuntimeError):
                ceo_agent.open_dashboard(project)
            self.assertEqual(remote.request.call_count, 2)
            response.status = 200
            response.read.return_value = json.dumps({"url": url.replace(origin, "https://example.com"), "expires_in": 120}).encode()
            with self.assertRaises(RuntimeError):
                ceo_agent.open_dashboard(project)
            with self.assertRaises(ValueError):
                ceo_agent.open_dashboard(project + "/..")
            self.assertEqual(remote.request.call_count, 3)

    def test_unconfigured_dashboard_does_not_connect(self):
        with patch.dict("os.environ", {"CEO_AGENT_DASHBOARD_ORIGIN": ""}), patch("http.client.HTTPSConnection") as conn:
            with self.assertRaisesRegex(RuntimeError, "disabled"):
                ceo_agent.open_dashboard("10000000-0000-4000-8000-000000000001")
            conn.assert_not_called()

    def test_v2_routine_actions_keep_explicit_http_boundary(self):
        with patch.object(ceo_agent, 'request', return_value={}) as request:
            ceo_agent.v2_request('coordinator', 'triggers', {})
            ceo_agent.v2_request('coordinator', 'trigger-claim', {'trigger_id': 't'})
            ceo_agent.v2_request('coordinator', 'trigger-assess', {'trigger_id': 't', 'outcome': 'SILENT'})
            ceo_agent.v2_request('coordinator', 'schedule-update', {'schedule_id': 's', 'status': 'PAUSED'})
        self.assertEqual(request.call_args_list, [
            call('GET', '/api/v2/coordinator/triggers'),
            call('POST', '/api/v2/coordinator/triggers/claim', {'trigger_id': 't'}),
            call('POST', '/api/v2/coordinator/triggers/t/assessment', {'outcome': 'SILENT'}),
            call('PATCH', '/api/v2/coordinator/schedules/s', {'status': 'PAUSED'}),
        ])

    def test_unknown_coordinator_action_explains_supported_local_workflow_without_request(self):
        with patch.object(ceo_agent, "request") as request:
            with self.assertRaisesRegex(ValueError, r"session.*threads.*thread-read.*send.*respond.*direct_answer"):
                ceo_agent.v2_request("coordinator", "unrecognized-action", {})
        request.assert_not_called()

    def test_unknown_host_action_keeps_its_existing_error(self):
        with patch.object(ceo_agent, "request") as request:
            with self.assertRaisesRegex(ValueError, "^unknown V2 action$"):
                ceo_agent.v2_request("host", "unrecognized-action", {})
        request.assert_not_called()

    def test_feedback_is_local_redacted_and_unreviewed(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", {"CEO_AGENT_PLUGIN_SOURCE": "codex-plugin"}):
                result = ceo_agent.save_feedback(
                    Path(directory), "project-1", "按钮失效；token=fake-value 不应保留"
                )
            saved = Path(result["feedback_path"]).read_text(encoding="utf-8")
            data = json.loads(saved)
            self.assertNotIn("fake-value", saved)
            self.assertIn("[REDACTED]", data["message"])
            self.assertEqual(data["status"], "OPEN")
            self.assertEqual(data["source"], "codex-plugin")
            self.assertEqual(data["review_note"], "未经人工抽验")

    def test_api_must_be_loopback(self):
        with self.assertRaises(ValueError):
            ceo_agent.api_base("http://example.com")

    def test_closure_commands_use_the_real_api_contract(self):
        parser = ceo_agent.build_parser()
        with patch.object(ceo_agent, "request", side_effect=[{}, {}, {}, {}, {}, {}]) as request:
            ceo_agent.execute(parser.parse_args(["tasks", "project-1"]))
            ceo_agent.execute(parser.parse_args(["run-ready", "project-1"]))
            ceo_agent.execute(parser.parse_args(["attempt", "attempt-1"]))
            ceo_agent.execute(parser.parse_args([
                "evidence", "attempt-1", "--artifact-id", "artifact-1", "--statement", "哈希已核验",
            ]))
            ceo_agent.execute(parser.parse_args([
                "review", "attempt-1", "--reviewer-id", "independent-dsh",
                "--evidence-refs", "evidence-1", "--findings", "[]",
            ]))
            ceo_agent.execute(parser.parse_args(["auto-review", "attempt-1"]))
        self.assertEqual(request.call_args_list, [
            call("GET", "/api/v1/projects/project-1/tasks"),
            call("POST", "/api/v1/projects/project-1/attempts:run-ready", {"provider": "fake"}),
            call("GET", "/api/v1/attempts/attempt-1"),
            call("POST", "/api/v1/attempts/attempt-1/evidence", {
                "artifact_id": "artifact-1", "statement": "哈希已核验",
            }),
            call("POST", "/api/v1/attempts/attempt-1/reviews", {
                "reviewer_type": "AGENT_SELF_REVIEW", "reviewer_id": "independent-dsh", "status": "AI_REVIEWED",
                "findings": [{"severity": "info", "message": "未经人工抽验"}],
                "evidence_refs": ["evidence-1"],
            }),
            call("POST", "/api/v1/attempts/attempt-1/reviews/auto"),
        ])


if __name__ == "__main__":
    unittest.main()
