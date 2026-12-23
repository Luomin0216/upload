"""Resolve Issue references and run private read-only conversations."""
import logging
import re

from fastapi import HTTPException
from forge.config import GatewayError, env
from forge.skills import installed as installed_skills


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
        from forge.gitcode.broker import Reader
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
