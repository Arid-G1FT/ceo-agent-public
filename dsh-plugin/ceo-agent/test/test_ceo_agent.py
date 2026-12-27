import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "ceo_agent.py"
SPEC = importlib.util.spec_from_file_location("ceo_agent_plugin", SCRIPT)
ceo_agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ceo_agent)


class CeoAgentPluginTest(unittest.TestCase):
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
