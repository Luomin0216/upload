import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from forge.agent.executor import AgentRunner
from forge.config import GatewayError
from forge.gitcode.client import GitCode
from forge.gitcode.broker import Reader,broker,route
from forge.gitcode.gitcode_read import query


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.api=GitCode(None,False)
        self.api.call=Mock(return_value=[{"number":13,"title":"sample","secret":"never"}])
        self.report=Mock()
        self.reader=Reader(self.api,"demo/agent","main",lambda:True,self.report)

    def test_paths(self):
        for cmd,expected in (("issues open 2","issues"),("comments 2","issues/2/comments"),
                             ("related 13","issues/13/pull_requests"),("prs","pulls"),
                             ("files 3","pulls/3/files"),("commits","commits")):
            self.assertNotIn("error",self.reader(cmd.split()))
            self.assertEqual(self.api.call.call_args.args,("GET","/repos/demo/agent/"+expected))
        self.assertEqual(self.api.call.call_args.kwargs["params"]["sha"],"main")
        self.api.call.return_value={"title":"title","body":"text"}
        for cmd in ("issue 13","pr 14"):
            self.assertEqual(self.reader(cmd.split())["items"][0]["content"],"text")

    def test_reject(self):
        for cmd in ("issue ../user","issue 1?x=2","merge 1","pr 3 extra","issues open -1","files 1 100","issues --help","commits --repo"):
            self.assertIn("error",self.reader(cmd.split()))
        self.reader.check=lambda:False
        self.assertIn("error",self.reader(["issues"]))
        self.api.call.assert_not_called()

    def test_budget_and_errors(self):
        self.api.call.side_effect=GatewayError("never print token",403)
        for _ in range(10):
            self.assertEqual(self.reader(["commits"])["error"],"读取失败 HTTP 403")
        self.assertIn("用完",self.reader(["issues"])["error"])
        self.assertEqual(self.api.call.call_count,10)

    def test_pipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            with broker(tmp,self.reader) as folder:
                raw=subprocess.check_output([sys.executable,str(folder/"read.py"),"issues"])
                self.assertNotIn(b"secret",raw)
                self.assertEqual(json.loads(raw)["items"][0]["number"],"13")
                self.api.call.return_value=[{"filename":"test.py","patch":{"diff":"+foo"}}]
                self.assertEqual(query(["files","1"],folder/"request.fifo")["items"][0]["content"],"+foo")
            self.assertFalse((folder/"request.fifo").exists())

    @patch("forge.agent.executor.run_git",side_effect=[b"",b"abc",b"archive"])
    def test_runner_mount(self,git):
        def container(cmd,name):
            mount=next(s for s in cmd if "dst=/opt/forge," in s)
            self.assertTrue(mount.endswith(",readonly"))
            folder=Path(mount.split("src=")[1].split(",")[0])
            self.assertIn("gitcode_read_tools",json.loads((folder.parent/"request.json").read_text()))
            self.assertTrue(query(["issues"],folder/"request.fifo")["items"])
            return b'ISSUE_AGENT_RESULT={"outcome":"answer","reply":"ok"}'
        with patch("forge.agent.executor.run_agent_container",side_effect=container),patch.dict("os.environ",{"SKILLS_ENABLED":"0"}):
            result=AgentRunner(False).execute("demo/agent","consult",{},issue="w-123",reader=self.reader)
            self.assertEqual(result["reply"],"ok")
