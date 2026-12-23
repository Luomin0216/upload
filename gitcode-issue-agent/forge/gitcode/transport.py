"""Isolated Git transport and credential setup."""
import os
import re
import shlex
import subprocess
from forge.config import GatewayError, PROJECT_RE, env
from pathlib import Path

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
