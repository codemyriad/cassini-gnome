"""D-1405 host and broker lifecycle: the runner passes the reference launcher and catches each broken rule."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
import unittest.mock
from jsonschema import Draft202012Validator
ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load('lifecycle_runner', 'conformance/control/lifecycle.py')
budget = load('service_budget_reference', 'conformance/control/service_budget.py')
FIXTURE = ROOT / 'conformance/control/lifecycle-fixture.py'
CASES = {case['name']: case for case in runner.VECTORS['cases']}
SHORT = 3   # self-test duration; CI also runs the literal durations against the fixture


def quiet(*arguments, **options):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return runner.run(*arguments, **options)


def failure(*arguments, **options):
    """The runner's FAIL line for a case, or None if it passed."""
    errors = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
        passed = runner.run(*arguments, **options)
    return None if passed else errors.getvalue()


class LifecycleVectorTests(unittest.TestCase):
    def test_schema_and_literals(self):
        Draft202012Validator.check_schema(runner.SCHEMA)
        self.assertEqual(set(CASES), {'convergence', 'incumbent-wins', 'protocol-mismatch', 'budget'})
        self.assertEqual(set(case['kind'] for case in CASES.values()), set(runner.CHECKS))
        self.assertEqual((CASES['convergence']['seconds'], CASES['convergence']['maxAdmissions']), (60, 2))
        self.assertEqual(set(runner.VECTORS['clientKinds']),
                         {'watcher', 'control-host', 'audio-host', 'settings', 'setup', 'audio-proxy', 'self-update'})
        for case in CASES.values():
            self.assertEqual(len(set(case['identities'])), 2, case['name'])
            self.assertEqual(set(case['protocols']), set(case['identities']), case['name'])
        pairs = runner.rotation(CASES['convergence']['identities'])
        self.assertEqual(len(set(pairs)), len(runner.VECTORS['clientKinds']) * 2)
        # The control and audio native hosts are distinct client paths (SPEC-CONTROL.md), as in
        # host-lifecycle-vectors.json; neither may stand in for the other.
        host = json.loads((ROOT / 'conformance/control/host-lifecycle-vectors.json').read_text())
        self.assertEqual(len(host['convergence']['clients']), len(runner.VECTORS['clientKinds']))
        self.assertEqual(runner.BUDGET_SUFFIX, budget.SUFFIX)
        mismatch = CASES['protocol-mismatch']['protocols']
        self.assertNotEqual(*mismatch.values())

    def test_budget_bound_follows_the_service_start_budget(self):
        # A service that crashes after admission, before listening, asked for every 50 ms for the
        # case's duration: the reference record (shared by both installations) admits exactly
        # three starts; the crash is recovered as a short end at admission by the next candidate.
        case = CASES['budget']
        record, admitted, start = None, [], 1_000_000
        for now in range(start, start + case['seconds'] * 1000, 50):
            accepted, record, _ = budget.decide(record, now)
            if accepted:
                admitted.append(now - start)
        self.assertEqual(len(admitted), case['maxAdmissions'])
        self.assertEqual(admitted, [0, 50, 100])
        self.assertGreater(budget.WINDOW_MS, case['seconds'] * 1000)   # the window outlasts the case


class LifecycleRunnerTests(unittest.TestCase):
    def test_reference_launcher_passes_every_case(self):
        for case in CASES.values():
            with self.subTest(case=case['name']):
                self.assertTrue(quiet(FIXTURE, case, SHORT))

    def test_each_broken_rule_fails_its_case(self):
        # retire-watcher: one kind churns, so every kind must meet the other installation's service.
        # retire-from-a: one installation churns, so each installation's service must be the incumbent once.
        # retire-audio-host: only the audio native host churns, so it must be exercised on its own.
        # slow-takeover: the challenger acts after any fixed window, so its election result must be awaited.
        # charge-before-election: the loser logs no admission, so the persistent record must be compared.
        # always-held: no start ever crashes, so admitted crashes must come before any refusal.
        # early-hold: refused before the budget is exhausted. budget-elsewhere: `held` with no
        # endpoint-derived record behind it.
        for mutant, name in [('retire', 'convergence'), ('retire-watcher', 'convergence'),
                             ('retire-from-a', 'convergence'), ('retire-audio-host', 'convergence'),
                             ('retire-audio-host', 'incumbent-wins'), ('takeover', 'incumbent-wins'),
                             ('slow-takeover', 'incumbent-wins'), ('charge-before-election', 'incumbent-wins'),
                             ('replace-on-mismatch', 'protocol-mismatch'), ('no-budget', 'budget'),
                             ('always-held', 'budget'), ('early-hold', 'budget'), ('budget-elsewhere', 'budget')]:
            with self.subTest(mutant=mutant):
                self.assertFalse(quiet(FIXTURE, CASES[name], SHORT, env={'CASSINI_LIFECYCLE_FIXTURE_MUTANT': mutant}))

    def test_budget_mutants_fail_for_their_reason(self):
        for mutant, reason in [('always-held', 'held after 0 admitted crashes'),
                               ('early-hold', 'held after 1 admitted crashes'),
                               ('budget-elsewhere', 'no start budget record exists at the endpoint-derived path'),
                               ('no-budget', 'more than 3 admitted starts')]:
            with self.subTest(mutant=mutant):
                message = failure(FIXTURE, CASES['budget'], SHORT, env={'CASSINI_LIFECYCLE_FIXTURE_MUTANT': mutant})
                self.assertIsNotNone(message)
                self.assertIn(reason, message)

    def test_every_case_requires_a_working_quit(self):
        # A passing case ends with installation-a's quit, which must exit 0 and leave nothing
        # answering; convergence also needs installation-b's quit between its rounds (where a
        # quit that stops nothing is caught first).
        for mutant, reason in [('quit-fails-from-a', "installation-a's quit exited 7"),
                               ('quit-leaves-service', 'a service answered after installation-')]:
            for case in CASES.values():
                if mutant == 'quit-leaves-service' and case['kind'] == 'budget':
                    continue   # every service there crashes, so a quit has nothing left to stop
                with self.subTest(mutant=mutant, case=case['name']):
                    message = failure(FIXTURE, case, SHORT, env={'CASSINI_LIFECYCLE_FIXTURE_MUTANT': mutant})
                    self.assertIsNotNone(message)
                    self.assertIn(reason, message)

    def test_a_hanging_quit_fails(self):
        with unittest.mock.patch.object(runner, 'CLIENT_BOUND', 3.0):
            for name in ('protocol-mismatch', 'budget'):
                with self.subTest(case=name):
                    message = failure(FIXTURE, CASES[name], SHORT, env={'CASSINI_LIFECYCLE_FIXTURE_MUTANT': 'quit-hangs'})
                    self.assertIsNotNone(message)
                    self.assertIn("installation-a's quit did not return within 3 s", message)

    def test_audio_host_mutant_needs_its_own_kind(self):
        # With a single native-host kind standing in for both hosts, a launcher that only
        # exercises the control host passes while the audio host retires another installation's service.
        kinds = [kind for kind in runner.VECTORS['clientKinds'] if kind != 'audio-host']
        with unittest.mock.patch.dict(runner.VECTORS, clientKinds=kinds):
            self.assertTrue(quiet(FIXTURE, CASES['convergence'], SHORT,
                                  env={'CASSINI_LIFECYCLE_FIXTURE_MUTANT': 'retire-audio-host'}))

    def test_charge_before_election_passes_every_logged_check(self):
        # The mutant's losing start writes no `admitted` line, so only the persistent record
        # exposes it: with the record check removed, the incumbent case would pass.
        with unittest.mock.patch.object(runner.Case, 'charged', lambda self: None):
            self.assertTrue(quiet(FIXTURE, CASES['incumbent-wins'], SHORT,
                                  env={'CASSINI_LIFECYCLE_FIXTURE_MUTANT': 'charge-before-election'}))


if __name__ == '__main__':
    unittest.main()
