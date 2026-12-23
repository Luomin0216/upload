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
