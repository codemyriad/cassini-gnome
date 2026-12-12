"""D-1405 lifecycle runner portability: it drives a host and cleans up without Unix-only calls.

Runs on Linux in ci.yml and on Windows in lifecycle-windows.yml, against a
launcher on multiprocessing.connection (tests/lifecycle_portable_launcher.py) that has no start budget.
"""
import contextlib
import importlib.util
import io
from pathlib import Path
import types
import unittest
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('lifecycle_runner_portable', ROOT / 'conformance/control/lifecycle.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
LAUNCHER = ROOT / 'tests/lifecycle_portable_launcher.py'
CASES = {case['name']: case for case in runner.VECTORS['cases']}
SHORT = 3


class PortableRunnerTests(unittest.TestCase):
    def test_runner_drives_a_portable_launcher(self):
        for name in ('convergence', 'incumbent-wins', 'protocol-mismatch'):
            with self.subTest(case=name):
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                    passed = runner.run(LAUNCHER, CASES[name], SHORT)
                self.assertTrue(passed, output.getvalue())

    def test_cleanup_kill_needs_no_sigkill(self):
        # Windows has no signal.SIGKILL; os.kill with SIGTERM is TerminateProcess there.
        windows = types.SimpleNamespace(SIGTERM=15)
        with mock.patch.object(runner, 'signal', windows), mock.patch.object(runner.os, 'kill') as kill:
            runner.kill(4242)
            kill.assert_called_once_with(4242, 15)
            kill.side_effect = OSError(87, 'The parameter is incorrect')
            runner.kill(4242)   # a pid that is already gone is not an error


if __name__ == '__main__':
    unittest.main()
