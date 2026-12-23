import os, tempfile, unittest, uuid, json
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import DB, GitCode, AgentRunner, Workflow, sha, GatewayError
from workbench import install, private_task


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p="demo/agent"
        cfg=patch.dict(os.environ,dict(PROJECT=self.p,BOT_LOGIN="bot",MODE="mock",
            AUTH_MODE="allowlist",APPROVER_USERS="alice",TRIGGER_USERS="bob",
            WORKBENCH_LOGIN="alice",WORKBENCH_KEY_SHA256=sha("example")))
        cfg.start()
        self.addCleanup(cfg.stop)
        self.db=DB(Path(tmp.name)/"demo.db")
        self.flow=Workflow(self.db,GitCode(self.db,True),AgentRunner(True))
        app=FastAPI()
        install(app,self.db,self.flow,True)
        self.client=TestClient(app,base_url="http://localhost",headers={"Authorization":"Bearer example"})

    def send(self,action="ask",task="",text="问题",**kwargs):
        return self.client.post("/workbench/api/actions",json=dict(task=task,action=action,text=text,
            nonce=kwargs.pop("nonce",uuid.uuid4().hex),**kwargs))

    def run_next(self):
        row=self.db.claim()
        e=json.loads(row["payload"])
        if e["kind"]=="workspace":
            private_task(self.db,self.flow,e)
        else:
            self.flow.process(e)
        self.db.finish(row["id"])

    def test_login_and_proxy(self):
        url="/workbench/api/state"
        self.assertEqual(self.client.get(url,headers={"Authorization":"Bearer wrong"}).status_code,401)
        self.assertEqual(self.client.get(url,headers={"X-Forwarded-For":"1.2.3.4"}).status_code,403)
        self.assertEqual(self.client.get(url,headers={"Host":"evil.example"}).status_code,403)
        self.assertEqual(self.client.get("/workbench").status_code,200)
        self.assertEqual(self.client.get("/workbench/ui/work.js").status_code,200)
        self.assertEqual(self.client.get("/workbench/ui/core.py").status_code,404)

    def test_private_task(self):
        n=uuid.uuid4().hex
        i=self.send(nonce=n).json()["task"]
        self.assertEqual(self.send(nonce=n).json()["task"],i)
        self.assertEqual(self.send(task=i).status_code,409)
        self.run_next()
        self.assertEqual(self.send(task=i).status_code,202)
        self.run_next()
        self.assertEqual(self.db.status()["outbox"],[])
        self.assertEqual(len(self.client.get("/workbench/api/tasks/"+i).json()["messages"]),4)
        self.assertEqual(self.send("plan",i).status_code,400)
        self.assertEqual(self.client.get("/workbench/api/state").json()["tasks"][0]["state"],"answered")

    def test_approve(self):
        self.assertEqual(self.send("plan","2").status_code,202)
        self.run_next()
        plan=self.db.job(self.p,"2")["plan_id"]
        self.assertEqual(self.send("approve","2",plan="stale").status_code,409)
        self.assertEqual(self.send("ask","2",text="/fix "+plan).status_code,400)
        self.assertEqual(self.send("approve","2",plan=plan).status_code,202)
        self.run_next()
        self.assertEqual(self.db.job(self.p,"2")["state"],"waiting_merge")
        self.flow.process(dict(kind="merged",project=self.p,pr="128"))
        self.assertEqual(self.client.get("/workbench/api/state").json()["tasks"][0]["state"],"done")

    def test_identity(self):
        self.assertEqual(self.send(actor="bob").status_code,422)
        with patch.dict(os.environ,{"APPROVER_USERS":""}):
            self.assertEqual(self.send().status_code,403)
        with patch.object(self.flow,"actor_decision",side_effect=GatewayError("denied")):
            self.assertEqual(self.send().status_code,503)

    def test_hook_to_workbench(self):
        self.flow.process(dict(project=self.p,actor="bob",kind="open",issue="2",labels=["bug"]))
        self.assertEqual(self.client.get("/workbench/api/state").json()["tasks"][0]["state"],"needs_info")
        self.assertEqual(self.send("ask","2").status_code,202)
        self.run_next()
        self.assertTrue(self.client.get("/workbench/api/tasks/2").json()["plan_id"])

    def test_issue_language(self):
        from workbench import issue_reference
        for text in ("重新分析编号#13的Issue","Issue 13","issue编号：13","＃13","第13号Issue",
                     "demo/agent#13","https://gitcode.com/demo/agent/issues/13#note_7"):
            self.assertEqual(issue_reference(text,self.p),"13",text)
        for text in ("测试 Python 3.13","PR #13","MR #13","项目结构"):
            self.assertIsNone(issue_reference(text,self.p))
        for text in ("#12 #13","https://gitcode.com/other/agent/issues/13","other/agent#13"):
            self.assertEqual(self.send(text=text).status_code,400)
        self.assertIsNone(self.db.claim())

    def test_private_reference_refresh(self):
        self.db.save(self.p,"13",state="waiting_approval",mode="plan",plan_id="unchanged")
        with patch.object(self.flow.api,"issue",return_value=dict(title="缺陷",body="原文",state="open")) as issue, \
             patch.object(self.flow.api,"comments",side_effect=[[],[{"user":{"login":"bob"},"body":"最新回复"}],[]]) as comments, \
             patch.object(self.flow.runner,"execute",wraps=self.flow.runner.execute) as execute:
            task=self.send(text="重新分析编号#13的Issue").json()["task"]
            self.run_next()
            issue.assert_called_once_with(self.p,"13")
            self.assertEqual(execute.call_args.args[2]["body"],"原文")
            self.send(task=task,text="有没有新的回复？")
            self.run_next()
            comments.assert_called_with(self.p,"13")
            self.assertEqual(execute.call_args.args[2]["comments"][0]["body"],"最新回复")
            self.send(task=task,text="改看 Issue 14")
            self.run_next()
            issue.assert_called_with(self.p,"14")
            self.assertEqual(execute.call_args.args[1],"consult")
            self.assertEqual(self.db.job(self.p,"13")["plan_id"],"unchanged")
            self.assertEqual(self.db.status()["outbox"],[])

    def test_private_reference_unavailable(self):
        with patch.object(self.flow.api,"issue",side_effect=GatewayError("private",404)),patch.object(self.flow.runner,"execute") as run:
            task=self.send(text="看一下#13").json()["task"]
            self.run_next()
            run.assert_not_called()
            detail=self.client.get("/workbench/api/tasks/"+task).json()
            self.assertIn("未能完整读取",detail["messages"][-1]["body"])

    def test_skill_persistence(self):
        import installed_skills
        from skill_profiles import snapshot_profile
        raw=Path("examples/issue-brief/SKILL.md").read_text()
        with patch.object(installed_skills,"download",return_value=raw) as download:
            preview=self.send("skill_preview",text="https://github.com/org/repo/tree/main/example").json()
            self.assertFalse(installed_skills.active(self.db,self.p,"alice"))
            download.return_value="changed"
            self.assertEqual(self.send("skill_install",text=preview["token"]).status_code,202)
            self.assertEqual(download.call_count,1)
            self.assertEqual(self.send("skill_install",text=preview["token"]).status_code,409)
        db=DB(self.db.path)
        installed_skills.setup(db)
        extras=installed_skills.active(db,self.p,"alice")
        self.assertEqual(extras,[("issue-brief",preview["content"].encode())])
        self.assertFalse(installed_skills.active(db,self.p,"bob"))
        self.assertFalse(installed_skills.active(db,"demo/other","alice"))
        with tempfile.TemporaryDirectory() as tmp:
            manifest=snapshot_profile("consult",Path(tmp)/"skills",extras=extras)
            self.assertIn("issue-brief",manifest["names"])
            self.assertNotIn("issue-brief",snapshot_profile("fix",Path(tmp)/"other")["names"])
        with patch.object(self.flow.runner,"execute",wraps=self.flow.runner.execute) as run:
            self.send(text="新会话")
            self.run_next()
            self.assertEqual(run.call_args.kwargs["private_skills"],extras)
        for op,enabled in (("disable",False),("enable",True),("remove",False)):
            self.assertEqual(self.send("skill_"+op,text="issue-brief").status_code,202)
            self.assertEqual(bool(installed_skills.active(db,self.p,"alice")),enabled)

    def test_skill_security(self):
        import installed_skills
        with patch.object(installed_skills,"download") as get:
            with patch.dict(os.environ,{"APPROVER_USERS":"","TRIGGER_USERS":"alice"}):
                self.assertEqual(self.send("skill_preview",text="https://github.com/x/y").status_code,403)
            get.assert_not_called()
        for url in ("http://localhost/","https://github.com@localhost/test","https://github.com/x/y/tree/../main",
                    "https://raw.githubusercontent.com/x/y/main/run.py","https://github.com/x/y?key=secret"):
            self.assertEqual(self.send("skill_preview",text=url).status_code,400)
        for name,body in (("issue-answer","override"),("bad","!`cmd`"),("../escape","unsafe")):
            with patch.object(installed_skills,"download",return_value=f"---\nname: {name}\ndescription: demo\n---\n{body}"):
                self.assertIn(self.send("skill_preview",text="https://github.com/x/y").status_code,[400,409])
        self.assertEqual(self.send("skill_install",text="unknown").status_code,409)
        self.assertIsNone(self.db.claim())

    def test_skill_sources(self):
        from installed_skills import source_url
        raw="https://raw.githubusercontent.com/org/repo/main/example/SKILL.md"
        for link in (raw,"https://github.com/org/repo/tree/main/example/",
                     "https://github.com/org/repo/blob/main/example/SKILL.md"):
            self.assertEqual(source_url(link),raw)

    def test_private_to_repair_and_hook(self):
        private=self.send(text="私密讨论 #13").json()["task"]
        self.run_next()
        self.assertEqual(self.client.get("/workbench/api/tasks/"+private).json()["reference"],"13")
        self.assertEqual(self.send("repair_preview","13").json()["issue"],"13")
        self.assertEqual(self.db.status()["outbox"],[])
        nonce=uuid.uuid4().hex
        for _ in range(2):
            self.assertEqual(self.send("plan","13",text="公开验收条件",publish=True,nonce=nonce).status_code,202)
        self.run_next()
        self.assertIsNone(self.db.claim())
        out=self.db.status()["outbox"]
        self.assertEqual(len(out),2)
        self.assertIn("公开验收条件",out[0]["body"])
        self.assertNotIn("私密讨论",str(out))
        self.flow.process(dict(project=self.p,actor="bot",kind="note",issue="13",text=out[0]["body"]))
        self.assertEqual(len(self.db.status()["outbox"]),2)
        self.flow.process(dict(project=self.p,actor="bob",kind="note",issue="13",text="@bot 调整范围"))
        plan=self.db.job(self.p,"13")["plan_id"]
        self.send("approve","13",plan=plan)
        self.run_next()
        self.assertIn(plan,self.db.status()["outbox"][-2]["body"])
        self.assertEqual(self.db.job(self.p,"13")["state"],"waiting_merge")
        self.flow.process(dict(kind="merged",project=self.p,pr="128"))
        self.assertEqual(self.db.job(self.p,"13")["state"],"done")

    def test_sync_controls(self):
        self.assertEqual(self.send("ask",text="private",publish=True).status_code,400)
        with patch.object(self.flow.api,"issue",return_value={"title":"closed","state":"closed"}):
            self.assertEqual(self.send("repair_preview","13").status_code,409)
        self.send("plan","13",text="不公开原文")
        self.run_next()
        self.assertEqual(len(self.db.status()["outbox"]),1)
        self.assertNotIn("不公开原文",str(self.db.status()["outbox"]))
