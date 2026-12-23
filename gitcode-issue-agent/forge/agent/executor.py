"""Prepare snapshots and apply verified sandbox output to a clean clone."""
import json
import logging
import tempfile
import uuid
from forge.agent.container import run_agent_container, save_agent_diagnostic
from forge.config import GatewayError, env
from forge.gitcode.transport import git_remote, run_git
from forge.skills.profiles import SkillProfileError, snapshot_profile
from pathlib import Path

logger = logging.getLogger("uvicorn.error")


class AgentRunner:
    def __init__(self,mock): self.mock=mock
    def execute(self,p,mode,context,base_sha=None,issue=None,authorize_write=None,reader=None,private_skills=(),update_head=None):
        if self.mock:
            if mode=="consult": return {"outcome":"answer","reply":"【MOCK】已分析示例项目，建议参考 README；可继续 @ai-bot 追问。","base_sha":"mock"}
            if mode=="plan":
                if not context.get("latest"): return {"outcome":"clarify","reply":"【MOCK】请补充软件版本、复现步骤及期望行为。","base_sha":"mock"}
                return {"outcome":"plan","reply":"【MOCK】问题已明确。","plan":"增加空值判断并新增回归测试。","base_sha":"mock"}
            if mode=="fix":
                if authorize_write is None:
                    raise GatewayError("Missing trusted write authorization callback")
                try:
                    authorize_write("push_branch")
                except GatewayError:
                    return {"outcome":"blocked","reply":"审批权限复核未通过，未推送修复分支。","base_sha":"mock"}
            return {"outcome":"implemented","reply":"【MOCK】修复演示结果（并未执行真实代码或测试）。","verification":"模拟结果，未真实验证","pushed_sha":"mock","patch":"mock","base_sha":"mock","branch":"ai/issue-"+issue}
        with tempfile.TemporaryDirectory(prefix="issue-agent-") as tmp:
            root=Path(tmp); repo=root/"repo"
            skills_enabled=env("SKILLS_ENABLED","1").strip()
            if skills_enabled not in {"0","1"}:
                raise GatewayError("SKILLS_ENABLED must be 0 or 1")
            profile = None
            skill_mount = root / "skills"
            if skills_enabled == "1":
                try:
                    if private_skills and not str(issue).startswith("w-"):
                        raise GatewayError("Private skills require a private consultation")
                    profile = snapshot_profile(mode, skill_mount, extras=private_skills)
                except SkillProfileError as ex:
                    raise GatewayError(str(ex)) from None
                logger.info("Issue %s#%s phase=skills_selected mode=%s skills=%s profile_sha=%s",
                            p, issue, mode, ",".join(profile["names"]), profile["sha256"][:12])
            else:
                logger.info("Issue %s#%s phase=skills_disabled", p, issue)
            logger.info("Issue %s#%s phase=clone_repository mode=%s", p, issue, mode)
            source_branch="ai/issue-"+issue if update_head else env("BASE_BRANCH","main")
            run_git(root,"clone","--depth","1","--single-branch","--branch",source_branch,git_remote(p),str(repo),auth=True)
            actual=run_git(repo,"rev-parse","HEAD").decode().strip()
            logger.info("Issue %s#%s phase=repository_ready", p, issue)
            if (base_sha and actual!=base_sha) or (update_head and actual!=update_head): return {"outcome":"blocked","reply":"目标分支已更新，请重新生成并确认方案。","base_sha":actual}
            bundle=root/"source.tar"; bundle.write_bytes(run_git(repo,"archive","--format=tar","HEAD"))
            if reader is not None:
                from forge.gitcode.broker import GUIDE
                if mode!="consult" or not str(issue).startswith("w-"):
                    raise GatewayError("GitCode read tools require a private consultation")
                context={**context,"gitcode_read_tools":GUIDE}
            req=root/"request.json"; req.write_text(json.dumps({"mode":mode,**context,"skill_profile":profile},ensure_ascii=False))
            for f in [bundle,req]: f.chmod(0o644)
            name="issue-agent-"+uuid.uuid4().hex[:12]
            docker=["docker","run","--rm","--name",name,"--cpus=2","--memory=3g","--pids-limit=256","--cap-drop=ALL","--security-opt=no-new-privileges","--read-only","--tmpfs","/tmp:rw,exec,nosuid,size=2g","--mount",f"type=bind,src={bundle},dst=/input/source.tar,readonly","--mount",f"type=bind,src={req},dst=/input/request.json,readonly"]
            if profile is not None:
                docker.extend(["--mount",f"type=bind,src={skill_mount},dst=/opt/issue-skills,readonly"])
            for k in ["LLM_MODEL","LLM_API_KEY","LLM_BASE_URL"]: docker.extend(["-e",k])
            docker.append(env("AGENT_IMAGE","gitcode-issue-agent-runner:local"))
            logger.info("Issue %s#%s phase=agent_running container=%s", p, issue, name)
            if reader is None:
                raw = run_agent_container(docker, name)
            else:
                from forge.gitcode.broker import broker
                with broker(root,reader) as folder:
                    docker[-1:-1]=["--mount",f"type=bind,src={folder},dst=/opt/forge,readonly"]
                    raw=run_agent_container(docker,name)
            lines = [x for x in raw.splitlines() if x.startswith(b"ISSUE_AGENT_RESULT=")]
            if not lines:
                raise GatewayError("Agent returned no structured result; " + save_agent_diagnostic(name, raw))
            try:
                result = json.loads(lines[-1].split(b"=",1)[1])
                if not isinstance(result, dict):
                    raise ValueError("result is not an object")
            except (ValueError, UnicodeError):
                raise GatewayError("Agent returned invalid structured JSON; " + save_agent_diagnostic(name, raw)) from None
            acknowledged = result.pop("loaded_skills", None)
            if profile is not None and acknowledged != profile["names"]:
                raise GatewayError("Agent did not acknowledge the selected Skill profile; update runner image; " + save_agent_diagnostic(name, raw))
            # Only trusted gateway-selected names go into the Issue comment.
            result["loaded_skills"] = profile["names"] if profile is not None else []
            logger.info("Issue %s#%s phase=agent_result_ready", p, issue)
            result["base_sha"] = actual
            if mode=="fix" and result.get("outcome")=="implemented":
                patch=result.get("patch","").encode("utf-8","surrogateescape")
                if not patch: return {"outcome":"blocked","reply":"未发现代码变更，未创建 PR。","base_sha":actual}
                if len(patch)>2_000_000: raise GatewayError("patch too large")
                # Git applies patch to the clean trusted clone, not the Agent's git directory.
                run_git(repo,"apply","--check","--index",input=patch)
                run_git(repo,"apply","--index",input=patch)
                changed=run_git(repo,"diff","--cached","--name-only","-z").decode().split("\0")
                # Block obvious control-plane files; repository policy remains authoritative.
                if any(x.startswith((".git/",".github/",".gitcode/",".atomgit/",".gitee/",".gitlab/")) or x in [".gitmodules","AGENTS.md",".gitlab-ci.yml"] for x in changed):
                    raise GatewayError("patch modifies restricted control files; manual review required")
                branch="ai/issue-"+issue
                # Never overwrite an existing branch. Reconcile on interrupted publish.
                remote=run_git(repo,"ls-remote","--heads","origin","refs/heads/"+branch,auth=True).split()
                if update_head:
                    if not remote or remote[0].decode()!=update_head:
                        raise GatewayError("PR branch changed; reconcile manually")
                elif remote:
                    raise GatewayError("AI branch already exists; reconcile existing branch/PR manually")
                else: run_git(repo,"checkout","-b",branch)
                run_git(repo,"-c","user.name=Issue Bot","-c","user.email=issue-bot@example.invalid","commit","-m",f"fix: issue #{issue}")
                # Re-authorize the human approver after the model's long-running
                # task, immediately before the first remote code write.
                if authorize_write is None:
                    raise GatewayError("Missing trusted write authorization callback")
                try:
                    authorize_write("push_branch")
                except GatewayError as ex:
                    logger.warning("Issue %s#%s phase=push_blocked: %s", p, issue, ex)
                    return {"outcome":"blocked","reply":"审批权限复核未通过，未推送修复分支。请维护者重新确认权限和方案。",
                            "base_sha":actual,"loaded_skills":result["loaded_skills"]}
                logger.info("Issue %s#%s phase=push_branch", p, issue)
                run_git(repo,"push","origin","HEAD:refs/heads/"+branch,auth=True)
                logger.info("Issue %s#%s phase=branch_pushed", p, issue)
                result["branch"]=branch
                result["pushed_sha"]=run_git(repo,"rev-parse","HEAD").decode().strip()
            result.pop("patch",None)
            return result
