"""Issue transitions, approval checks and controlled publication."""
import json
import logging
import re
from forge.config import GatewayError, auth_mode, env, safe_number, sha, users
from forge.gitcode.permissions import PermissionResponseError, actor_valid, project_role, role_allows
from forge.issues.comments import render_answer, render_blocked, render_clarify, render_merged, render_plan, render_pr_created

logger = logging.getLogger("uvicorn.error")


def parse_bot_command(text, login):
    """Accept plain mentions and GitCode's canonical Markdown user mention."""
    text = text.strip()
    for mention in (f"@{login}", f"[@{login}](https://gitcode.com/{login})"):
        if text.startswith(mention) and (len(text) == len(mention) or text[len(mention)].isspace()):
            return text[len(mention):].strip()
    return None


class Workflow:
    def __init__(self,db,api,runner):
        self.db=db; self.api=api; self.runner=runner
    def actor_decision(self,p,actor,mode):
        if auth_mode()=="allowlist":
            member=actor in users("TRIGGER_USERS")|users("APPROVER_USERS")
            allowed=member and (mode!="fix" or actor in users("APPROVER_USERS"))
            return allowed, "allowlist" if member else "non_member"
        permission=self.api.member_permission(p,actor)
        try:
            role=project_role(permission,actor)
        except PermissionResponseError as ex:
            raise GatewayError(str(ex) + "; authorization denied") from None
        return role_allows(role,mode),role

    def require_fix_permission(self,p,actor,phase):
        # No cache or fallback for a write; recheck the original human actor.
        try:
            allowed,role=self.actor_decision(p,actor,"fix")
        except GatewayError as ex:
            raise GatewayError(f"Fix authorization recheck failed before {phase}: {ex}") from None
        if not allowed:
            raise GatewayError(f"Fix authorization recheck denied before {phase}; role={role}")
        logger.info("Authorization recheck passed project=%s phase=%s role=%s",p,phase,role)

    def revision_head(self,p,i,pr):
        with self.db.conn() as c:
            row=c.execute("SELECT head FROM bot_heads WHERE project=? AND issue=? AND pr=?",(p,i,pr)).fetchone()
        if not row or not row[0]:
            raise GatewayError("No recorded bot head for this PR")
        self.api.verify_pr(p,i,pr,row[0])
        return row[0]

    def process(self,e):
        p=e["project"]
        if p!=env("PROJECT","demo/issue-agent"):
            logger.info("Event ignored reason=project_not_configured")
            return
        if e["kind"]=="merged":
            job=self.db.by_pr(p,e["pr"])
            if job and job["state"]!="done" and self.api.merged(p,e["pr"]):
                self.api.comment(p,job["issue"],render_merged(e["pr"]))
                self.db.save(p,job["issue"],state="done")
            else: logger.info("Merge event ignored reason=no_pending_confirmed_merge")
            return
        actor=e["actor"]
        if actor==env("BOT_LOGIN","ai-bot"):
            logger.info("Event ignored reason=bot_self_event")
            return
        if not actor_valid(actor):
            logger.info("Event ignored reason=invalid_actor")
            return
        i=e["issue"]; job=self.db.job(p,i)
        mention="@"+env("BOT_LOGIN","ai-bot")
        if e["kind"]=="open":
            if job:
                logger.info("Issue %s#%s ignored reason=job_already_exists", p, i)
                return
            mode="plan" if {"bug","ai-fix"} & set(e.get("labels",[])) else "consult"
        else:
            command=parse_bot_command(e["text"], env("BOT_LOGIN","ai-bot"))
            if command is None:
                logger.info("Issue %s#%s ignored reason=missing_bot_mention", p, i)
                return
            revision=e.get("origin")=="workbench" and e.get("revision") and job and e["revision"]==job["pr"] and command.startswith("/plan ")
            if job and (job["state"] in {"done","publishing","fixing"} or (job["state"]=="waiting_merge" and not revision)):
                logger.info("Issue %s#%s ignored reason=job_state_blocks_comment state=%s", p, i, job["state"])
                return
            verb=command.split()[0] if command.split() else ""
            if verb=="/fix": mode="fix"
            elif verb=="/plan": mode="plan"
            else: mode=job["mode"] if job else "consult"
            if mode=="fix" and verb!="/fix":
                logger.info("Issue %s#%s ignored reason=fix_requires_approval", p, i)
                return
        if "previous_id" in e and e["previous_id"]!=(job or {}).get("plan_id",""):
            raise GatewayError("Plan changed before dispatch; review latest plan")
        allowed,role=self.actor_decision(p,actor,mode)
        if not allowed:
            reason="actor_not_allowlisted" if auth_mode()=="allowlist" and role=="non_member" else "insufficient_project_or_approval_permission"
            logger.info("Issue %s#%s ignored reason=%s auth_mode=%s role=%s requested_mode=%s",p,i,reason,auth_mode(),role,mode)
            # Preserve the original feedback for known allowlist participants.
            # Project-authorization denials never generate a remote write.
            if auth_mode()=="allowlist" and role=="allowlist" and mode=="fix":
                self.api.comment(p,i,"⛔ 仅配置的维护者可以批准修复。")
            return
        logger.info("Issue %s#%s phase=authorization_passed auth_mode=%s role=%s requested_mode=%s",p,i,auth_mode(),role,mode)
        if mode=="fix":
            parts=command.split()
            if not job or job["state"]!="waiting_approval" or len(parts)!=2 or parts[1]!=job["plan_id"]:
                self.api.comment(p,i,"未找到匹配的待确认方案。请回复机器人给出的完整 /fix 命令，或 /plan 重新生成。")
                return
            fresh=self.api.issue(p,i)
            if sha(str(fresh.get("title"))+"\n"+str(fresh.get("body")))!=job["issue_hash"]:
                self.db.save(p,i,state="needs_info")
                self.api.comment(p,i,"Issue 内容已变更。请 /plan 重新分析。")
                return
        pr_id=job.get("pr") if job else None
        update_head=self.revision_head(p,i,pr_id) if pr_id else None
        logger.info("Issue %s#%s phase=read_issue mode=%s", p, i, mode)
        issue=self.api.issue(p,i)
        if issue.get("state") in {"closed","close"}:
            if e.get("origin")=="workbench":
                raise GatewayError("Issue closed before execution; no new comment posted")
            logger.info("Issue %s#%s ignored reason=issue_closed", p, i)
            return
        logger.info("Issue %s#%s phase=read_comments", p, i)
        if not (e.get("origin")=="workbench" and (e.get("public_note") or mode=="fix")):
            self.db.record(p,i,actor,e.get("text") or str(issue.get("body") or "新建 Issue")[:16000],str(issue.get("title") or "Issue #"+i)[:160])
        comments=self.api.comments(p,i)
        with self.db.conn() as c:
            notes=c.execute("""SELECT payload FROM events WHERE state='done' AND json_extract(payload,'$.project')=?
                AND json_extract(payload,'$.issue')=? AND json_extract(payload,'$.origin')='workbench'
                ORDER BY rowid DESC LIMIT 10""",(p,i)).fetchall()
        comments=comments[:40-len(notes)]+[{"user":{"login":n["actor"]},"body":n["text"]} for n in map(lambda row:json.loads(row[0]),notes)]
        # Full issue + recent comments from GitCode, prior plan and latest message preserve context.
        context={"title":str(issue.get("title",""))[:4000],"body":str(issue.get("body",""))[:16000],
                 "comments":[{"author":(c.get("user") or {}).get("login",""),"body":str(c.get("body",""))[:2000]} for c in comments[:40]],
                 "latest":e.get("text","")[:4000],"approved_plan":job["plan"] if job and mode=="fix" else ""}
        if mode=="plan" and job and job.get("plan"):
            context["previous_plan"]=job["plan"]
        if pr_id:
            context["existing_pr"]=pr_id
        prefix=""
        # Publish only the explicitly reviewed text. Private workspace history never enters this event.
        if e.get("origin")=="workbench" and mode=="plan" and e.get("public_note"):
            note=e["public_note"].strip()
            fence="`"*(max([2]+[len(x) for x in re.findall(r"`+",note)])+1)
            heading="补充修复信息" if job and job["mode"]=="plan" else "发起修复分析"
            announcement=f"### {heading} · AI 工作台\n\n操作人 `{actor}`\n\n{fence}text\n{note}\n{fence}\n\n正在核对问题与验收条件，确认方案后才会改动代码。"
            if not job or job["mode"]!="plan":
                self.api.comment(p,i,announcement)
            else:
                prefix=announcement.removesuffix("正在核对问题与验收条件，确认方案后才会改动代码。")
        if mode=="fix":
            if e.get("origin")=="workbench":
                self.api.comment(p,i,f"### 修复方案已确认 · AI 工作台\n\n`{actor}` 已批准方案 `{job['plan_id']}`，开始修复与验证。创建 PR 后仍需人工检视。")
            self.db.save(p,i,state="fixing")
            def authorize(phase):
                self.require_fix_permission(p,actor,phase)
                if pr_id and self.revision_head(p,i,pr_id)!=update_head:
                    raise GatewayError("PR head changed")
            r=self.runner.execute(p,mode,context,base_sha=job["base_sha"],issue=i,
                                  authorize_write=authorize,**({"update_head":update_head} if pr_id else {}))
            if r.get("outcome")!="implemented" or not r.get("branch"):
                self.db.save(p,i,state="needs_info",mode="plan")
                self.api.comment(p,i,render_blocked(r,mention))
                return
            self.db.save(p,i,state="publishing")
            # A branch may already have been pushed. Never auto-replay if the
            # new permission check fails; leave publishing for reconciliation.
            if pr_id:
                with self.db.conn() as c:
                    c.execute("UPDATE bot_heads SET head=? WHERE project=? AND issue=? AND pr=?",(r["pushed_sha"],p,i,pr_id))
                self.db.save(p,i,state="waiting_merge")
                self.api.comment(p,i,f"### 已更新 PR #{pr_id}，待重新检视\n\n"+str(r.get("reply",""))+"\n\nAgent 自报验证："+str(r.get("verification") or "未提供"))
                return
            self.require_fix_permission(p,actor,"create_pr")
            description=f"关联 Issue #{i}\n\n已批准方案：\n{job['plan']}\n\nAgent 报告（未经独立核验）：\n{r.get('reply','')}\n\n验证：\n{r.get('verification','未提供')}\n\n请以正式 CI 与人工评审为准。"
            pr=self.api.create_pr(p,i,r["branch"],description)
            number=safe_number(pr["number"])
            if r.get("pushed_sha"):
                with self.db.conn() as c:
                    c.execute("INSERT OR REPLACE INTO bot_heads VALUES(?,?,?,?)",(p,i,number,r["pushed_sha"]))
            self.db.save(p,i,state="waiting_merge",pr=number,mode="plan")
            self.api.comment(p,i,render_pr_created(r,number,pr.get("html_url",pr.get("web_url",""))))
            return
        self.db.save(p,i,state="analyzing",mode=mode)
        logger.info("Issue %s#%s phase=analyzing mode=%s", p, i, mode)
        r=self.runner.execute(p,mode,context,issue=i,**({"update_head":update_head} if pr_id else {}))
        if mode=="plan" and r.get("outcome")=="plan" and r.get("plan"):
            fingerprint=sha(json.dumps(context,sort_keys=True,ensure_ascii=False)+r["plan"]+r["base_sha"])[:12]
            self.db.save(p,i,state="waiting_approval",mode="plan",plan=r["plan"],plan_id=fingerprint,base_sha=r["base_sha"],
                         issue_hash=sha(str(issue.get("title"))+"\n"+str(issue.get("body"))))
            self.api.comment(p,i,prefix+render_plan(r,mention,fingerprint))
        elif r.get("outcome")=="clarify" or mode=="plan":
            self.db.save(p,i,state="needs_info",mode=mode)
            self.api.comment(p,i,prefix+render_clarify(r,mention))
        else:
            self.db.save(p,i,state="answered",mode="consult")
            self.api.comment(p,i,render_answer(r,mention))
