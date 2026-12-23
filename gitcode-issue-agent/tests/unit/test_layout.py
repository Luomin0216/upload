"""Guard the runtime/test boundary and the deployment paths used by operators."""
import ast
from pathlib import Path
import unittest

from forge.config import ROOT
from forge.skills.profiles import DEPLOYMENT
from forge.workbench.api import ROOT as WEB_ROOT


class LayoutTest(unittest.TestCase):
    def test_runtime_does_not_import_cli_or_tests(self):
        for source in (ROOT / "forge").rglob("*.py"):
            for node in ast.walk(ast.parse(source.read_text())):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    self.assertNotIn(name.split(".")[0], {"core", "app", "tests", "examples", "scripts", "sandbox"}, source)

    def test_deployment_paths(self):
        self.assertEqual(ROOT, Path(__file__).resolve().parents[2])
        self.assertEqual(DEPLOYMENT, ROOT)
        for asset in ("workbench.html", "work.js", "style.css"):
            self.assertTrue((WEB_ROOT / asset).is_file())
        self.assertTrue((ROOT / "sandbox/runner.py").is_file())
        self.assertIn("COPY sandbox/runner.py /opt/runner.py", (ROOT / "deploy/runner.Dockerfile").read_text())

    def test_no_flat_test_scripts(self):
        for pattern in ("test_*.py", "smoke_*.py"):
            self.assertFalse(list(ROOT.glob(pattern)))
        self.assertFalse(list((ROOT / "tests/smoke").glob("test_*.py")))
