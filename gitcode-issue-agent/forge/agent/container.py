"""Bounded Docker execution and private diagnostics."""
import logging
import os
import re
import subprocess
import time
from forge.config import GatewayError, env
from pathlib import Path

logger = logging.getLogger("uvicorn.error")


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
