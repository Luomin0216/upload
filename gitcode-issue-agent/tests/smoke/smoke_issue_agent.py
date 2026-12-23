"""Run the real consultation Agent for an existing Issue without GitCode writes."""
import argparse

from forge.agent.executor import AgentRunner
from forge.config import GatewayError, env, safe_number
from forge.gitcode.client import GitCode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue", required=True, help="Existing Issue number")
    args = parser.parse_args()
    if env("MODE") != "real":
        raise SystemExit("Set MODE=real before running this diagnostic")
    project, iid = env("PROJECT"), safe_number(args.issue)
    api = GitCode(None, False)
    try:
        print("Reading issue and comments via GitCode CLI...", flush=True)
        issue = api.issue(project, iid)
        comments = api.comments(project, iid)
        context = {
            "title": str(issue.get("title", ""))[:4000],
            "body": str(issue.get("body", ""))[:16000],
            "comments": [
                {"author": (c.get("user") or {}).get("login", ""), "body": str(c.get("body", ""))[:2000]}
                for c in comments[:40]
            ],
            "latest": "",
            "approved_plan": "",
        }
        print("Cloning repository and executing consultation Agent (no GitCode writes)...", flush=True)
        result = AgentRunner(False).execute(project, "consult", context, issue=iid)
    except GatewayError as ex:
        raise SystemExit(str(ex)) from None
    print("ISSUE AGENT SMOKE TEST PASSED:", result.get("outcome"))
    print("Skills loaded:", ", ".join(result.get("loaded_skills", [])) or "(none)")
    print("No comment, branch or PR was created.")


if __name__ == "__main__":
    main()
