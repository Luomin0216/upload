"""Offline verification of the actual runner image's SDK Skill integration."""
import os
import subprocess
import tempfile
from pathlib import Path
from dotenv import load_dotenv
from forge.skills.profiles import snapshot_profile

load_dotenv()
IMAGE = os.environ.get("AGENT_IMAGE", "gitcode-issue-agent-runner:local")
CHECK = """
import json, sys
from pathlib import Path
sys.path.insert(0, "/opt")
from runner import build_skill_context
from openhands.sdk import AgentContext
from openhands.sdk.context import Skill
from openhands.sdk.skills import load_skills_from_dir
for mode in ("consult", "plan", "fix"):
    root = Path("/input/skill-check") / mode
    profile = json.loads((root / "profile.json").read_text())
    ctx, names = build_skill_context(profile, root, load_skills_from_dir, Skill, AgentContext)
    assert names == profile["names"]
    assert [s.name for s in ctx.skills] == names
    assert all(s.trigger is None and not getattr(s, "is_agentskills_format", False) for s in ctx.skills)
    print("SKILL PROFILE OK:", mode, ", ".join(names), flush=True)
"""

def main():
    with tempfile.TemporaryDirectory(prefix="issue-skill-smoke-") as tmp:
        root = Path(tmp)
        root.chmod(0o755)
        for mode in ("consult", "plan", "fix"):
            snapshot_profile(mode, root / mode)
        subprocess.run([
            "docker", "run", "--rm", "--network", "none", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--read-only",
            "--tmpfs", "/tmp:rw,nosuid,size=256m",
            "--mount", f"type=bind,src={root},dst=/input/skill-check,readonly",
            "-e", "OPENHANDS_SUPPRESS_BANNER=1",
            "--entrypoint", "python", IMAGE, "-c", CHECK,
        ], check=True, timeout=90)
    print("SKILL SDK SMOKE TEST PASSED (no model call, no GitCode writes)")


if __name__ == "__main__":
    main()
