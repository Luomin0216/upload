import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from forge.skills.profiles import read_profile, snapshot_profile, SkillProfileError, DEPLOYMENT
from sandbox.runner import build_skill_context
from forge.agent.executor import AgentRunner
from forge.config import GatewayError
from forge.issues.comments import render_answer, render_clarify, render_plan, render_pr_created, render_merged


class SkillProfileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.deployment = self.root / "deploy"
        self.deployment.mkdir()
        shutil.copy(DEPLOYMENT / "skills.json", self.deployment)
        shutil.copytree(DEPLOYMENT / "skills", self.deployment / "skills")

    def test_profiles_only_snapshot_selected_files(self):
        target = self.root / "selected"
        profile = snapshot_profile("consult", target, self.deployment)
        self.assertEqual(profile["names"], ["issue-answer", "code-explanation"])
        self.assertEqual(set(x.name for x in target.iterdir()), {"profile.json","issue-answer","code-explanation"})
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE((target / "issue-answer" / "SKILL.md").stat().st_mode), 0o644)

    def test_edit_changes_next_snapshot_and_not_prior_snapshot(self):
        profile1 = snapshot_profile("consult", self.root / "one", self.deployment)
        source = self.deployment / "skills" / "issue-answer" / "SKILL.md"
        source.write_text(source.read_text() + "\nNew operator rule")
        profile2 = snapshot_profile("consult", self.root / "two", self.deployment)
        self.assertNotEqual(profile1["sha256"], profile2["sha256"])
        self.assertNotIn("New operator rule", (self.root / "one" / "issue-answer" / "SKILL.md").read_text())

    def test_path_traversal_rejected(self):
        config = json.loads((self.deployment/"skills.json").read_text())
        config["consult"] = ["../secrets"]
        (self.deployment/"skills.json").write_text(json.dumps(config))
        with self.assertRaises(SkillProfileError):
            snapshot_profile("consult", self.root/"selected", self.deployment)

    def test_symlink_rejected(self):
        source = self.deployment / "skills" / "issue-answer" / "SKILL.md"
        source.unlink()
        source.symlink_to(self.deployment / "skills" / "code-explanation" / "SKILL.md")
        with self.assertRaises(SkillProfileError):
            read_profile("consult", self.deployment)

    def test_external_scripts_not_silently_installed(self):
        (self.deployment/"skills"/"issue-answer"/"scripts").mkdir()
        with self.assertRaisesRegex(SkillProfileError, "unsupported extra resources"):
            read_profile("consult", self.deployment)

    def test_dynamic_shell_interpolation_is_rejected(self):
        source = self.deployment / "skills" / "issue-answer" / "SKILL.md"
        source.write_text(source.read_text() + "\n!`echo dynamic`")
        with self.assertRaisesRegex(SkillProfileError, "Dynamic shell interpolation"):
            read_profile("consult", self.deployment)

    def test_build_context_uses_only_sdk_parsed_selected_skills(self):
        target = self.root / "selected"
        profile = snapshot_profile("plan", target, self.deployment)
        expected = profile["names"]
        loader = Mock(return_value=({}, {}, {name: SimpleNamespace(content="approved " + name) for name in expected}))
        context_factory = Mock(return_value="ctx")
        factory = Mock(side_effect=lambda **kwargs: SimpleNamespace(**kwargs))
        context, names = build_skill_context(profile, target, loader, factory, context_factory)
        self.assertEqual((context, names), ("ctx", expected))
        self.assertEqual([call.kwargs["name"] for call in factory.call_args_list], expected)
        self.assertTrue(all(call.kwargs["trigger"] is None for call in factory.call_args_list))
        self.assertFalse(context_factory.call_args.kwargs["load_public_skills"])

    def test_loader_must_return_full_selected_set(self):
        target = self.root / "selected"
        profile = snapshot_profile("consult", target, self.deployment)
        with self.assertRaisesRegex(RuntimeError, "exactly the selected"):
            build_skill_context(profile, target, Mock(return_value=({}, {}, {})), Mock(), Mock())

    def test_skill_tampering_rejected_before_sdk_load(self):
        target = self.root / "selected"
        profile = snapshot_profile("consult", target, self.deployment)
        (target/"issue-answer"/"SKILL.md").write_text("changed")
        loader = Mock()
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            build_skill_context(profile, target, loader, Mock(), Mock())
        loader.assert_not_called()


class RunnerMountTest(unittest.TestCase):
    @patch("forge.agent.executor.run_git")
    @patch("forge.agent.executor.run_agent_container")
    def test_readonly_selected_mount_and_ack(self, container, git):
        git.side_effect = [b"", b"abc123\n", b"archive"]
        expected = ["issue-answer","code-explanation"]
        def run(docker, name):
            args = [x for x in docker if "dst=/opt/issue-skills" in x]
            self.assertEqual(len(args), 1)
            self.assertTrue(args[0].endswith(",readonly"))
            skill_dir = Path(args[0].split("src=", 1)[1].split(",dst=", 1)[0])
            self.assertEqual(set(x.name for x in skill_dir.iterdir()), {"profile.json","issue-answer","code-explanation"})
            return ("ISSUE_AGENT_RESULT="+json.dumps({"outcome":"answer","reply":"ok","loaded_skills":expected})).encode()
        container.side_effect = run
        with patch.dict(os.environ, {"SKILLS_ENABLED":"1","GITCODE_GIT_PROTOCOL":"https"}):
            r = AgentRunner(False).execute("owner/repo","consult",{"title":"test"},issue="7")
        self.assertEqual(r["loaded_skills"], expected)

    @patch("forge.agent.executor.run_git")
    @patch("forge.agent.executor.run_agent_container")
    def test_old_runner_cannot_claim_skills(self, container, git):
        git.side_effect = [b"", b"abc123\n", b"archive"]
        container.return_value = b'ISSUE_AGENT_RESULT={"outcome":"answer","reply":"ok"}'
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SKILLS_ENABLED":"1","DATA_DIR":tmp,"GITCODE_GIT_PROTOCOL":"https"}):
            with self.assertRaisesRegex(GatewayError, "did not acknowledge"):
                AgentRunner(False).execute("owner/repo","consult",{},issue="7")

    @patch("forge.agent.executor.run_git")
    @patch("forge.agent.executor.run_agent_container")
    def test_rollback_disabled_works_with_old_runner(self, container, git):
        git.side_effect = [b"", b"abc123\n", b"archive"]
        container.return_value = b'ISSUE_AGENT_RESULT={"outcome":"answer","reply":"ok"}'
        with patch.dict(os.environ, {"SKILLS_ENABLED":"0","GITCODE_GIT_PROTOCOL":"https"}):
            result = AgentRunner(False).execute("owner/repo","consult",{},issue="7")
        self.assertEqual(result["loaded_skills"], [])
        self.assertFalse(any("issue-skills" in x for x in container.call_args.args[0]))


class CommentRendererTest(unittest.TestCase):
    def test_consult_formats_and_discloses_loaded_skills(self):
        message = render_answer({"reply":"### 结论\n正常行为","loaded_skills":["issue-answer"]},"@bot")
        self.assertIn("状态：已解答", message)
        self.assertIn("本次加载的 Skills：`issue-answer`", message)
        self.assertIn("`@bot /plan`", message)

    def test_clarify_and_plan_preserve_approval_command(self):
        self.assertIn("待补充信息", render_clarify({"reply":"缺少版本"},"@bot"))
        self.assertIn("`@bot /fix abc123`", render_plan({"reply":"问题明确","plan":"修改并测试"}, "@bot", "abc123"))

    def test_pr_and_merge_labels_do_not_claim_unverified_success(self):
        output = render_pr_created({"reply":"改动","verification":"未运行测试"}, "42", "https://example.test/pull/42")
        self.assertIn("未经独立核验", output)
        self.assertIn("待 CI 验证与人工检视", output)
        self.assertNotIn("已合入", output)
        self.assertIn("已确认 PR 合入", render_merged("42"))


if __name__ == "__main__":
    unittest.main()
