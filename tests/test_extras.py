"""No shipped text may suggest the unrelated `orchestral` package on PyPI."""

import re
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestral.cubeexec import run_unittest_suite
from orchestral.extras import REPO_URL, git_install, install_hint

ROOT = Path(__file__).resolve().parent.parent
_BARE = re.compile(
    r"""(?:pip3?|pipx)\s+install\b[^\n`;|&]*?"""
    r"""(?<![\w/.-])["'`]?orchestral(?![\w/.-])(?!(?:\[[^\]]*\])?["'`]?\s*@)""")


class TestInstallHints(unittest.TestCase):
    def test_hint_names_this_repository(self) -> None:
        self.assertEqual(git_install("cube"), f"pip install 'orchestral[cube] @ {REPO_URL}'")
        self.assertIn("pip install -e '.[cube]'", install_hint("cube"))

    def test_runner_reports_the_repository_when_the_sdk_is_missing(self) -> None:
        with patch("orchestral.cubeexec._load_sdk", return_value=None):
            report = run_unittest_suite({"a.py": ""}, "import unittest\n")
        self.assertIn(git_install("cube"), report["error"])

    def test_no_bare_pypi_install_in_code_or_docs(self) -> None:
        for bad in ("pip install orchestral[cube] ", "(pip install 'orchestral[tui]')", 'pip install "orchestral[e2b]"`,',
                    "pip install -U orchestral", "pipx install orchestral",
                    "pip install rich orchestral[shots]", "pip install --target /tmp/venv orchestral[shots]"):
            self.assertRegex(bad, _BARE)
        for good in (git_install("cube"), "pip install -e '.[cube]'", "pip install orchestral-other",
                     "pip install 'orchestral[e2b] @ git+https://github.com/duketopceo/orchestral'"):
            self.assertNotRegex(good, _BARE)
        files = [*ROOT.glob("orchestral/**/*.py"), *ROOT.glob("ui/js/**/*.js"), *ROOT.glob("scripts/*.*"),
                 ROOT / "harness.py", ROOT / "README.md", ROOT / "AGENTS.md",
                 *(ROOT / "docs").glob("*.md")]
        for path in files:
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertNotRegex(path.read_text(encoding="utf-8").replace("pip install 'orchestral[...]'", ""), _BARE)


if __name__ == "__main__":
    unittest.main()
