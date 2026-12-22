"""Run the validation tool's contract inside the same harness used by the gateway."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def test_validation_tool_in_pinned_harness(tmp_path):
    python = ROOT / ".tools/deerflow-ec3f3d4/backend/.venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH") if key in os.environ}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path),
               PYTHON_DOTENV_DISABLED="1")
    subprocess.run([str(python), "-B", str(Path(__file__).resolve())], cwd=ROOT, env=env, check=True)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from deerflow.config.tool_config import ToolConfig, ToolGroupConfig
    from deerflow.reflection import resolve_variable
    from langchain_core.tools import BaseTool, ToolException
    from pydantic import ValidationError

    class ValidationToolCases(unittest.TestCase):
        def setUp(self):
            directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
            self.home = directory / "home"
            self.home.mkdir()
            self.fixture = self.home / "validation-record-7.txt"
            self.enterContext(patch.dict(os.environ, {"DEER_FLOW_HOME": str(self.home)}))
            group = ToolGroupConfig(name="validation")
            config = ToolConfig(name="lookup_synthetic_record", group=group.name,
                                use="adapters.executors.deerflow.validation_tool:lookup_synthetic_record")
            self.tool = resolve_variable(config.use, BaseTool)
            self.assertEqual(self.tool.name, config.name)

        def test_public_marker_returned_through_registered_tool(self):
            published = self.tool.tool_call_schema.model_json_schema()
            self.assertEqual(set(published["properties"]), {"record_id"})
            self.assertEqual(published["properties"]["record_id"]["type"], "integer")
            for ending in (b"", b"\n", b"\r\n"):
                with self.subTest(ending=ending):
                    self.fixture.write_bytes(b"DF_SAMPLE_12793" + ending)
                    self.assertEqual(self.tool.invoke({"record_id": 7}), "DF_SAMPLE_12793")

        def test_unknown_id_missing_configuration_and_extra_arguments(self):
            with self.assertRaisesRegex(ToolException, r"^Unknown synthetic record\.$"):
                self.tool.invoke({"record_id": 8})
            for invalid in (True, "7", 7.0):
                with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                    self.tool.invoke({"record_id": invalid})
            with self.assertRaises(ValidationError):
                self.tool.invoke({"record_id": 7, "path": "alternate"})
            with self.assertRaisesRegex(ToolException, r"^Synthetic record unavailable\.$"):
                self.tool.invoke({"record_id": 7})
            del os.environ["DEER_FLOW_HOME"]
            with self.assertRaisesRegex(ToolException, r"^Synthetic record unavailable\.$"):
                self.tool.invoke({"record_id": 7})

        def test_rejects_unexpected_contents_without_echo(self):
            for malformed in (b"", b"df_sample_2", b"DF_SAMPLE_123\nsecond", b"DF_SAMPLE_0\x00", b"DF_SAMPLE_\xff"):
                with self.subTest(malformed=malformed):
                    self.fixture.write_bytes(malformed)
                    with self.assertRaisesRegex(ToolException, r"^Synthetic record unavailable\.$"):
                        self.tool.invoke({"record_id": 7})

        def test_rejects_link_to_another_file(self):
            elsewhere = self.home.parent / "different-fixture"
            elsewhere.write_bytes(b"DF_SAMPLE_810")
            os.link(elsewhere, self.fixture)
            with self.assertRaisesRegex(ToolException, r"^Synthetic record unavailable\.$"):
                self.tool.invoke({"record_id": 7})

    unittest.main(verbosity=2)
