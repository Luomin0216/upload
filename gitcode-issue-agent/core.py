"""Trusted gateway; all remote writes are performed here, not by Agent."""
import hashlib, hmac, json, logging, os, re, shlex, shutil, sqlite3, subprocess, sys, tempfile, time, uuid
from pathlib import Path
from urllib.parse import quote, urlencode
from dotenv import load_dotenv
from skill_profiles import SkillProfileError, snapshot_profile
from project_auth import (actor_valid, membership_confirmed, project_role, role_allows,
                          PermissionResponseError)
from comment_renderer import (render_answer, render_clarify, render_plan, render_blocked,
                              render_pr_created, render_merged)
load_dotenv()
logger=logging.getLogger("uvicorn.error")
PROJECT_RE = re.compile(r"^[\w.-]+/[\w.-]+$", re.ASCII)
DIGITS = re.compile(r"^[0-9]+$")
def env(name,default=""): return os.environ.get(name,default)
def users(name): return {s.strip() for s in env(name).split(",") if s.strip()}
def safe_number(v):
    v=str(v)
    if not DIGITS.fullmatch(v): raise ValueError("invalid issue or PR number")
    return v
class GatewayError(RuntimeError):
    """Only controlled, credential-free diagnostic messages may use this type."""
    def __init__(self, message, http_status=None):
        super().__init__(message)
        self.http_status = http_status

def auth_mode():
    mode=env("AUTH_MODE","allowlist").strip()
    if mode not in {"allowlist","project"}:
        raise GatewayError("AUTH_MODE must be allowlist or project")
    return mode

def sha(text): return hashlib.sha256(text.encode()).hexdigest()
def signature_valid(body, headers, secret):
    sig=headers.get("x-gitcode-signature-256","")
    expected="sha256="+hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig,expected)
def normalize(payload):
    kind=payload.get("object_kind") or payload.get("event_type")
    a=payload.get("object_attributes") or {}
    project=(payload.get("project") or {}).get("path_with_namespace","")
    actor=(payload.get("user") or {}).get("username","")
    if not PROJECT_RE.fullmatch(project): return None
    if kind=="issue" and a.get("action")=="open":
        return {"kind":"open","project":project,"actor":actor,"issue":safe_number(a["iid"]),"labels":[x.get("title",x.get("name","")) if isinstance(x,dict) else str(x) for x in payload.get("labels",[])]}
    if kind=="note" and a.get("noteable_type")=="Issue" and not a.get("system"):
        issue=payload.get("issue") or {}
        return {"kind":"note","project":project,"actor":actor,"issue":safe_number(issue["iid"]),"text":a.get("note",""),"comment_id":str(a["id"])}
    if kind=="merge_request" and a.get("action")=="merge":
        return {"kind":"merged","project":project,"actor":actor,"pr":safe_number(a["iid"])}
    return None

class DB:
    def __init__(self,path):
        self.path=str(path); Path(path).parent.mkdir(parents=True,exist_ok=True)
        with self.conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS wb_progress(id INTEGER PRIMARY KEY,project TEXT,issue TEXT,phase TEXT,created REAL);
            CREATE INDEX IF NOT EXISTS wb_phase ON wb_progress(project,issue,id);
            CREATE TABLE IF NOT EXISTS wb_meta(project TEXT,issue TEXT,owner TEXT,title TEXT,updated REAL,PRIMARY KEY(project,issue));
            CREATE TABLE IF NOT EXISTS wb_history(id INTEGER PRIMARY KEY,project TEXT,issue TEXT,author TEXT,body TEXT,created REAL);
            CREATE INDEX IF NOT EXISTS wb_trace ON wb_history(project,issue,id);
            CREATE TABLE IF NOT EXISTS wb_links(project TEXT,owner TEXT,number TEXT,chat TEXT,PRIMARY KEY(project,owner,number),UNIQUE(project,owner,chat));
            CREATE TABLE IF NOT EXISTS plan_versions(project TEXT,issue TEXT,plan_id TEXT,plan TEXT,created REAL,PRIMARY KEY(project,issue,plan_id));
            CREATE TABLE IF NOT EXISTS bot_heads(project TEXT,issue TEXT,pr TEXT,head TEXT,PRIMARY KEY(project,issue));
            CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,payload TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'queued',error TEXT);
            CREATE TABLE IF NOT EXISTS jobs(project TEXT,issue TEXT,state TEXT,mode TEXT,plan TEXT DEFAULT '',plan_id TEXT DEFAULT '',base_sha TEXT DEFAULT '',issue_hash TEXT DEFAULT '',pr TEXT DEFAULT '', PRIMARY KEY(project,issue));
            INSERT OR IGNORE INTO plan_versions SELECT project,issue,plan_id,plan,0 FROM jobs WHERE plan_id!='';
            CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY,project TEXT,issue TEXT,body TEXT);
            """)
    def record(self,p,i,author,body,title=None):
        with self.conn() as c:
            now=time.time()
            c.execute("""INSERT INTO wb_meta VALUES(?,?,?,?,?) ON CONFLICT(project,issue)
                       DO UPDATE SET updated=excluded.updated,title=COALESCE(?,wb_meta.title)""",(p,i,"",title or "Issue #"+i,now,title))
            c.execute("INSERT INTO wb_history(project,issue,author,body,created) VALUES(?,?,?,?,?)",(p,i,author,body,now))
    def conn(self):
        c=sqlite3.connect(self.path,timeout=20); c.row_factory=sqlite3.Row; return c
    def enqueue(self,key,event):
        with self.conn() as c:
            return c.execute("INSERT OR IGNORE INTO events(id,payload) VALUES(?,?)",(key,json.dumps(event))).rowcount
    def claim(self):
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r=c.execute("SELECT * FROM events WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if r: c.execute("UPDATE events SET state='running' WHERE id=?",(r["id"],))
            return dict(r) if r else None
    def finish(self,key,error=None):
        with self.conn() as c: c.execute("UPDATE events SET state=?,error=? WHERE id=?",("failed" if error else "done",error,key))
    def recover(self):
        with self.conn() as c: c.execute("UPDATE events SET state='failed',error='Interrupted; reconcile remote writes before retrying' WHERE state='running'")
    def job(self,p,i):
        with self.conn() as c:
            r=c.execute("SELECT * FROM jobs WHERE project=? AND issue=?",(p,i)).fetchone()
            return dict(r) if r else None
    def save(self,p,i,**fields):
        allowed={"state","mode","plan","plan_id","base_sha","issue_hash","pr"}
        if not fields.keys()<=allowed: raise ValueError("bad fields")
        with self.conn() as c:
            c.execute("INSERT OR IGNORE INTO jobs(project,issue,state,mode) VALUES(?,?,'new','consult')",(p,i))
            if fields.get("plan_id") and fields.get("plan"):
                c.execute("INSERT OR IGNORE INTO plan_versions VALUES(?,?,?,?,?)",(p,i,fields["plan_id"],fields["plan"],time.time()))
            if fields:
                c.execute("UPDATE jobs SET "+",".join(k+"=?" for k in fields)+" WHERE project=? AND issue=?",(*fields.values(),p,i))
    def by_pr(self,p,pr):
        with self.conn() as c:
            r=c.execute("SELECT * FROM jobs WHERE project=? AND pr=?",(p,pr)).fetchone()
            return dict(r) if r else None
    def log(self,p,i,text):
        with self.conn() as c: c.execute("INSERT INTO outbox(project,issue,body) VALUES(?,?,?)",(p,i,text))
    def status(self):
        with self.conn() as c:
            return {t:[dict(r) for r in c.execute("SELECT * FROM "+t)] for t in ["events","jobs","outbox"]}

class GitCode:
    """GitCode CLI transport only. The gateway, not the sandbox, owns the token."""
    def __init__(self, db, mock):
        self.db = db
        self.mock = mock
        self.token = env("GITCODE_TOKEN")

    def executable(self):
        # Prefer the pinned CLI installed next to this project's Python interpreter.
        configured = env("GITCODE_CLI")
        local = Path(sys.executable).parent / "gitcode"
        path = shutil.which(configured) if configured else (str(local) if local.is_file() and os.access(local, os.X_OK) else shutil.which("gitcode"))
        if not path:
            raise GatewayError("GitCode CLI not installed: install gitcode-cli==0.12.0 in .venv")
        return os.path.abspath(path)

    def run(self, args, operation, data=None):
        if not self.token:
            raise GatewayError("GITCODE_TOKEN is missing")
        # No shell, no ambient model keys, no cached CLI account or repository config.
        # Credentials travel only in the process environment; body goes through stdin.
        cmd = [self.executable(), "--no-interactive", "--no-update-check", *args]
        with tempfile.TemporaryDirectory(prefix="gitcode-cli-") as work:
            clean = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
            clean.update(HOME=work, XDG_CONFIG_HOME=work, GC_TOKEN=self.token,
                         GITCODE_TOKEN=self.token, CI="true", GC_NO_UPDATE_CHECK="1")
            try:
                result = subprocess.run(cmd, cwd=work, env=clean, input=data or b"",
                                        capture_output=True, timeout=60, check=False)
            except (subprocess.SubprocessError, OSError):
                raise GatewayError(f"GitCode CLI {operation} failed or timed out; verify remote state before retrying") from None
        if result.returncode:
            # CLI stderr may contain a URL, token or response body. Never propagate it verbatim.
            raw = result.stderr.decode("utf-8", "replace")
            status = re.search(r"(?i)\b(?:HTTP(?: status)?[: ]+|status(?: code)?[: =]+)([45]\d\d)\b|\b(40[0134]|409|422|429|5\d\d)\s+(?:Forbidden|Unauthorized|Not Found|Conflict|Unprocessable|Too Many|Internal Server|Bad Gateway|Service Unavailable|Gateway Timeout)", raw)
            code = next((x for x in status.groups() if x), "") if status else ""
            detail = f"HTTP {code}" if code else f"exit {result.returncode}"
            if result.returncode == 4 and not code:
                detail += " (authentication/authorization failure)"
            raise GatewayError(f"GitCode CLI {operation} failed: {detail}; verify remote state before retrying", http_status=int(code) if code else None)
        try:
            return json.loads(result.stdout) if result.stdout.strip() else {}
        except (ValueError, UnicodeError):
            raise GatewayError(f"GitCode CLI {operation} returned invalid JSON; verify remote state before retrying") from None

    def call(self, method, path, body=None, params=None):
        # Generic CLI command preserves native JSON fields and issue-linked draft PR options.
        endpoint = path.lstrip("/") + ("?" + urlencode(params) if params else "")
        args = ["api", endpoint, "--method", method]
        if body is not None:
            args += ["--header", "Content-Type: application/json", "--input", "-"]
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        return self.run(args, method + " " + path, data)

    def repo(self, p):
        if not PROJECT_RE.fullmatch(p):
            raise ValueError("invalid GitCode project")
        return "/repos/" + "/".join(quote(x, safe="") for x in p.split("/"))

    def whoami(self):
        return self.call("GET", "/user")

    def repo_info(self, p):
        return self.call("GET", self.repo(p))

    def member_permission(self, p, actor):
        """Confirm project membership separately from the permission record."""
        if not actor_valid(actor):
            raise GatewayError("Invalid triggering user identifier")
        if self.mock:
            # Simulated roles only: no real platform calls in MODE=mock.
            if actor in users("APPROVER_USERS"):
                return {"login":actor,"permission":"admin"}
            if actor in users("TRIGGER_USERS"):
                return {"login":actor,"permission":"push"}
            return None
        endpoint = self.repo(p) + "/collaborators/" + quote(actor, safe="")
        try:
            member = self.call("GET", endpoint)
        except GatewayError as ex:
            if ex.http_status == 404:
                return None
            raise
        try:
            if not membership_confirmed(member, actor):
                return None
        except PermissionResponseError as ex:
            raise GatewayError(str(ex) + "; authorization denied") from None
        try:
            return self.call("GET", endpoint + "/permission")
        except GatewayError as ex:
            if ex.http_status == 404:
                return None
            raise

    def issue(self, p, i):
        if self.mock:
            return {"title":"示例缺陷" if i=="2" else "使用咨询","body":"空描述触发异常" if i=="2" else "如何使用项目？","state":"open"}
        return self.call("GET", self.repo(p) + "/issues/" + safe_number(i))

    def comments(self, p, i):
        if self.mock:
            return []
        return self.call("GET", self.repo(p) + "/issues/" + safe_number(i) + "/comments", params={"per_page":40,"order":"desc"})

    def comment(self, p, i, text):
        logger.info("Issue %s#%s phase=write_comment", p, i)
        if not self.mock:
            self.repo(p)  # validate the explicit target repository
            self.run(["issue", "comment", safe_number(i), "-R", p, "--body-file", "-", "--json"],
                     "issue comment", text.encode("utf-8"))
        self.db.log(p, i, text)
        self.db.record(p,i,"Agent",text)
        logger.info("Issue %s#%s phase=comment_written", p, i)

    def create_pr(self, p, i, branch, body):
        logger.info("Issue %s#%s phase=create_pr", p, i)
        if self.mock:
            return {"number":128,"html_url":"mock://pull/128"}
        i = safe_number(i)
        # The typed pr create command lacks the native Issue association/auto-close flags in v0.12.0.
        return self.call("POST", self.repo(p) + "/pulls", {"title":f"fix: issue #{i}","head":branch,"base":env("BASE_BRANCH","main"),"body":body,"draft":True,"inner_issue_nums":i,"close_related_issue":True})

    def verify_pr(self,p,i,pr,head):
        if self.mock:
            return
        item=self.call("GET",self.repo(p)+"/pulls/"+safe_number(pr))
        source=item.get("head") or {}
        target=item.get("base") or {}
        if (item.get("state")!="open" or item.get("merged") or source.get("ref")!="ai/issue-"+i
            or source.get("sha")!=head or not re.fullmatch("[0-9a-f]{40}",head)
            or target.get("ref")!=env("BASE_BRANCH","main")
            or any((b.get("repo") or {}).get("full_name")!=p for b in (source,target))):
            raise GatewayError("Cannot verify open bot PR and unchanged head; reconcile manually")

    def merged(self, p, pr):
        return self.mock or self.call("GET", self.repo(p) + "/pulls/" + safe_number(pr)).get("state") == "merged"

def git_protocol():
    protocol = env("GITCODE_GIT_PROTOCOL", "https").lower()
    if protocol not in {"https", "ssh"}:
        raise GatewayError("GITCODE_GIT_PROTOCOL must be https or ssh")
    return protocol

def git_remote(project):
    if not PROJECT_RE.fullmatch(project):
        raise GatewayError("Invalid GitCode project")
    if git_protocol() == "ssh":
        return "git@gitcode.com:" + project + ".git"
    return "https://gitcode.com/" + project + ".git"

def ssh_key_path():
    path = Path(env("GITCODE_SSH_KEY", "~/.ssh/gitcode-issue-agent")).expanduser().resolve()
    if not path.is_file() or not os.access(path, os.R_OK):
        raise GatewayError("GitCode SSH private key is missing or unreadable")
    if path.stat().st_mode & 0o077:
        raise GatewayError("GitCode SSH private key permissions must be 0600 or stricter")
    return path

def git_error_detail(exc):
    # Never include Git stderr, URL, remote responses or credentials verbatim.
    raw = (exc.stderr or b"").decode("utf-8", "replace").lower()
    status = re.search(r"(?:returned error:|http(?: status)?[: ]+)\s*([45]\d\d)", raw)
    if status:
        return "HTTP " + status.group(1)
    for needles, label in [
        (("permission denied (publickey)",), "SSH public key rejected"),
        (("host key verification failed", "remote host identification has changed"), "SSH host identity verification failed"),
        (("authentication failed", "could not read username", "could not read password"), "HTTPS authentication failed"),
        (("could not resolve host", "could not resolve hostname"), "DNS resolution failed"),
        (("connection timed out", "operation timed out", "failed to connect"), "network connection failed or timed out"),
        (("connection refused",), "network connection refused"),
        (("remote branch", "couldn't find remote ref", "not found in upstream"), "target branch/ref not found"),
    ]:
        if any(x in raw for x in needles):
            return label
    if exc.returncode == 2:
        return "exit 2 (requested ref may not exist)"
    return "exit " + str(exc.returncode)

def run_git(cwd, *args, auth=False, **kwargs):
    e = dict(os.environ)
    # Do not inherit user git config or allow repository hooks to execute.
    e.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0")
    for key in list(e):
        if key.startswith(("GIT_CONFIG_", "GIT_TRACE")) and key not in {"GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL"}:
            e.pop(key, None)
    for key in ("GIT_SSH_COMMAND", "GIT_SSH", "GIT_CURL_VERBOSE", "GIT_SSL_NO_VERIFY"):
        e.pop(key, None)
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never"]
    protocol = git_protocol() if auth else None
    if protocol == "https":
        import base64
        cred = base64.b64encode(f'{env("GITCODE_GIT_USER")}:{env("GITCODE_TOKEN")}'.encode()).decode()
        e.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://gitcode.com/.extraHeader",
                 GIT_CONFIG_VALUE_0="Authorization: Basic " + cred)
    elif protocol == "ssh":
        # Explicit key, trusted known_hosts; never pass SSH key or paths to Agent containers.
        key = ssh_key_path()
        e["GIT_SSH_COMMAND"] = shlex.join([
            "ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15", "-i", str(key),
        ])
    op = args[0] if args and args[0] in {"clone","ls-remote","push","rev-parse","archive","apply","diff","checkout"} else "commit"
    try:
        return subprocess.check_output(cmd + list(args), cwd=cwd, env=e, stderr=subprocess.PIPE, timeout=120, **kwargs)
    except subprocess.CalledProcessError as ex:
        raise GatewayError(f"Git {op} ({protocol or 'local'}) failed: {git_error_detail(ex)}; verify permissions, branch and remote state") from None
    except subprocess.TimeoutExpired:
        raise GatewayError(f"Git {op} ({protocol or 'local'}) timed out") from None
    except OSError:
        raise GatewayError(f"Git {op} ({protocol or 'local'}) failed to start") from None

def save_agent_diagnostic(name, raw):
    """Private host-only, bounded failure log; not a public artifact or webhook response."""
    if not re.fullmatch(r"issue-agent-[0-9a-f]{12}", name):
        return "diagnostic unavailable"
    content = (raw or b"").decode("utf-8", "replace")
    # Best-effort exact-secret redaction. Logs can still contain project context.
    for key in ("LLM_API_KEY", "GITCODE_TOKEN", "WEBHOOK_SECRET"):
        secret = env(key)
        if secret:
            content = content.replace(secret, "[REDACTED]")
    encoded = content.encode("utf-8")
    tail = encoded[-256 * 1024:]
    try:
        folder = Path(env("DATA_DIR", "./data")) / "diagnostics"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        path = folder / (name + ".log")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(tail)
        return "private diagnostic: diagnostics/" + path.name
    except OSError:
        return "diagnostic could not be saved"

def run_agent_container(docker, name):
    timeout = int(env("AGENT_TIMEOUT", "600"))
    started = time.monotonic()
    logger.info("Agent phase=container_start container=%s timeout=%ss", name, timeout)
    try:
        result = subprocess.run(docker, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=timeout, check=False)
        raw = result.stdout or b""
        logger.info("Agent phase=container_exit container=%s code=%s elapsed=%.1fs", name, result.returncode, time.monotonic()-started)
        if result.returncode:
            label = {125: "Docker run/start error", 126: "container command not executable",
                     127: "container command missing", 137: "container killed (possibly memory pressure)"}.get(result.returncode, "Agent process error")
            raise GatewayError(f"Agent sandbox exited {result.returncode} ({label}); " + save_agent_diagnostic(name, raw))
        return raw
    except subprocess.TimeoutExpired as ex:
        logger.warning("Agent phase=container_timeout container=%s elapsed=%.1fs", name, time.monotonic()-started)
        raise GatewayError(f"Agent sandbox timed out after {timeout}s; " + save_agent_diagnostic(name, ex.stdout)) from None
    except OSError:
        raise GatewayError("Agent sandbox could not launch Docker; check executable and service permissions") from None
    finally:
        try:
            subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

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
                from gitcode_tools import GUIDE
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
                from gitcode_tools import broker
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
