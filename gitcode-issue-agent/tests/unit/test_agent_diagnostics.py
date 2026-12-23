import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forge.agent.container import run_agent_container
from forge.config import GatewayError


class AgentDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.env = patch.dict(os.environ, {
            "DATA_DIR": self.root.name,
            "LLM_API_KEY": "private-model-key",
            "GITCODE_TOKEN": "private-pat",
            "WEBHOOK_SECRET": "private-hook",
            "AGENT_TIMEOUT": "30",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.name = "issue-agent-0123456789ab"
        self.log = Path(self.root.name) / "diagnostics" / (self.name + ".log")

    @patch("forge.agent.container.subprocess.run")
    def test_failure_is_private_and_redacted(self, run):
        run.side_effect = [
            subprocess.CompletedProcess([], 1, b"Traceback private-model-key private-pat private-hook"),
            subprocess.CompletedProcess([], 0, b""),
        ]
        with self.assertRaisesRegex(GatewayError, "exited 1") as exc:
            run_agent_container(["docker", "run"], self.name)
        content = self.log.read_text()
        self.assertIn("Traceback", content)
        for secret in ("private-model-key", "private-pat", "private-hook"):
            self.assertNotIn(secret, content)
            self.assertNotIn(secret, str(exc.exception))
        self.assertNotIn("Traceback", str(exc.exception))
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.log.parent.stat().st_mode), 0o700)
        self.assertEqual(run.call_args.args[0], ["docker", "rm", "-f", self.name])

    @patch("forge.agent.container.subprocess.run")
    def test_timeout_preserves_partial_log(self, run):
        run.side_effect = [
            subprocess.TimeoutExpired(["docker"], 30, output=b"partial"),
            subprocess.CompletedProcess([], 0, b""),
        ]
        with self.assertRaisesRegex(GatewayError, "timed out after 30s"):
            run_agent_container(["docker", "run"], self.name)
        self.assertEqual(self.log.read_bytes(), b"partial")
        self.assertEqual(run.call_args.args[0], ["docker", "rm", "-f", self.name])

    @patch("forge.agent.container.subprocess.run")
    def test_success_returns_output_without_log(self, run):
        raw = b'ISSUE_AGENT_RESULT={"outcome":"answer"}'
        run.side_effect = [
            subprocess.CompletedProcess([], 0, raw),
            subprocess.CompletedProcess([], 0, b""),
        ]
        self.assertEqual(run_agent_container(["docker", "run"], self.name), raw)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
