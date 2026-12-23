import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from forge.agent.executor import AgentRunner
from forge.config import GatewayError
from forge.gitcode.client import GitCode
from forge.issues.workflow import Workflow
from forge.storage import DB
from forge.gitcode.permissions import membership_confirmed, project_role, role_allows, PermissionResponseError


class PermissionMappingTest(unittest.TestCase):
    def test_member_status(self):
        for value in ({}, True, {"message":"204 No Content"}, {"login":"alice"}):
            self.assertTrue(membership_confirmed(value,"alice"))
        for value in (False, {"message":"404 Not Found"}):
            self.assertFalse(membership_confirmed(value,"alice"))
        with self.assertRaises(PermissionResponseError):
            membership_confirmed({"message":"unknown"},"alice")
        with self.assertRaises(PermissionResponseError):
            membership_confirmed({"login":"other"},"alice")

    def test_legacy_roles(self):
        for permission, role in (("pull","participant"),("push","developer"),("admin","maintainer")):
            self.assertEqual(project_role({"login":"alice","permission":permission},"alice"),role)

    def test_explicit_roles_and_conflicts(self):
        for role,cn in (("browser","浏览者"),("participant","参与者"),("developer","开发者"),
                        ("maintainer","维护者"),("administrator","管理员")):
            self.assertEqual(project_role({"login":"alice","role_name_cn":cn},"alice"),role)
        self.assertEqual(project_role({"username":"alice","role_name":"maintainer","permission":"pull"},"alice"),"participant")
        self.assertEqual(project_role({"username":"alice","role_name_cn":"浏览者","permission":"pull"},"alice"),"browser")
        self.assertTrue(role_allows("maintainer","fix"))
        self.assertFalse(role_allows("developer","fix"))
        self.assertFalse(role_allows("unknown","consult"))

    def test_unknown_custom_inactive(self):
        self.assertEqual(project_role({"login":"alice","role_name":"custom","permission":"admin"},"alice"),"unknown")
        self.assertEqual(project_role({"login":"alice","permission":"admin","state":"pending"},"alice"),"non_member")
        with self.assertRaises(PermissionResponseError):
            project_role({"login":"other","permission":"admin"},"alice")
        with self.assertRaises(PermissionResponseError):
            project_role({"login":"alice","username":"other","permission":"admin"},"alice")
        self.assertEqual(project_role(None,"alice"),"non_member")

    def test_cli_exact_endpoints(self):
        api=GitCode(None,False)
        p="/repos/demo/issue-agent/collaborators/alice"
        with patch.object(api,"call",side_effect=[{},{"login":"alice","permission":"admin"}]) as get:
            self.assertEqual(api.member_permission("demo/issue-agent","alice")["permission"],"admin")
            self.assertEqual(get.call_args_list,[call("GET",p),call("GET",p+"/permission")])

    def test_nonmember_and_query_error(self):
        api=GitCode(None,False)
        for effect in ([GatewayError("not found",404)], [{"message":"404 Not Found"}]):
            with patch.object(api,"call",side_effect=effect) as get:
                self.assertIsNone(api.member_permission("demo/issue-agent","alice"))
                self.assertEqual(get.call_count,1)
        with patch.object(api,"call",side_effect=GatewayError("forbidden",403)) as get:
            with self.assertRaises(GatewayError):
                api.member_permission("demo/issue-agent","alice")
            self.assertEqual(get.call_count,1)


class ProjectWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env=patch.dict(os.environ,{"AUTH_MODE":"project","PROJECT":"demo/issue-agent",
                                  "BOT_LOGIN":"ai-bot","TRIGGER_USERS":"legacy-only","APPROVER_USERS":"legacy-only"})
        env.start()
        self.addCleanup(env.stop)
        self.p="demo/issue-agent"
        self.db=DB(Path(self.tmp.name)/"state.db")
        self.api=GitCode(self.db,True)
        self.runner=AgentRunner(True)
        self.flow=Workflow(self.db,self.api,self.runner)
        roles={"browser":"browser","member":"participant","dev":"developer","maint":"maintainer"}
        self.api.member_permission=Mock(side_effect=lambda p,a: {"login":a,"role_name":roles[a]} if a in roles else None)

    def send(self,kind,actor,i="2",**kwargs):
        self.flow.process({"kind":kind,"project":self.p,"actor":actor,"issue":i,**kwargs})

    def approved_plan(self):
        self.send("open","dev",labels=["bug"])
        self.send("note","dev",text="@ai-bot 补充复现")
        job=self.db.job(self.p,"2")
        self.assertEqual(job["state"],"waiting_approval")
        return "@ai-bot /fix "+job["plan_id"]

    def test_project_roles_not_static_whitelist(self):
        self.send("open","legacy-only",i="1",labels=[])
        self.assertIsNone(self.db.job(self.p,"1"))
        self.send("open","browser",i="1",labels=[])
        self.assertEqual(self.db.job(self.p,"1")["state"],"answered")
        self.send("open","browser",labels=["bug"])
        self.assertIsNone(self.db.job(self.p,"2"))
        self.send("open","member",labels=["bug"])
        self.assertEqual(self.db.job(self.p,"2")["state"],"needs_info")
        n=self.api.member_permission.call_count
        self.send("open","ai-bot",i="3",labels=[])
        self.assertEqual(self.api.member_permission.call_count,n)

    def test_api_failure_no_agent_no_remote_write(self):
        self.api.member_permission.side_effect=GatewayError("forbidden",403)
        with patch.object(self.api,"issue") as issue, patch.object(self.runner,"execute") as run:
            with self.assertRaises(GatewayError):
                self.send("open","legacy-only",labels=[])
            issue.assert_not_called()
            run.assert_not_called()
        self.assertEqual(self.db.status()["outbox"],[])

    def test_fix_requires_maintainer_and_rechecks(self):
        command=self.approved_plan()
        n=len(self.db.status()["outbox"])
        self.send("note","dev",text=command)
        self.assertEqual(self.db.job(self.p,"2")["state"],"waiting_approval")
        self.assertEqual(len(self.db.status()["outbox"]),n)
        self.api.member_permission.reset_mock()
        self.send("note","maint",text=command)
        self.assertEqual(self.db.job(self.p,"2")["state"],"waiting_merge")
        self.assertEqual(self.api.member_permission.call_args_list,[call(self.p,"maint")]*3)

    def test_revoked_before_push(self):
        command=self.approved_plan()
        self.api.member_permission.side_effect=[{"login":"maint","permission":"admin"},None]
        with patch.object(self.api,"create_pr") as pr:
            self.send("note","maint",text=command)
            pr.assert_not_called()
        self.assertEqual(self.db.job(self.p,"2")["state"],"needs_info")

    def test_revoked_before_pr(self):
        command=self.approved_plan()
        allowed={"login":"maint","permission":"admin"}
        self.api.member_permission.side_effect=[allowed,allowed,None]
        with patch.object(self.api,"create_pr") as pr:
            with self.assertRaisesRegex(GatewayError,"create_pr"):
                self.send("note","maint",text=command)
            pr.assert_not_called()
        self.assertEqual(self.db.job(self.p,"2")["state"],"publishing")

    def test_real_runner_never_pushes_after_permission_revocation(self):
        result=b"ISSUE_AGENT_RESULT="+json.dumps({"outcome":"implemented","patch":"test patch"}).encode()
        with patch.dict(os.environ,{"SKILLS_ENABLED":"0"}),\
             patch("forge.agent.executor.run_git",side_effect=[b"",b"abc\n",b"archive",b"",b"",b"file.py\0",b"",b"",b""]) as git,\
             patch("forge.agent.executor.run_agent_container",return_value=result):
            check=Mock(side_effect=GatewayError("revoked"))
            response=AgentRunner(False).execute(self.p,"fix",{},base_sha="abc",issue="2",authorize_write=check)
            self.assertEqual(response["outcome"],"blocked")
            check.assert_called_once_with("push_branch")
            self.assertFalse(any("push" in c.args for c in git.call_args_list))


if __name__=="__main__":
    unittest.main()
