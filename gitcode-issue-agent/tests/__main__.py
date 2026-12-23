"""Run only offline regression suites, ignoring the operator's deployment config."""
import os
from pathlib import Path
import sys
import unittest


def main():
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    for key in list(os.environ):
        if key.startswith(("GITCODE_", "WORKBENCH_", "LLM_", "AGENT_")):
            os.environ.pop(key)
    os.environ.update(
        FORGE_SKIP_DOTENV="1", MODE="mock", AUTH_MODE="allowlist",
        BASE_BRANCH="main", PROJECT="demo/issue-agent", BOT_LOGIN="ai-bot",
        SKILLS_ENABLED="1", TRIGGER_USERS="alice", APPROVER_USERS="alice",
    )
    suite = unittest.TestSuite()
    for group in ("unit", "integration"):
        suite.addTests(unittest.TestLoader().discover(f"tests/{group}", top_level_dir="."))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == "__main__":
    sys.exit(main())
