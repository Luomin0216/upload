"""GitCode API calls through the authenticated CLI."""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from forge.config import GatewayError, PROJECT_RE, env, safe_number, users
from forge.gitcode.permissions import PermissionResponseError, actor_valid, membership_confirmed
from pathlib import Path
from urllib.parse import quote, urlencode

logger = logging.getLogger("uvicorn.error")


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
