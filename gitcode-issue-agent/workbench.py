"""Single-operator workbench for the existing single-project worker."""
import hmac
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
    action: str = Field(pattern="^(ask|plan|approve)$")
    text: str = Field(default="", max_length=3500)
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


def install(app, db, flow, mock):
    actor = env("WORKBENCH_LOGIN")
    digest = env("WORKBENCH_KEY_SHA256")
    project = env("PROJECT","demo/issue-agent")
    if not actor_valid(actor) or actor == env("BOT_LOGIN","ai-bot") or not re.fullmatch("[0-9a-f]{64}",digest):
        return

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
                    tasks[r["issue"]]["state"]=r["state"]
        return dict(actor=actor,role=lease[1],auth=auth_mode(),project=project,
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
        job=db.job(project,task) or {}
        messages=[dict(r) for r in reversed(rows)]
        seen={r["body"] for r in messages if r["author"]=="Agent"}
        return dict(phases=[dict(r) for r in reversed(phases)],plan=job.get("plan",""),plan_id=job.get("plan_id",""),
            messages=[dict(author="Agent",body=r["body"]) for r in reversed(old) if r["body"] not in seen]+messages)

    @app.post(PREFIX+"/api/actions",status_code=202)
    def submit(a:Action):
        i=a.task or "w-"+sha(actor+a.nonce)[:24]
        private=i.startswith("w-")
        if not re.fullmatch(r"[1-9][0-9]{0,15}|w-[0-9a-f]{24}",i):
            raise HTTPException(400,"Issue 编号不正确")
        job=db.job(project,i) or {}
        if a.action!="approve" and not a.text.strip():
            raise HTTPException(400,"请填写任务内容")
        if private and a.action!="ask":
            raise HTTPException(400,"修复任务需要关联 GitCode Issue")
        if a.action=="approve" and (job.get("state")!="waiting_approval" or not a.plan or a.plan!=job.get("plan_id")):
            raise HTTPException(409,"方案已变化，请刷新确认")
        if job.get("state") in ("fixing","publishing","waiting_merge","done"):
            raise HTTPException(409,"当前阶段不接受新指令")
        check("fix" if a.action=="approve" else "plan" if a.action=="plan" else job.get("mode","consult"))
        text=a.text.strip()
        if not private:
            if a.action=="ask" and text.startswith("/"):
                raise HTTPException(400,"请使用操作按钮切换阶段")
            text="@"+env("BOT_LOGIN","ai-bot")+" "+(
                "/fix "+a.plan if a.action=="approve" else ("/plan " if a.action=="plan" else "")+text)
        event=dict(project=project,actor=actor,issue=i,kind="workspace" if private else "note",
                   text=text,origin="workbench")
        with db.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            key=project+":web:"+actor+":"+a.nonce
            prior=c.execute("SELECT payload FROM events WHERE id=?",(key,)).fetchone()
            if prior:
                return {"task":json.loads(prior[0])["issue"]}
            if private and a.task and not c.execute("SELECT 1 FROM wb_meta WHERE project=? AND issue=? AND owner=?",(project,i,actor)).fetchone():
                raise HTTPException(404)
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
    result=flow.runner.execute(p,"consult",dict(title=m[0],body="",latest=event["text"],
        comments=[dict(author=r[0],body=r[1][:2000]) for r in reversed(rows)],approved_plan=""),issue=i)
    db.record(p,i,"Agent",result["reply"])
    db.save(p,i,state="needs_info" if result.get("outcome")=="clarify" else "answered")
