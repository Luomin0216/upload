import hashlib,hmac,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from forge.agent.executor import AgentRunner
from forge.gitcode.client import GitCode
from forge.issues.events import normalize, signature_valid
from forge.issues.workflow import Workflow, parse_bot_command
from forge.storage import DB

class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.patcher=patch.dict(os.environ,{"PROJECT":"demo/issue-agent","BOT_LOGIN":"ai-bot","TRIGGER_USERS":"alice,bob","APPROVER_USERS":"alice"})
        self.patcher.start()
        self.db=DB(Path(self.tmp.name)/"state.db")
        self.workflow=Workflow(self.db,GitCode(self.db,True),AgentRunner(True))
        self.p="demo/issue-agent"
    def tearDown(self):
        self.patcher.stop(); self.tmp.cleanup()
    def send(self,kind,i="2",actor="alice",**kwargs):
        self.workflow.process({"kind":kind,"project":self.p,"issue":i,"actor":actor,**kwargs})
    def test_consult(self):
        self.send("open","1",labels=[])
        self.assertEqual(self.db.job(self.p,"1")["state"],"answered")
        self.send("note","1",text="@ai-bot 请继续")
        self.assertEqual(len(self.db.status()["outbox"]),2)
    def test_gitcode_markdown_mention(self):
        with patch.dict(os.environ, {"BOT_LOGIN":"HeiBaiHui-AI-Bot"}):
            self.send("open","6",labels=[])
            with self.assertLogs("uvicorn.error", level="INFO") as logs:
                self.send("note","6",text="[@HeiBaiHui-AI-Bot](https://gitcode.com/HeiBaiHui-AI-Bot) 请重新分析这个问题。")
            self.assertEqual(len(self.db.status()["outbox"]),2)
            self.assertTrue(any("phase=comment_written" in line for line in logs.output))
            self.assertFalse(any("请重新分析这个问题" in line for line in logs.output))
    def test_mention_parser_boundaries(self):
        for mention in ("@ai-bot", "[@ai-bot](https://gitcode.com/ai-bot)"):
            self.assertEqual(parse_bot_command(mention+" /fix abc", "ai-bot"), "/fix abc")
            self.assertEqual(parse_bot_command(mention, "ai-bot"), "")
        for text in ("@ai-bot-other hello", "[@ai-bot](https://gitcode.com/other) /fix abc",
                     "[@ai-bot](https://example.com/ai-bot) /fix abc", "hello @ai-bot",
                     "[@ai-bot](https://gitcode.com/ai-bot)abc"):
            self.assertIsNone(parse_bot_command(text, "ai-bot"))
    def test_skip_logged(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            self.send("note","6",text="普通评论，不应触发")
        self.assertTrue(any("reason=missing_bot_mention" in line for line in logs.output))
        self.assertFalse(any("普通评论" in line for line in logs.output))
        self.assertEqual(len(self.db.status()["outbox"]),0)
    def test_fix(self):
        self.send("open",labels=["bug"])
        self.assertEqual(self.db.job(self.p,"2")["state"],"needs_info")
        self.send("note",text="@ai-bot 补充复现信息")
        j=self.db.job(self.p,"2"); self.assertEqual(j["state"],"waiting_approval")
        self.send("note",actor="bob",text="@ai-bot /fix "+j["plan_id"])
        self.assertEqual(self.db.job(self.p,"2")["state"],"waiting_approval")
        self.send("note",text="@ai-bot /fix wrong")
        self.assertEqual(self.db.job(self.p,"2")["state"],"waiting_approval")
        self.send("note",text="[@ai-bot](https://gitcode.com/ai-bot) /fix "+j["plan_id"])
        self.assertEqual(self.db.job(self.p,"2")["state"],"waiting_merge")
        self.send("merged",pr="128")
        self.assertEqual(self.db.job(self.p,"2")["state"],"done")
        n=len(self.db.status()["outbox"]); self.send("merged",pr="128")
        self.assertEqual(len(self.db.status()["outbox"]),n)
    def test_bot_and_untrusted_actor(self):
        self.send("open",actor="ai-bot",labels=["bug"])
        self.send("open",actor="mallory",labels=["bug"])
        self.assertIsNone(self.db.job(self.p,"2"))
    def test_queue_and_signature(self):
        raw=b'{}'; s="example"
        sig="sha256="+hmac.new(s.encode(),raw,hashlib.sha256).hexdigest()
        self.assertTrue(signature_valid(raw,{"x-gitcode-signature-256":sig},s))
        self.assertFalse(signature_valid(b'{x}',{"x-gitcode-signature-256":sig},s))
        self.assertEqual(self.db.enqueue("x",{"a":1}),1)
        self.assertEqual(self.db.enqueue("x",{"a":1}),0)
        self.assertEqual(self.db.claim()["id"],"x")
        self.db.finish("x")
        self.assertIsNone(self.db.claim())
    def test_note_iid(self):
        e=normalize({"object_kind":"note","project":{"path_with_namespace":self.p},"user":{"username":"alice"},"object_attributes":{"id":8,"noteable_type":"Issue","note":"@ai-bot hi","noteable_id":800},"issue":{"iid":2}})
        self.assertEqual(e["issue"],"2")

if __name__=="__main__": unittest.main()
