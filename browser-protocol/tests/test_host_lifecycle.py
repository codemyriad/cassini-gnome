"""Check the portable lifecycle corpus, including crash admissions on a logical clock."""
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

VECTORS = json.loads((Path(__file__).resolve().parents[1] /
                      'conformance/control/host-lifecycle-vectors.json').read_text())


BUDGET_SCHEMA = json.loads((Path(__file__).resolve().parents[1] /
                            'schemas/service-start-budget.schema.json').read_text())
BUDGET = Draft202012Validator(BUDGET_SCHEMA)


def fresh_budget():
    return dict(version=1, admissionsMs=[], holdMs=0, holdUntilMs=0, pending=None)


def record_end(state, end, now):
    pending = state['pending']
    state['pending'] = None
    if end <= now:
        duration = pending['shortHoldMs']
        state.update(holdMs=duration, holdUntilMs=end + duration if duration else 0)


def elect(state, now):
    if isinstance(state, dict):
        version = state.get('version')
        if type(version) is int and version > 1:
            return False, state
    if not BUDGET.is_valid(state):
        state = fresh_budget()

    if state['pending'] is not None:
        record_end(state, state['pending']['admittedAtMs'], now)
    recent = [t for t in state['admissionsMs'] if now - 60_000 < t <= now]
    state['admissionsMs'] = recent
    state['holdUntilMs'] = min(state['holdUntilMs'], now + 300_000)
    if now >= state['holdUntilMs'] + 60_000:
        state.update(holdMs=0, holdUntilMs=0)
    if now < state['holdUntilMs'] or len(recent) == 3:
        return False, state

    recent.append(now)
    duration = min(300_000, 2 * state['holdMs'])
    if len(recent) == 3 and not duration:
        duration = 30_000
    state['pending'] = dict(admittedAtMs=now, shortHoldMs=duration)
    return True, state


class HostLifecycleTests(unittest.TestCase):
    def test_convergence_schedule(self):
        case = VECTORS['convergence']
        self.assertEqual(len(set(case['installations'])), 2)
        self.assertEqual(set(case['clients']), {
            'appWatcher', 'controlHost', 'audioHost', 'settings', 'setup', 'audioProxy', 'appUpdater',
        })
        rounds = range(case['firstRoundMs'], case['lastRoundMs'] + 1, case['roundIntervalMs'])
        self.assertEqual((rounds[0], rounds[-1]), (0, 60_000))
        self.assertGreater(len(rounds), 2)
        self.assertEqual(case['expect']['status'], 'compatible')
        self.assertEqual((case['expect']['minStarts'], case['expect']['maxStarts']), (1, 2))

    def test_live_service_probes(self):
        election = VECTORS['incumbentWins']
        self.assertNotEqual(election['start'], election['startWhileListening'])
        self.assertEqual(set(election['expect']['candidateOutcomes']), {'connected', 'exited'})
        mismatch = VECTORS['protocolMismatch']
        self.assertNotEqual(mismatch['start'], mismatch['connectFrom'])
        self.assertTrue(all(v != mismatch['serviceProtocol'] for v in mismatch['clientProtocols']))
        self.assertEqual(mismatch['expect']['status'], 'incompatible')
        for case in (election, mismatch):
            self.assertEqual(case['expect']['starts'], 1)
        for case in (election, mismatch, VECTORS['convergence']):
            self.assertIs(case['expect']['sameInstance'], True)
            self.assertEqual(case['expect']['clientTerminationAttempts'], 0)

    def test_crash_admission_oracle(self):
        case = VECTORS['startupCrash']
        self.assertIs(case['crashBeforeListening'], True)
        self.assertEqual(len(set(case['alternateInstallations'])), 2)
        Draft202012Validator.check_schema(BUDGET_SCHEMA)
        loops = []
        for loop in VECTORS['serviceBudgetLoops']:
            self.assertEqual(len(set(loop['installations'])), 2)
            admitted = set(loop['expectAdmittedAtMs'])
            self.assertLessEqual(admitted, set(range(0, loop['untilMs'] + 1, loop['everyMs'])))
            lived = {'livedMs': loop['everyMs']} if loop.get('retiredByNextAttempt') else {}
            loops.append(dict(name=loop['name'], attempts=[
                dict(atMs=now, admitted=now in admitted, **(lived if now in admitted else {}))
                for now in range(0, loop['untilMs'] + 1, loop['everyMs'])]))
        for scenario in [case, *VECTORS['serviceBudgetCases'], *loops]:
            stored = json.dumps(scenario.get('stored'))
            for probe in scenario['attempts']:
                with self.subTest(case=scenario.get('name', 'startupCrash'), probe=probe):
                    now = probe['atMs']
                    admitted, state = elect(json.loads(stored), now)
                    self.assertIs(admitted, probe['admitted'])
                    lifetime = probe.get('livedMs')
                    if lifetime is not None:
                        self.assertTrue(admitted)
                        if lifetime >= 60_000:
                            state.update(holdMs=0, holdUntilMs=0, pending=None)
                        elif not probe.get('abruptExit'):
                            end = now + lifetime
                            record_end(state, end, end)
                    if state['version'] == 1:
                        BUDGET.validate(state)
                    else:
                        self.assertEqual(state, json.loads(stored))
                    if 'expectHoldUntilMs' in probe:
                        self.assertEqual(state['holdUntilMs'], probe['expectHoldUntilMs'])
                    stored = json.dumps(state)
