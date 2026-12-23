"""Validate GitCode CLI and optionally send a locally signed test Issue event.

The --trigger option invokes the actual configured Agent and writes a comment
to the chosen consultation Issue. It does not open a PR or approve a fix.
"""
import argparse
import hashlib
import hmac
import json
import time
from pathlib import Path

import httpx

from forge.config import env, safe_number, users
from forge.gitcode.client import GitCode
from forge.storage import DB


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--issue", required=True, help="New consultation Issue number")
    parser.add_argument("--port", type=int, default=8005, help="Local gateway port")
    parser.add_argument("--trigger", action="store_true",
                        help="Send a signed local simulation event and actually reply to the Issue")
    args = parser.parse_args()
    if env("MODE") != "real":
        raise SystemExit("Set MODE=real and complete .env first")
    project = env("PROJECT")
    if not project or not env("GITCODE_TOKEN"):
        raise SystemExit("PROJECT or GITCODE_TOKEN is missing")
    iid = safe_number(args.issue)
    db = DB(Path(env("DATA_DIR", "./data")) / "state.db")
    api = GitCode(db, False)
    print("GitCode CLI:", api.executable())
    identity = api.whoami()
    actor_login = identity.get("login")
    print("Token account:", actor_login)
    if actor_login != env("BOT_LOGIN"):
        raise SystemExit("Token account does not match BOT_LOGIN")
    api.repo_info(project)
    print("GitCode repository read OK")
    issue = api.issue(project, iid)
    comments = api.comments(project, iid)
    print(f"GitCode CLI read OK: {project} issue #{iid}; state={issue.get('state')}; comments returned={len(comments)}")
    actor = (issue.get("user") or {}).get("login")
    print(f"Issue author: {actor}")
    if not args.trigger:
        print("READ-ONLY GITCODE TEST PASSED. Use --trigger only for a test consultation Issue.")
        return
    if not actor or actor not in (users("TRIGGER_USERS") | users("APPROVER_USERS")):
        raise SystemExit("The actual Issue author must be in the configured trigger/approver allowlist")
    if actor == env("BOT_LOGIN"):
        raise SystemExit("Use a human-author Issue, not one created by the bot")
    if issue.get("state") not in {"open", "opened"}:
        raise SystemExit("Choose an open consultation Issue")
    labels = issue.get("labels") or []
    names = {x.get("title", x.get("name", "")) if isinstance(x, dict) else str(x) for x in labels}
    if {"bug", "ai-fix"} & names:
        raise SystemExit("Choose an unlabeled/question Issue, not bug or ai-fix")
    if db.job(project, iid):
        raise SystemExit("This Issue already has a workflow. Create a fresh consultation Issue.")
    secret = env("WEBHOOK_SECRET")
    if len(secret) < 32:
        raise SystemExit("WEBHOOK_SECRET must be configured")
    base = f"http://127.0.0.1:{args.port}"
    # Do not expose Token or signature in output.
    with httpx.Client(base_url=base, trust_env=False, timeout=15) as client:
        health = client.get("/health")
        health.raise_for_status()
        if health.json().get("mode") != "real":
            raise SystemExit("Gateway is not in real mode")
        payload = {
            "object_kind": "issue",
            "project": {"path_with_namespace": project},
            "user": {"username": actor},
            "object_attributes": {"action": "open", "iid": int(iid)},
            "labels": labels,
        }
        raw = json.dumps(payload, ensure_ascii=False).encode()
        sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        response = client.post("/webhook/gitcode", content=raw,
                               headers={"Content-Type": "application/json",
                                        "X-GitCode-Signature-256": sig})
        response.raise_for_status()
        if not response.json().get("accepted"):
            raise SystemExit("Event was already accepted or filtered. Do not reset real data; use a fresh Issue.")
    print("Signed event accepted; waiting for Agent and comment write...", flush=True)
    key = project + ":open:" + iid
    end = time.monotonic() + int(env("AGENT_TIMEOUT", "600")) + 120
    while time.monotonic() < end:
        with db.conn() as c:
            row = c.execute("SELECT state,error FROM events WHERE id=?", (key,)).fetchone()
        if row and row["state"] in {"done", "failed"}:
            job = db.job(project, iid)
            if row["state"] == "failed":
                raise SystemExit("Gateway event failed; inspect host gateway logs and check remote state.")
            if not job or job["state"] not in {"answered", "needs_info"}:
                raise SystemExit("Event ended without a completed consultation. Check .env and workflow state.")
            print("GITCODE CONSULTATION SMOKE TEST PASSED: " + job["state"])
            print("Open the Issue in GitCode and confirm the bot's actual comment.")
            return
        time.sleep(2)
    raise SystemExit("Timed out waiting for the event. Do not replay until remote state is checked.")


if __name__ == "__main__":
    main()
