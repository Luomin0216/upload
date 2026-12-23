"""Configuration, basic validation and gateway errors."""
import hashlib
import os
import re
from dotenv import load_dotenv

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if os.getenv("FORGE_SKIP_DOTENV") != "1":
    load_dotenv(ROOT / ".env")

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
