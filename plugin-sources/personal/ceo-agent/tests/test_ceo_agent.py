import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "ceo_agent.py"
SPEC = importlib.util.spec_from_file_location("ceo_agent_plugin", SCRIPT)
ceo_agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ceo_agent)


class CeoAgentPluginTest(unittest.TestCase):
    def test_project_home_defaults_to_checkout(self):
        with patch.dict(os.environ, {"CEO_AGENT_HOME": ""}):
            self.assertEqual(ceo_agent.project_home(), SCRIPT.resolve().parents[4])

    def test_feedback_is_local_redacted_and_unreviewed(self):
        with tempfile.TemporaryDirectory() as directory:
            result = ceo_agent.save_feedback(
                Path(directory), "project-1", "按钮失效；token=fake-value 不应保留"
            )
            saved = Path(result["feedback_path"]).read_text(encoding="utf-8")
            data = json.loads(saved)
            self.assertNotIn("fake-value", saved)
            self.assertIn("[REDACTED]", data["message"])
            self.assertEqual(data["status"], "OPEN")
            self.assertEqual(data["review_note"], "未经人工抽验")

    def test_api_must_be_loopback(self):
        with self.assertRaises(ValueError):
            ceo_agent.api_base("http://example.com")


if __name__ == "__main__":
    unittest.main()
