import json, logging, re, threading, time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from forge.agent.executor import AgentRunner
from forge.config import GatewayError, PROJECT_RE, auth_mode, env
from forge.gitcode.client import GitCode
from forge.gitcode.transport import git_protocol, ssh_key_path
from forge.issues.events import normalize, signature_valid
from forge.issues.workflow import Workflow
from forge.storage import DB
from forge.workbench.api import install
from forge.workbench.chat import private_task
from forge.workbench.progress import Progress

mock=env("MODE","mock")=="mock"
if env("MODE","mock") not in {"mock","real"}: raise RuntimeError("MODE must be mock or real")
secret=env("WEBHOOK_SECRET")
if len(secret)<32 or secret.startswith("replace-"): raise RuntimeError("Set a random WEBHOOK_SECRET (at least 32 characters)")
authorization=auth_mode()
if not mock:
    required=["PROJECT","BASE_BRANCH","BOT_LOGIN","GITCODE_TOKEN","LLM_API_KEY","LLM_BASE_URL","LLM_MODEL"]
    if authorization=="allowlist":
        required+=["TRIGGER_USERS","APPROVER_USERS"]
    for k in required:
        if not env(k): raise RuntimeError("Missing "+k)
    if git_protocol()=="https" and not env("GITCODE_GIT_USER"): raise RuntimeError("Missing GITCODE_GIT_USER")
    if git_protocol()=="ssh": ssh_key_path()
    if not PROJECT_RE.fullmatch(env("PROJECT")): raise RuntimeError("Invalid PROJECT")
    if not re.fullmatch(r"[a-zA-Z0-9_.][a-zA-Z0-9_./-]*",env("BASE_BRANCH")): raise RuntimeError("Invalid BASE_BRANCH")
db=DB(Path(env("DATA_DIR","./data"))/"state.db")
workflow=Workflow(db,GitCode(db,mock),AgentRunner(mock))
stop=threading.Event()
logger=logging.getLogger("uvicorn.error")

def worker():
    db.recover()
    logger.info("Issue worker ready mode=%s auth_mode=%s", "mock" if mock else "real", authorization)
    while not stop.is_set():
        row=db.claim()
        if not row:
            stop.wait(.25); continue
        started=time.monotonic()
        try:
            event=json.loads(row["payload"])
            progress.begin(event)
            # Only validated routing identifiers; never log issue/comment bodies.
            logger.info("Event running kind=%s project=%s issue=%s pr=%s",
                        event.get("kind"), event.get("project"), event.get("issue", "-"), event.get("pr", "-"))
            if event.get("origin")=="workbench" and (event["actor"]!=env("WORKBENCH_LOGIN") or not env("WORKBENCH_KEY_SHA256")):
                raise GatewayError("Workbench operator changed")
            if event["kind"]=="workspace":
                private_task(db,workflow,event)
            else:
                workflow.process(event)
            db.finish(row["id"])
            logger.info("Event done kind=%s project=%s issue=%s pr=%s elapsed=%.1fs",
                        event.get("kind"), event.get("project"), event.get("issue", "-"), event.get("pr", "-"),
                        time.monotonic()-started)
        except GatewayError as ex:
            # Only explicitly sanitized, gateway-owned diagnostic messages are persisted.
            db.finish(row["id"],str(ex))
            logger.warning("Workflow failed after %.1fs: %s", time.monotonic()-started, ex)
        except Exception as ex:
            # Don't leak tokens, URLs or raw model/tool logs.
            db.finish(row["id"],type(ex).__name__+": execution failed; inspect local configuration and reconcile any writes")
            logger.warning("Workflow failed after %.1fs: %s (inspect local state)", time.monotonic()-started, type(ex).__name__)

@asynccontextmanager
async def lifespan(app):
    stop.clear()
    logger.addHandler(progress)
    thread=threading.Thread(target=worker,daemon=True)
    thread.start()
    yield
    stop.set()
    logger.removeHandler(progress)
app=FastAPI(title="GitCode Issue Agent MVP",lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

@app.get("/health")
def health(): return {"status":"ok","mode":"mock" if mock else "real"}

@app.post("/webhook/gitcode",status_code=202)
async def hook(req:Request):
    # Limit body while receiving it; verify raw bytes before JSON parsing.
    data=bytearray()
    async for chunk in req.stream():
        data.extend(chunk)
        if len(data)>1_000_000: raise HTTPException(413,"payload too large")
    raw=bytes(data)
    if not signature_valid(raw,req.headers,secret): raise HTTPException(401,"invalid signature")
    try:
        payload=json.loads(raw); event=normalize(payload)
    except (ValueError,KeyError,TypeError,AttributeError): raise HTTPException(400,"invalid event")
    if not event:
        logger.info("Webhook ignored reason=unsupported_event")
        return {"accepted":False}
    if event["project"]!=env("PROJECT","demo/issue-agent"):
        logger.info("Webhook ignored reason=project_not_configured")
        return {"accepted":False}
    # Stable entity IDs avoid repeating a new-issue or comment action after webhook retries.
    if event["kind"]=="note": key=event["project"]+":note:"+event["comment_id"]
    elif event["kind"]=="open": key=event["project"]+":open:"+event["issue"]
    else: key=event["project"]+":merge:"+event["pr"]
    accepted=bool(db.enqueue(key,event))
    logger.info("Webhook %s kind=%s project=%s issue=%s pr=%s",
                "queued" if accepted else "duplicate", event["kind"], event["project"],
                event.get("issue", "-"), event.get("pr", "-"))
    return {"accepted":accepted}

progress=Progress(db)
install(app,db,workflow,mock)
