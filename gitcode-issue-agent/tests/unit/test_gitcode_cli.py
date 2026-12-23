import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forge.gitcode.client import GitCode
from forge.storage import DB


class GitCodeCLITest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "state.db")
        self.env = patch.dict(os.environ, {
            "GITCODE_TOKEN": "test-secret",
            "GC_TOKEN": "wrong-account",
            "LLM_API_KEY": "must-not-be-forwarded",
            "BASE_BRANCH": "main",
        })
        self.env.start()
        self.cli = GitCode(self.db, False)
        self.p = "owner/repo"
        self.binary = patch.object(self.cli, "executable", return_value="/trusted/gitcode")
        self.binary.start()

    def tearDown(self):
        self.binary.stop()
        self.env.stop()
        self.tmp.cleanup()

    @staticmethod
    def completed(value):
        return subprocess.CompletedProcess([], 0, json.dumps(value).encode(), b"")

    @patch("forge.gitcode.client.subprocess.run")
    def test_reads_use_cli_with_isolated_token(self, run):
        run.side_effect = [
            self.completed({"login": "bot"}),
            self.completed({"full_name": self.p}),
            self.completed({"title": "question", "state": "open", "user": {"login": "human"}}),
            self.completed([{"body": "context"}]),
            self.completed({"state": "merged"}),
        ]
        self.assertEqual(self.cli.whoami()["login"], "bot")
        self.assertEqual(self.cli.repo_info(self.p)["full_name"], self.p)
        self.assertEqual(self.cli.issue(self.p, "2")["title"], "question")
        self.assertEqual(self.cli.comments(self.p, "2")[0]["body"], "context")
        self.assertTrue(self.cli.merged(self.p, "3"))
        for call in run.call_args_list:
            cmd = call.args[0]
            opts = call.kwargs
            self.assertEqual(cmd[:4], ["/trusted/gitcode", "--no-interactive", "--no-update-check", "api"])
            self.assertEqual(opts["env"]["GC_TOKEN"], "test-secret")
            self.assertEqual(opts["env"]["GITCODE_TOKEN"], "test-secret")
            self.assertNotIn("LLM_API_KEY", opts["env"])
            self.assertNotIn("test-secret", " ".join(cmd))
            self.assertEqual(opts["env"]["HOME"], opts["cwd"])
        self.assertIn("repos/owner/repo/issues/2/comments?per_page=40&order=desc", run.call_args_list[3].args[0])

    @patch("forge.gitcode.client.subprocess.run")
    def test_write_comment_uses_stdin(self, run):
        run.return_value = self.completed({"id": "5", "body": "中文"})
        body = '中文\n$(not-a-command) --web'
        self.cli.comment(self.p, "2", body)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[3:], ["issue", "comment", "2", "-R", self.p, "--body-file", "-", "--json"])
        self.assertEqual(run.call_args.kwargs["input"], body.encode("utf-8"))
        self.assertEqual(self.db.status()["outbox"][0]["body"], body)

    @patch("forge.gitcode.client.subprocess.run")
    def test_pr_preserves_draft_issue_association(self, run):
        run.return_value = self.completed({"number": 8})
        self.assertEqual(self.cli.create_pr(self.p, "2", "ai/issue-2", "修复")["number"], 8)
        self.assertEqual(run.call_args.args[0][3:], ["api", "repos/owner/repo/pulls", "--method", "POST", "--header", "Content-Type: application/json", "--input", "-"])
        body = json.loads(run.call_args.kwargs["input"])
        self.assertTrue(body["draft"])
        self.assertTrue(body["close_related_issue"])
        self.assertEqual(body["inner_issue_nums"], "2")
        self.assertEqual(body["base"], "main")

    @patch("forge.gitcode.client.subprocess.run")
    def test_403_does_not_leak_token_or_retry_write(self, run):
        run.return_value = subprocess.CompletedProcess([], 4, b"", b"HTTP 403 Forbidden, token test-secret")
        with self.assertRaisesRegex(RuntimeError, "HTTP 403") as ctx:
            self.cli.comment(self.p, "2", "body")
        self.assertNotIn("test-secret", str(ctx.exception))
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.db.status()["outbox"], [])

    @patch("forge.gitcode.client.subprocess.run")
    def test_rejects_invalid_project_or_issue(self, run):
        with self.assertRaises(ValueError):
            self.cli.issue("https://example.com/owner/repo", "1")
        with self.assertRaises(ValueError):
            self.cli.comment(self.p, "--web", "body")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
