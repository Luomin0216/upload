import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forge.config import GatewayError
from forge.gitcode.transport import git_remote, run_git


class GitTransportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.key = Path(self.tmp.name) / "bot key"
        self.key.write_text("test only, not a real key")
        self.key.chmod(0o600)

    def tearDown(self):
        self.tmp.cleanup()

    @patch("forge.gitcode.transport.subprocess.check_output")
    def test_ssh_uses_explicit_host_verified_key(self, call):
        call.return_value = b"ref"
        with patch.dict(os.environ, {
            "GITCODE_GIT_PROTOCOL": "ssh",
            "GITCODE_SSH_KEY": str(self.key),
            "GITCODE_TOKEN": "test-pat",
            "GIT_SSH_COMMAND": "wrong",
            "GIT_CONFIG_COUNT": "1",
        }):
            url = git_remote("owner/repo")
            self.assertEqual(url, "git@gitcode.com:owner/repo.git")
            self.assertEqual(run_git(".", "ls-remote", url, auth=True), b"ref")
        e = call.call_args.kwargs["env"]
        self.assertIn("StrictHostKeyChecking=yes", e["GIT_SSH_COMMAND"])
        self.assertIn("IdentitiesOnly=yes", e["GIT_SSH_COMMAND"])
        self.assertIn("BatchMode=yes", e["GIT_SSH_COMMAND"])
        self.assertIn(str(self.key), e["GIT_SSH_COMMAND"])
        self.assertNotIn("GIT_CONFIG_COUNT", e)
        self.assertNotIn("test-pat", e["GIT_SSH_COMMAND"])
        self.assertEqual(call.call_args.kwargs["stderr"], subprocess.PIPE)

    @patch("forge.gitcode.transport.subprocess.check_output")
    def test_ssh_rejects_publicly_readable_private_key(self, call):
        self.key.chmod(0o644)
        with patch.dict(os.environ, {"GITCODE_GIT_PROTOCOL": "ssh", "GITCODE_SSH_KEY": str(self.key)}):
            with self.assertRaisesRegex(GatewayError, "permissions"):
                run_git(".", "clone", "git@gitcode.com:owner/repo.git", auth=True)
        call.assert_not_called()

    @patch("forge.gitcode.transport.subprocess.check_output")
    def test_https_stays_default_and_418_is_safe(self, call):
        call.side_effect = subprocess.CalledProcessError(
            128, ["git"], stderr=b"fatal: URL returned error: 418 secret-token")
        with patch.dict(os.environ, {"GITCODE_GIT_PROTOCOL": "https", "GITCODE_TOKEN": "secret-token", "GITCODE_GIT_USER": "bot"}):
            self.assertEqual(git_remote("owner/repo"), "https://gitcode.com/owner/repo.git")
            with self.assertRaisesRegex(GatewayError, "Git clone \\(https\\) failed: HTTP 418") as caught:
                run_git(".", "clone", git_remote("owner/repo"), auth=True)
        self.assertNotIn("secret-token", str(caught.exception))

    @patch("forge.gitcode.transport.subprocess.check_output")
    def test_host_key_failure_is_distinguished(self, call):
        call.side_effect = subprocess.CalledProcessError(128, ["git"], stderr=b"Host key verification failed.")
        with patch.dict(os.environ, {"GITCODE_GIT_PROTOCOL": "ssh", "GITCODE_SSH_KEY": str(self.key)}):
            with self.assertRaisesRegex(GatewayError, "SSH host identity verification failed"):
                run_git(".", "clone", git_remote("owner/repo"), auth=True)


if __name__ == "__main__":
    unittest.main()
