"""Single-operator workbench for the existing single-project worker."""
import hmac
import installed_skills
import json
import re
import logging
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from core import GatewayError, auth_mode, env, sha
from project_auth import actor_valid
from skill_profiles import read_profile

ROOT = Path(__file__).resolve().parent
PREFIX = "/workbench"


class Action(BaseModel):
    task: str = Field(default="", max_length=40)
    action: str = Field(pattern="^(ask|plan|approve|repair_preview|skill_preview|skill_install|skill_disable|skill_enable|skill_remove)$")
    text: str = Field(default="", max_length=3500)
    chat: str = Field(default="",pattern="^(w-[a-f0-9]{24})?$")
    publish: bool = False
    plan: str = Field(default="", max_length=12)
    nonce: str = Field(pattern="^[a-f0-9-]{16,64}$")

    model_config = {"extra":"forbid"}


class Progress(logging.Handler):
    """Capture only fixed phase names emitted by this single worker."""
    def __init__(self,db):
        super().__init__()
        self.db=db
        self.current=threading.local()

    def begin(self,event):
        self.current.task=None
        p=event["project"]
        i=event.get("issue")
        if i:
            self.current.task=(p,i)

    def emit(self, record):
        task=getattr(self.current,"task",None)
        if not task:
            return
        match=re.search(r"phase=([a-z_]+)",str(record.msg))
        if not match:
            return
        try:
            with self.db.conn() as c:
                c.execute("INSERT INTO wb_progress(project,issue,phase,created) VALUES(?,?,?,?)",
                          (*task,match[1],time.time()))
        except Exception:
            # Progress display must not affect the execution of a write.
            pass


# Resolve only user-supplied references, never links embedded in retrieved content.
LINK = re.compile(r"https?://(?P<host>[a-zA-Z0-9.:-]+)/(?P<repo>[\w.-]+/[\w.-]+)/issues?/(?P<num>[0-9]+)(?![a-zA-Z0-9_])(?:[?#][^\s，。]*)?",re.I)
REF = re.compile(r"(?:(?P<repo>[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+)\s*)?[#＃]\s*([0-9]+)(?![a-zA-Z0-9_])|(?:issues?|问题单|工单)\s*(?:编号|号)?\s*[:：]?\s*([0-9]+)(?![a-zA-Z0-9_])|(?:编号\s*|第\s*)([0-9]+)\s*(?:号)?\s*(?:的)?\s*issue",re.I)


def issue_reference(text, project):
    numbers=set()

    def add(repo, number):
        if repo and repo.casefold()!=project.casefold():
            raise HTTPException(400,"该 Issue 不属于当前项目 "+project)
        if not re.fullmatch("[1-9][0-9]{0,15}",number):
            raise HTTPException(400,"请检查 Issue 编号")
        numbers.add(number)

    for link in LINK.finditer(text):
        if link["host"].lower()!="gitcode.com":
            raise HTTPException(400,"目前仅支持当前项目的 GitCode Issue 链接")
        add(link["repo"],link["num"])
    text=LINK.sub(" ",text)
    text=re.sub(r"https?://\S+|(?:PR|MR|pull request|合并请求)\s*[#＃]\s*[0-9]+"," ",text,flags=re.I)
    for match in REF.finditer(text):
        add(match["repo"],match[2] or match[3] or match[4])
    if len(numbers)>1:
        raise HTTPException(400,"识别到多个 Issue，请先指定一个要分析的编号")
    return next(iter(numbers),None)


def read_issue_context(flow,p,number):
    log=logging.getLogger("uvicorn.error")
    log.info("Workbench project=%s issue=%s phase=read_issue",p,number)
    item=flow.api.issue(p,number)
    if not isinstance(item,dict) or not item.get("title"):
        raise GatewayError("Invalid issue response")
    log.info("Workbench project=%s issue=%s phase=read_comments",p,number)
    comments=flow.api.comments(p,number)
    if not isinstance(comments,list) or not all(isinstance(c,dict) for c in comments):
        raise GatewayError("Invalid issue comments")
    recent=[]
    for c in comments[:40]:
        user=c.get("user") or c.get("author") or {}
        name=user.get("login") or user.get("username") if isinstance(user,dict) else ""
        recent.append({"author":str(name or "unknown")[:100],"body":str(c.get("body") or c.get("note") or "")[:1500]})
    return dict(project=p,number=number,title=str(item["title"])[:500],
                body=str(item.get("body") or "")[:16000],state=str(item.get("state") or "")[:40],
                comments=recent)


def install(app, db, flow, mock):
    actor = env("WORKBENCH_LOGIN")
    digest = env("WORKBENCH_KEY_SHA256")
    project = env("PROJECT","demo/issue-agent")
    if not actor_valid(actor) or actor == env("BOT_LOGIN","ai-bot") or not re.fullmatch("[0-9a-f]{64}",digest):
        return

    installed_skills.setup(db)
    # Keep old threads separate. Resume only the latest thread for each Issue.
    with db.conn() as c:
        c.execute("""INSERT OR IGNORE INTO wb_links(project,owner,number,chat)
            SELECT m.project,m.owner,json_extract(e.payload,'$.reference'),m.issue
            FROM wb_meta m JOIN events e ON e.rowid=(
                SELECT max(rowid) FROM events WHERE state='done'
                AND json_extract(payload,'$.project')=m.project
                AND json_extract(payload,'$.issue')=m.issue
                AND json_extract(payload,'$.actor')=m.owner)
            WHERE m.project=? AND m.owner=? AND m.issue LIKE 'w-%'
            AND json_extract(e.payload,'$.reference') IS NOT NULL ORDER BY m.updated DESC""",(project,actor))

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.url.path.startswith(PREFIX):
            # Only a local browser or an SSH tunnel, never the public proxy.
            if not re.fullmatch(r"(127\.0\.0\.1|localhost)(:\d+)?",request.headers.get("host","")) or request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
                return JSONResponse({"detail":"请通过本机或 SSH 隧道访问"},403)
            if request.url.path.startswith(PREFIX+"/api"):
                key = request.headers.get("authorization","")
                if not key.startswith("Bearer ") or not hmac.compare_digest(sha(key[7:]),digest):
                    return JSONResponse({"detail":"工作台密钥无效"},401)
            response = await call_next(request)
            response.headers.update({"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
                "Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'",
                "Referrer-Policy":"no-referrer"})
            return response
        return await call_next(request)

    @app.get(PREFIX)
    @app.get(PREFIX+"/")
    def index():
        return FileResponse(ROOT/"workbench.html")

    @app.get(PREFIX+"/ui/{filename}")
    def ui(filename:str):
        if filename not in ("style.css","work.js"):
            raise HTTPException(404)
        return FileResponse(ROOT/filename)

    def check(mode):
        try:
            ok, role = flow.actor_decision(project,actor,mode)
        except GatewayError:
            raise HTTPException(503,"项目授权服务不可用，暂时拒绝访问")
        if not ok:
            raise HTTPException(403,"当前账号无此项目操作权限")
        return role

    # Brief read lease avoids two CLI calls per UI refresh. Writes are never cached.
    lease = [0,""]
    @app.get(PREFIX+"/api/state")
    def state():
        if time.monotonic() >= lease[0]:
            role = check("consult")
            lease[:] = [time.monotonic()+30,role]
        with db.conn() as c:
            rows=c.execute("""SELECT j.issue,j.state,j.mode,j.plan_id,j.pr,m.title,m.updated
                FROM jobs j LEFT JOIN wb_meta m ON j.issue=m.issue AND j.project=m.project
                WHERE j.project=? AND (j.issue NOT LIKE 'w-%' OR m.owner=?)
                ORDER BY m.updated DESC,j.rowid DESC""",(project,actor)).fetchall()
            tasks={r["issue"]:dict(r) for r in rows}
            for r in c.execute("SELECT issue,title,updated FROM wb_meta WHERE project=? AND (owner='' OR owner=?) ORDER BY updated DESC",(project,actor)):
                tasks.setdefault(r["issue"],dict(r,state="queued",mode="consult"))
            for r in c.execute("""SELECT json_extract(payload,'$.issue') AS issue,state FROM events
                    WHERE json_extract(payload,'$.project')=? AND state IN ('queued','running','failed')
                    AND rowid IN (SELECT max(rowid) FROM events WHERE json_extract(payload,'$.project')=?
                    AND json_extract(payload,'$.kind') IN ('open','note','workspace')
                    AND json_extract(payload,'$.actor') != ? GROUP BY json_extract(payload,'$.issue'))""",
                    (project,project,env("BOT_LOGIN","ai-bot"))):
                if r["issue"] in tasks:
                    t=tasks[r["issue"]]
                    if t["state"]=="done":
                        continue
                    if t["state"] not in ("waiting_merge","publishing","waiting_approval","fixing") or r["state"]=="failed":
                        t["state"]=r["state"]
                    elif r["state"] in ("queued","running"):
                        t["pending"]=True
            for number,chat in c.execute("SELECT number,chat FROM wb_links WHERE project=? AND owner=?",(project,actor)):
                if chat in tasks:
                    tasks[chat]["number"]=number
                    if number in tasks:
                        tasks[number]["chat"]=chat
        return dict(installed=installed_skills.listing(db,project,actor),actor=actor,role=lease[1],auth=auth_mode(),project=project,
                    branch=env("BASE_BRANCH","main"),mock=mock,bot=env("BOT_LOGIN","ai-bot"),
                    model=env("LLM_MODEL","Mock").split("/")[-1].split("?")[0][:80],
                    skills={m:read_profile(m)[0]["names"] for m in ("consult","plan","fix")} if env("SKILLS_ENABLED","1")=="1" else {},
                    tasks=sorted(tasks.values(),key=lambda t:t["updated"] or 0,reverse=True))

    @app.get(PREFIX+"/api/tasks/{task}")
    def detail(task:str):
        if time.monotonic() >= lease[0]:
            check("consult")
        with db.conn() as c:
            m=c.execute("SELECT owner FROM wb_meta WHERE project=? AND issue=?",(project,task)).fetchone()
            if (task.startswith("w-") and (not m or m["owner"]!=actor)) or not re.fullmatch(r"[0-9]+|w-[0-9a-f]{24}",task):
                raise HTTPException(404)
            rows=c.execute("SELECT author,body,created FROM wb_history WHERE project=? AND issue=? ORDER BY id DESC LIMIT 100",(project,task)).fetchall()
            phases=c.execute("SELECT phase,created FROM wb_progress WHERE project=? AND issue=? ORDER BY id DESC LIMIT 35",(project,task)).fetchall()
            old=c.execute("SELECT body FROM outbox WHERE project=? AND issue=? ORDER BY id DESC LIMIT 50",(project,task)).fetchall()
            ref=c.execute("""SELECT json_extract(payload,'$.reference') FROM events
                WHERE json_extract(payload,'$.project')=? AND json_extract(payload,'$.issue')=?
                AND json_extract(payload,'$.actor')=? AND state='done'
                ORDER BY rowid DESC LIMIT 1""",(project,task,actor)).fetchone()
            versions=[dict(r) for r in c.execute("SELECT plan_id,plan,created FROM plan_versions WHERE project=? AND issue=? ORDER BY rowid DESC LIMIT 10",(project,task))]
            tracked=c.execute("SELECT 1 FROM bot_heads WHERE project=? AND issue=?",(project,task)).fetchone()
        job=db.job(project,task) or {}
        messages=[dict(r) for r in reversed(rows)]
        seen={r["body"] for r in messages if r["author"]=="Agent"}
        return dict(versions=versions,tracked=bool(tracked),reference=ref[0] if ref else None,phases=[dict(r) for r in reversed(phases)],plan=job.get("plan",""),plan_id=job.get("plan_id",""),
            messages=[dict(author="Agent",body=r["body"]) for r in reversed(old) if r["body"] not in seen]+messages)

    @app.post(PREFIX+"/api/actions",status_code=202)
    def submit(a:Action):
        if a.action.startswith("skill_"):
            check("fix")
            if env("SKILLS_ENABLED","1")!="1" and a.action not in ("skill_disable","skill_remove"):
                raise HTTPException(409,"服务器已关闭 Skills")
            return installed_skills.manage(db,project,actor,a.action,a.text.strip())
        if a.action=="repair_preview" and not a.task:
            check("plan")
            return {"issue":issue_reference(a.text,project)}
        if a.action=="ask" and a.publish:
            raise HTTPException(400,"普通消息仅用于私聊")
        if a.action=="plan" and not a.publish:
            raise HTTPException(400,"请预览并确认公开说明")
        i=a.task or "w-"+sha(actor+a.nonce)[:24]
        private=i.startswith("w-")
        if not re.fullmatch(r"[1-9][0-9]{0,15}|w-[0-9a-f]{24}",i):
            raise HTTPException(400,"Issue 编号不正确")
        forced=None
        if a.action=="ask" and not private:
            if a.text.lstrip().startswith("/"):
                raise HTTPException(400,"请使用操作按钮切换阶段")
            forced=i
            i="w-"+sha(actor+a.nonce)[:24]
            private=True
        job=db.job(project,i) or {}
        if a.action=="repair_preview":
            if private:
                raise HTTPException(400,"请先指定 GitCode Issue 编号")
            check("plan")
            if job.get("state") in ("fixing","publishing","done"):
                raise HTTPException(409,"该 Issue 已在修复或已提交 PR，请查看关联任务")
            try:
                if job.get("pr"):
                    flow.revision_head(project,i,job["pr"])
                info=flow.api.issue(project,i)
            except GatewayError:
                raise HTTPException(409,"无法核对 Issue 或原 PR 分支，请检查权限及最新提交")
            if not isinstance(info,dict) or not info.get("title") or info.get("state") in ("closed","close"):
                raise HTTPException(409,"Issue 不存在或已关闭")
            return dict(issue=i,plan=job.get("plan_id",""),pr=job.get("pr",""),title=str(info["title"])[:200],project=project)
        if a.publish and (private or a.action!="plan"):
            raise HTTPException(400,"只允许同步关联 Issue 的请求")
        if a.action!="approve" and not a.text.strip():
            raise HTTPException(400,"请填写任务内容")
        if private and a.action!="ask":
            raise HTTPException(400,"修复任务需要关联 GitCode Issue")
        if a.action=="approve" and (job.get("state")!="waiting_approval" or not a.plan or a.plan!=job.get("plan_id")):
            raise HTTPException(409,"方案已变化，请刷新确认")
        if a.action=="plan" and a.plan!=job.get("plan_id",""):
            raise HTTPException(409,"已有新方案，请刷新后再调整")
        if job.get("state") in ("fixing","publishing","done"):
            raise HTTPException(409,"当前阶段不接受新指令")
        check("fix" if a.action=="approve" else "plan" if a.action=="plan" else job.get("mode","consult"))
        text=a.text.strip()
        reference=issue_reference(text,project) if private else None
        if forced and reference and forced!=reference:
            raise HTTPException(409,"请在首页切换到其他 Issue")
        reference=forced or reference
        if not private:
            text="@"+env("BOT_LOGIN","ai-bot")+" "+(
                "/fix "+a.plan if a.action=="approve" else ("/plan " if a.action=="plan" else "")+text)
        event=dict(project=project,actor=actor,issue=i,kind="workspace" if private else "note",
                   text=text,origin="workbench")
        if a.publish:
            event["public_note"]=a.text.strip()
            event["previous_id"]=a.plan
            if job.get("pr"):
                event["revision"]=job["pr"]
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            key=project+":web:"+actor+":"+a.nonce
            prior=c.execute("SELECT payload FROM events WHERE id=?",(key,)).fetchone()
            if prior:
                return {"task":json.loads(prior[0])["issue"]}
            if a.action=="plan":
                current=c.execute("SELECT plan_id,state,pr FROM jobs WHERE project=? AND issue=?",(project,i)).fetchone()
                if current and (current["plan_id"]!=a.plan or current["state"] in ("done","fixing","publishing") or current["pr"]!=job.get("pr","")):
                    raise HTTPException(409,"修复进度已变化，请刷新后核对")
            if private and a.task and not forced and not c.execute("SELECT 1 FROM wb_meta WHERE project=? AND issue=? AND owner=?",(project,i,actor)).fetchone():
                raise HTTPException(404)
            chat=(i if private else a.chat)
            if a.chat and not c.execute("SELECT 1 FROM wb_meta WHERE project=? AND issue=? AND owner=?",(project,a.chat,actor)).fetchone():
                raise HTTPException(404)
            if chat:
                bound=c.execute("SELECT number FROM wb_links WHERE project=? AND owner=? AND chat=?",(project,actor,chat)).fetchone()
                if private and not reference:
                    prev=c.execute("""SELECT json_extract(payload,'$.reference') FROM events
                        WHERE json_extract(payload,'$.project')=? AND json_extract(payload,'$.issue')=?
                        AND json_extract(payload,'$.actor')=? AND state='done'
                        ORDER BY rowid DESC LIMIT 1""",(project,i,actor)).fetchone()
                    reference=bound[0] if bound else prev[0] if prev else None
                number=reference if private else i
                if number:
                    known=c.execute("SELECT chat FROM wb_links WHERE project=? AND owner=? AND number=?",(project,actor,number)).fetchone()
                    if private:
                        if known:
                            chat=known[0]
                        elif bound and bound[0]!=number:
                            chat="w-"+sha(actor+a.nonce)[:24]
                        event["issue"]=i=chat
                    elif (bound and bound[0]!=number) or (known and known[0]!=chat):
                        raise HTTPException(409,"会话与 Issue 不一致，请从目标 Issue 继续")
                    c.execute("INSERT OR IGNORE INTO wb_links VALUES(?,?,?,?)",(project,actor,number,chat))
            if private:
                event["reference"]=reference
            if c.execute("""SELECT 1 FROM events WHERE state IN ('running','queued') AND
                 json_extract(payload,'$.project')=? AND json_extract(payload,'$.issue')=?""",(project,i)).fetchone():
                raise HTTPException(409,"任务执行中，请稍后再试")
            c.execute("INSERT INTO events(id,payload) VALUES(?,?)",(key,json.dumps(event)))
            c.execute("""INSERT INTO wb_meta VALUES(?,?,?,?,?) ON CONFLICT(project,issue)
                     DO UPDATE SET updated=excluded.updated""",(project,i,actor if private else "",text[:70] if private else "Issue #"+i,time.time()))
        return {"task":i}


def private_task(db,flow,event):
    p,i,actor=event["project"],event["issue"],event["actor"]
    if p!=env("PROJECT","demo/issue-agent") or actor!=env("WORKBENCH_LOGIN") or not env("WORKBENCH_KEY_SHA256") or not flow.actor_decision(p,actor,"consult")[0]:
        raise GatewayError("Workspace task authorization failed")
    with db.conn() as c:
        m=c.execute("SELECT title FROM wb_meta WHERE project=? AND issue=? AND owner=?",(p,i,actor)).fetchone()
        rows=c.execute("SELECT author,body FROM wb_history WHERE project=? AND issue=? ORDER BY id DESC LIMIT 16",(p,i)).fetchall()
    if not m:
        raise GatewayError("Workspace task unavailable")
    db.record(p,i,actor,event["text"])
    db.save(p,i,state="analyzing",mode="consult")
    history=[dict(author=r[0],body=r[1][:2000]) for r in reversed(rows)]
    context=dict(title=m[0],body="",latest=event["text"],comments=history,approved_plan="")
    number=event.get("reference")
    if number:
        try:
            source=read_issue_context(flow,p,number)
        except GatewayError as exc:
            reason={403:"机器人没有读取权限",404:"编号不存在或机器人不可见",401:"机器人凭证失效"}.get(exc.http_status,"GitCode 读取失败，请检查 CLI 和网关日志")
            db.record(p,i,"GitCode",f"未能完整读取 {p} #{number}，{reason}。本次未调用模型，请核对编号或权限后重试。")
            db.save(p,i,state="needs_info",mode="consult")
            return
        linked=db.job(p,number) or {}
        context["repair_task"]={k:linked.get(k,"") for k in ("state","plan","plan_id","pr")}
        label=f"#{number} · {source['title']}"
        db.record(p,i,"GitCode",f"已读取 {p} {label}（{source['state']}），本次获取 {len(source['comments'])} 条评论。仅在工作台回答。",label[:160])
        context.update(title=label,body=source["body"],comments=source["comments"],
                       project=p,issue_number=number,issue_state=source["state"],workspace_history=history,
                       latest="请以本轮读取的 Issue 原文、评论与当前仓库为依据，区分历史回复与可验证事实。用户请求："+event["text"])
    reader=None
    if env("WORKBENCH_READ_TOOLS","1")=="1" and not flow.api.mock:
        from gitcode_tools import Reader
        def report(message):
            logging.getLogger("uvicorn.error").info("Workbench task=%s phase=gitcode_read %s",i,message)
            db.record(p,i,"GitCode",message)
        reader=Reader(flow.api,p,env("BASE_BRANCH","main"),
                      lambda:flow.actor_decision(p,actor,"consult")[0],report)
        context["project"]=p
    extras=installed_skills.active(db,p,actor) if env("SKILLS_ENABLED","1")=="1" else []
    result=flow.runner.execute(p,"consult",context,issue=i,reader=reader,private_skills=extras)
    if extras and result.get("loaded_skills"):
        db.record(p,i,"Skills","本轮已加载："+"、".join(result["loaded_skills"]))
    db.record(p,i,"Agent",result["reply"])
    db.save(p,i,state="needs_info" if result.get("outcome")=="clarify" else "answered")
