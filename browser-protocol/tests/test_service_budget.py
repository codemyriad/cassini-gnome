"""D-1401 service-start budget: reference module, reference launcher and runner.

The literal vectors (host-lifecycle-vectors.json) are checked against an
independent oracle in test_host_lifecycle.py. Here the reference launcher must
pass every vector through run-service-budget.py, in fresh processes per attempt,
and each deliberately broken launcher must fail.
"""
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
CONTROL = ROOT / 'conformance/control'
spec = importlib.util.spec_from_file_location('service_budget', CONTROL / 'service_budget.py')
budget = importlib.util.module_from_spec(spec); spec.loader.exec_module(budget)
RUNNER = CONTROL / 'run-service-budget.py'
FIXTURE = CONTROL / 'service-budget-fixture.py'
VECTORS = json.loads((CONTROL / 'host-lifecycle-vectors.json').read_text())
SCHEMA = Draft202012Validator(json.loads((ROOT / 'schemas/service-start-budget.schema.json').read_text()))


def run(*cases, mutant=''):
    env = dict(os.environ, CASSINI_BUDGET_FIXTURE_MUTANT=mutant)
    arguments = [part for case in cases for part in ('--case', case)]
    return subprocess.run([sys.executable, str(RUNNER), *arguments, sys.executable, str(FIXTURE)],
                          env=env, capture_output=True, text=True, timeout=600)


class ModuleTests(unittest.TestCase):
    def test_constants_match_the_schema(self):
        holds = json.loads((ROOT / 'schemas/service-start-budget.schema.json').read_text())['$defs']['hold']['enum']
        self.assertEqual(list(budget.HOLDS), holds)
        self.assertEqual((budget.WINDOW_MS, budget.LIMIT, budget.HOLD_BASE_MS, budget.HOLD_MAX_MS),
                         (60_000, 3, 30_000, 300_000))
        self.assertEqual(str(budget.path_for('/run/user/1/cassini/browser.sock')),
                         '/run/user/1/cassini/browser.sock.start-budget.json')

    def test_valid_mirrors_the_schema(self):
        samples = [
            None, [], {}, budget.fresh(), dict(budget.fresh(), version=True), dict(budget.fresh(), version=2),
            dict(budget.fresh(), admissionsMs=[1, 2, 3]), dict(budget.fresh(), admissionsMs=[1, 2, 3, 4]),
            dict(budget.fresh(), admissionsMs=[-1]), dict(budget.fresh(), admissionsMs=[1.0]),
            dict(budget.fresh(), admissionsMs=[1.5]), dict(budget.fresh(), version=1.0, holdMs=30000.0),
            dict(budget.fresh(), admissionsMs=[True]), dict(budget.fresh(), holdUntilMs=False),
            dict(budget.fresh(), holdMs=45_000), dict(budget.fresh(), holdMs=300_000, holdUntilMs=5),
            dict(budget.fresh(), pending=dict(admittedAtMs=1, shortHoldMs=30_000)),
            dict(budget.fresh(), pending=dict(admittedAtMs=1, shortHoldMs=30_000, extra=1)),
            dict(budget.fresh(), pending=dict(admittedAtMs=1)), dict(budget.fresh(), extra=1),
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(budget.valid(sample), SCHEMA.is_valid(sample))

    def test_tight_loop_stays_bounded(self):
        # 2026-12-10: ~150 starts a minute. Every 10 ms for 30 min, half crash, half retire at once.
        record, starts = None, []
        for now in range(0, 1_800_000, 10):
            admitted, record, wait = budget.decide(record, now)
            if admitted:
                starts.append(now)
                if now % 20:
                    budget._end(record, now, now)
            else:
                self.assertGreater(wait, 0)
            self.assertTrue(budget.valid(record))
        for start in starts:
            self.assertLessEqual(sum(start - 60_000 < t <= start for t in starts), 3)
        # Three quick starts, then the gaps double from 60 s up to the 5 min cap:
        # 11 starts in 30 min instead of ~4500 at the observed rate.
        self.assertEqual(starts[:4], [0, 10, 20, 60_000])
        gaps = [later - earlier for earlier, later in zip(starts[3:], starts[4:])]
        self.assertEqual(gaps, [min(300_000, 60_000 * 2 ** k) for k in range(len(gaps))])
        self.assertEqual(len(starts), 11)

    def test_retry_after_is_the_next_admission(self):
        for stored in (None, dict(budget.fresh(), admissionsMs=[1000, 2000, 3000]),
                       dict(budget.fresh(), admissionsMs=[1000], holdMs=60_000, holdUntilMs=40_000)):
            admitted, record, wait = budget.decide(stored, 4000)
            if admitted:
                continue
            self.assertFalse(budget.decide(record, 4000 + wait - 1)[0])
            self.assertTrue(budget.decide(record, 4000 + wait)[0])

    def test_files_are_user_only_and_newer_records_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            path = budget.path_for(Path(directory) / 'browser.sock')
            self.assertEqual(budget.admit(path, 0), (True, 0))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertTrue(SCHEMA.is_valid(json.loads(path.read_text())))
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), [path.name])
            path.write_bytes(b'\xff not json')
            self.assertEqual(budget.admit(path, 1), (True, 0))
            self.assertEqual(json.loads(path.read_text())['admissionsMs'], [1])
            newer = b'{"version": 7, "anything": [1]}'
            path.write_bytes(newer)
            self.assertFalse(budget.admit(path, 2)[0])
            budget.ended(path, 3, 3)
            budget.healthy(path)
            self.assertEqual(path.read_bytes(), newer)

    def test_recorded_end_and_healthy_mark(self):
        with tempfile.TemporaryDirectory() as directory:
            path = budget.path_for(Path(directory) / 'browser.sock')
            for now in (0, 1, 2):
                self.assertTrue(budget.admit(path, now)[0])
            budget.ended(path, 10_002, 10_002)
            self.assertEqual(json.loads(path.read_text())['holdUntilMs'], 40_002)
            budget.ended(path, 10_003, 10_003)  # nothing pending: no effect
            self.assertEqual(json.loads(path.read_text())['holdUntilMs'], 40_002)
            self.assertEqual(budget.admit(path, 60_002), (True, 0))
            budget.healthy(path)
            record = json.loads(path.read_text())
            self.assertEqual((record['pending'], record['holdMs'], record['holdUntilMs']), (None, 0, 0))
            self.assertEqual(record['admissionsMs'], [60_002])


class LauncherTests(unittest.TestCase):
    def test_reference_launcher_passes_every_vector(self):
        result = run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        names = [case['name'] for case in VECTORS['serviceBudgetCases'] + VECTORS['serviceBudgetLoops']]
        self.assertEqual(result.stdout.count('PASS '), 1 + len(names), result.stdout)
        self.assertIn('PASS alternating installations retire each other: 6 starts in 751 attempts', result.stdout)
        self.assertIn('PASS service exits at startup: 6 starts in 301 attempts', result.stdout)

    def test_each_mutant_fails_its_case(self):
        for mutant, case in [
            ('no-budget', 'service exits at startup'),
            ('per-installation', 'alternating installations retire each other'),
            ('forget-crash', 'service exits at startup'),
            ('charge-refusal', 'startup crash'),
        ]:
            with self.subTest(mutant=mutant):
                result = run(case, mutant=mutant)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(f'FAIL {case}: ', result.stdout)
                self.assertIn('admitted=', result.stdout)

    def test_downgrading_a_newer_record_fails(self):
        # Refuses at every attempt as it should, but replaces the seeded v2 record with a
        # schema-valid v1 hold. The runner must decide "newer" from the seeded record.
        result = run('unknown version stays held', mutant='downgrade-newer')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('FAIL unknown version stays held: attempt at 0 ms: a newer record was rewritten',
                      result.stdout)

    def test_runner_rejects_unknown_cases(self):
        result = run('no such case')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unknown case', result.stderr)


if __name__ == '__main__':
    unittest.main()
