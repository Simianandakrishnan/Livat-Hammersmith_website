"""STATIC checks of run_refresh.bat.

IMPORTANT: these tests only read the text of the file. They do NOT run it:
running a .bat needs Windows. The first real run must be done on Windows
(README, section 8).
"""

import re
import unittest

from tests.support import PROJECT

BAT = PROJECT / "run_refresh.bat"
README = PROJECT / "README.md"


class RunRefreshBatStaticTests(unittest.TestCase):
    def setUp(self):
        self.raw = BAT.read_bytes()
        self.text = self.raw.decode("ascii")      # must be plain ASCII for cmd.exe
        self.lines = self.text.split("\r\n")

    def code(self):
        return [l for l in self.lines if l.strip() and not l.lower().startswith("rem")]

    def test_file_is_not_empty(self):
        self.assertGreater(len(self.raw), 500)

    def test_windows_line_endings_only(self):
        self.assertNotIn(b"\n", self.raw.replace(b"\r\n", b""))
        self.assertTrue(self.raw.endswith(b"\r\n"))

    def test_changes_into_its_own_folder_and_stops_if_that_fails(self):
        self.assertIn('pushd "%~dp0" || exit /b 9', self.text)

    def test_prefers_the_virtual_environment_python_then_falls_back(self):
        self.assertIn(r'set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"', self.text)
        self.assertIn('if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"', self.text)

    def test_runs_the_pipeline_with_the_chosen_python_and_passes_arguments(self):
        self.assertIn('"%PYTHON_EXE%" refresh_pipeline.py %* >> "%RUN_LOG%" 2>&1', self.text)

    def test_exit_code_is_captured_immediately_and_returned(self):
        run = next(i for i, l in enumerate(self.lines) if "refresh_pipeline.py" in l and "PYTHON_EXE" in l)
        self.assertEqual(self.lines[run + 1], 'set "EXIT_CODE=%ERRORLEVEL%"')   # nothing in between
        self.assertIn("endlocal & exit /b %EXIT_CODE%", self.text)

    def test_writes_start_and_end_records_to_the_log_it_creates(self):
        self.assertIn('if not exist "search_logs" mkdir "search_logs"', self.text)
        self.assertIn(r'set "RUN_LOG=%CD%\search_logs\scheduler_run.log"', self.text)
        self.assertRegex(self.text, r"START .*>> \"%RUN_LOG%\"")
        self.assertRegex(self.text, r"END .*exit_code=%EXIT_CODE% >> \"%RUN_LOG%\"")

    def test_no_redirect_digit_trap(self):
        """'echo ...2>> file' would redirect handle 2 instead of echoing the text."""
        for line in self.code():
            if line.lower().startswith("echo") and ">>" in line:
                self.assertRegex(line, r"[ ]>>", line)

    def test_utf8_environment_is_set(self):
        self.assertIn('set "PYTHONUTF8=1"', self.text)

    def test_no_percent_expansion_inside_a_parenthesised_block(self):
        self.assertFalse([l for l in self.code() if l.strip().endswith("(") or l.strip() == ")"])

    def test_documented_exit_codes_match_the_pipeline(self):
        import refresh_pipeline as rp
        self.assertEqual((rp.EXIT_OK, rp.EXIT_FAILED, rp.EXIT_LOCKED, rp.EXIT_INCOMPLETE), (0, 1, 2, 3))
        for expected in ("0 ok", "1 failed", "2 another refresh", "3 crawl incomplete"):
            self.assertIn(expected, self.text)

    def test_readme_names_the_log_file_the_bat_really_writes(self):
        readme = README.read_text(encoding="utf-8")
        self.assertIn("scheduler_run.log", readme)
        self.assertNotIn("scheduler_last_run", readme)       # the old, wrong name
        self.assertIn(r"search_logs\scheduler_run.log", self.text)

    def test_every_file_the_readme_calls_a_log_or_status_file_exists_in_config(self):
        import config
        readme = README.read_text(encoding="utf-8")
        for path in (config.REFRESH_LOG, config.STATUS_FILE):
            self.assertIn(path.name, readme)


if __name__ == "__main__":
    unittest.main()
