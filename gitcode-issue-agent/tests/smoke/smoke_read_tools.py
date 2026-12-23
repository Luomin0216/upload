"""Check actual Docker transport + GitCode CLI without calling a model or writing remotely."""
import json
import subprocess
import tempfile
from forge.config import env
from forge.gitcode.client import GitCode
from forge.issues.workflow import Workflow
from forge.gitcode.broker import Reader,broker


def main():
    project=env("PROJECT")
    actor=env("WORKBENCH_LOGIN")
    if env("MODE")!="real" or not project or not actor:
        raise SystemExit("Configure MODE=real, PROJECT and WORKBENCH_LOGIN first")
    api=GitCode(None,False)
    flow=Workflow(None,api,None)
    reader=Reader(api,project,env("BASE_BRANCH","main"),
                  lambda:flow.actor_decision(project,actor,"consult")[0],print)
    with tempfile.TemporaryDirectory(prefix="forge-smoke-") as root,broker(root,reader) as folder:
        for args in (["issues","open"],["prs","open"],["commits"]):
            output=subprocess.check_output(["docker","run","--rm","--network","none","--read-only",
                "--cap-drop=ALL","--security-opt=no-new-privileges","--mount",
                f"type=bind,src={folder},dst=/opt/forge,readonly","--entrypoint","python",
                env("AGENT_IMAGE","gitcode-issue-agent-runner:local"),"/opt/forge/read.py",*args],timeout=210)
            result=json.loads(output)
            if "error" in result:
                raise SystemExit(args[0]+": "+result["error"])
    print("READ TOOLS PASSED")


if __name__=="__main__":
    main()
