"""Smoke-test the real SDK/model with a synthetic bug, without GitCode writes."""
import json
import os
import subprocess
import tarfile
import tempfile
import uuid
from pathlib import Path

from dotenv import dotenv_values


def main():
    cfg = dotenv_values(".env")
    env = os.environ.copy()
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        if not cfg.get(key):
            raise RuntimeError(f"Missing {key} in .env")
        env[key] = str(cfg[key])
    secret = env["LLM_API_KEY"]
    image = cfg.get("AGENT_IMAGE") or "gitcode-issue-agent-runner:local"
    timeout = int(cfg.get("AGENT_TIMEOUT") or 600)
    name = "openhands-smoke-" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix="issue-agent-smoke-") as tmp:
        root = Path(tmp)
        (root / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        (root / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n\n"
            "class TestCalc(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n"
        )
        archive = root / "source.tar"
        with tarfile.open(archive, "w") as tar:
            for file in ("calc.py", "test_calc.py"):
                tar.add(root / file, arcname=file)
        req = root / "request.json"
        req.write_text(json.dumps({
            "mode": "fix", "title": "加法计算结果错误",
            "body": "add(2, 3) 应返回 5，但实际返回 -1。",
            "approved_plan": "修复 calc.py 的加法逻辑，不改现有测试；执行 python -m unittest -v。",
            "comments": [],
        }, ensure_ascii=False))
        for file in (archive, req):
            file.chmod(0o644)
        limits = ["--cap-drop=ALL", "--security-opt=no-new-privileges",
                  "--read-only", "--cpus=2", "--memory=3g", "--pids-limit=256"]
        print("Running model / Agent smoke test (up to %s seconds)..." % timeout, flush=True)
        try:
            p = subprocess.run(
                ["docker", "run", "--rm", "--name", name, *limits,
                 "--tmpfs", "/tmp:rw,exec,nosuid,size=2g",
                 "-e", "LLM_BASE_URL", "-e", "LLM_API_KEY", "-e", "LLM_MODEL",
                 "--mount", f"type=bind,src={archive},dst=/input/source.tar,readonly",
                 "--mount", f"type=bind,src={req},dst=/input/request.json,readonly",
                 image],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            raise SystemExit("Agent smoke test timed out. Check model and server resources.") from None
        finally:
            subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=False)
        log = p.stdout.decode("utf-8", "replace")
        print(log.replace(secret, "[REDACTED]"))
        if p.returncode:
            raise SystemExit(f"Agent container exited {p.returncode}")
        lines = [line for line in log.splitlines() if line.startswith("ISSUE_AGENT_RESULT=")]
        if not lines:
            raise SystemExit("Agent did not return a structured result")
        result = json.loads(lines[-1].split("=", 1)[1])
        if result.get("outcome") != "implemented" or not result.get("patch"):
            raise SystemExit("Agent did not produce a patch. Review its outcome above.")
        patch_bytes = result["patch"].encode("utf-8", "surrogateescape")
        if len(patch_bytes) > 100_000:
            raise SystemExit("Unexpectedly large smoke-test patch")
        patch = root / "patch.diff"
        patch.write_bytes(patch_bytes)
        patch.chmod(0o644)

        # Verify the returned patch in a fresh sandbox, with no API key and no network.
        # Restrict this synthetic task to calc.py so the Agent cannot replace the test.
        verify_name = "openhands-verify-" + uuid.uuid4().hex[:12]
        print("Independently verifying the patch in a fresh offline sandbox...", flush=True)
        try:
            subprocess.run(
                ["docker", "run", "--rm", "--name", verify_name, *limits,
                 "--network", "none", "--tmpfs", "/tmp:rw,exec,nosuid,size=128m",
                 "--mount", f"type=bind,src={archive},dst=/input/source.tar,readonly",
                 "--mount", f"type=bind,src={patch},dst=/input/patch.diff,readonly",
                 "--entrypoint", "/bin/bash", image, "-ceu",
                 "mkdir -p /tmp/verify && cd /tmp/verify && "
                 "tar -xf /input/source.tar && "
                 "git apply --check --include=calc.py /input/patch.diff && "
                 "git apply --include=calc.py /input/patch.diff && "
                 "python -m unittest -v"],
                timeout=60, check=True,
            )
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            raise SystemExit("Independent patch verification failed.") from None
        finally:
            subprocess.run(["docker", "rm", "-f", verify_name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, check=False)
    print("REAL AGENT SMOKE TEST PASSED.")


if __name__ == "__main__":
    main()
