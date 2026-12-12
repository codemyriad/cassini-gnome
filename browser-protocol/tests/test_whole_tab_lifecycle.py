"""D-1417: a whole-tab capture (mode "tab") is exempt from every call lifecycle rule."""
import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
VECTORS = json.loads((ROOT / 'conformance/control/whole-tab-lifecycle-vectors.json').read_text())


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


legacy = load('legacy_lifecycle', 'conformance/check-call-lifecycle.py')
multistream = load('multistream_lifecycle', 'conformance/multistream/lifecycle.py')


def failing(make, rewrite=lambda step: step):
    names = set()
    for case in VECTORS['cases']:
        policy = make()
        if [policy.step(rewrite(step)) for step in case['steps']] != [step['expect'] for step in case['steps']]:
            names.add(case['name'])
    return names


class WholeTabLifecycleTests(unittest.TestCase):
    def test_oracle_passes_the_literal_cases(self):
        with redirect_stdout(io.StringIO()):
            legacy.check_whole_tab()

    def test_d33_call_policy_fails_the_reported_bug(self):
        # The legacy two-second rule stops a non-WebRTC whole-tab capture as callEnded.
        known = lambda s: dict(s, sourceCount=s['sourceCount'] or 0)  # D33 has no unknown inventory.
        names = failing(legacy.Policy, known)
        self.assertLessEqual({'non-webrtc-page-keeps-recording', 'reload-never-falls-back-or-expires'}, names)

    def test_d52_call_policy_fails_the_exemption(self):
        names = failing(multistream.Policy)
        self.assertLessEqual({'heard-call-then-zero-sources-is-not-call-ended', 'reload-never-falls-back-or-expires',
                              'closed-transport-ends-without-fallback'}, names)

    def test_dropping_closed_or_transport_rules_fails(self):
        class NoClose(legacy.WholeTabPolicy):
            def step(self, value):
                return super().step(dict(value, pageState=None))
        class NoTransport(legacy.WholeTabPolicy):
            def step(self, value):
                return super().step({k: v for k, v in value.items() if k != 'transportAlive'})
        self.assertTrue(failing(NoClose))
        self.assertEqual(failing(NoTransport), {'closed-transport-ends-without-fallback'})

    def test_admission_oracle_passes_and_mutants_fail(self):
        with redirect_stdout(io.StringIO()):
            legacy.check_whole_tab_admission()
        def run(admit=legacy.admit_whole_tab, accept=legacy.accept_whole_tab_track):
            try:
                with redirect_stdout(io.StringIO()):
                    legacy.check_whole_tab_admission(admit, accept)
            except AssertionError:
                return False
            return True
        # Request binding unchanged: every requestId-less independent start refused.
        self.assertFalse(run(admit=lambda case: {'result': 'refuse'}))
        # Admitting without the opt-in, with the microphone, or answering a host ask.
        self.assertFalse(run(admit=lambda case: legacy.admit_whole_tab(dict(case, configured=True))))
        self.assertFalse(run(admit=lambda case: legacy.admit_whole_tab(
            dict(case, start={k: v for k, v in case['start'].items() if k != 'microphone'} | {'microphone': False}))))
        self.assertFalse(run(admit=lambda case: legacy.admit_whole_tab(
            dict(case, start={k: v for k, v in case['start'].items() if k != 'requestId'}))))
        # Claiming the pending ask it does not answer.
        self.assertFalse(run(admit=lambda case: {k: v for k, v in legacy.admit_whole_tab(case).items() if k != 'pendingAsk'}))
        # Accepting a microphone track on a whole-tab capture.
        self.assertFalse(run(accept=lambda kind: 'accept' if kind in ('tab', 'microphone') else 'refuse'))

    def test_configure_schemas_take_whole_tab_beside_calls_v2(self):
        for name, kind in (('control-host', 'configure'), ('control-extension', 'configured')):
            schema = Draft202012Validator(json.loads((ROOT / f'schemas/{name}.schema.json').read_text()))
            ok = lambda caps: schema.is_valid({'type': kind, 'capabilities': caps})
            for caps in (['whole-tab-service-v1'], ['calls-v2', 'whole-tab-service-v1'], ['calls-v2'],
                         ['call-signals-v1', 'verified-auto-admission-v1', 'whole-tab-service-v1'], []):
                self.assertTrue(ok(caps), (name, caps))
            for caps in (['calls-v2', 'call-signals-v1'], ['calls-v2', 'call-signals-v1', 'whole-tab-service-v1'],
                         ['whole-tab-service-v1', 'whole-tab-service-v1'], ['whole-tab-service-v2'], ['verified-auto-admission-v1']):
                self.assertFalse(ok(caps), (name, caps))

    def test_schemas_carry_mode_for_starts_and_sessions(self):
        request = Draft202012Validator(json.loads((ROOT / 'schemas/request.schema.json').read_text()))
        control = Draft202012Validator(json.loads((ROOT / 'schemas/control-extension.schema.json').read_text()))
        start = {'type': 'start', 'version': 1, 'title': 'Video', 'features': ['source-outcomes-v1'], 'independent': True,
                 'mode': 'tab', 'microphone': False, 'captureLocal': False, 'captureId': 'token-1', 'timelineOriginMs': 1}
        request.validate(start)
        self.assertFalse(request.is_valid(dict(start, mode='window')))
        status = {'type': 'status', 'recording': True, 'tabId': 2, 'path': '/x', 'message': 'Recording', 'tracks': 1, 'stopping': False,
                  'sessions': [{'recording': True, 'tabId': 2, 'mode': 'tab', 'path': '/x', 'message': 'Recording'}]}
        control.validate(status)
        status['sessions'][0]['mode'] = 'window'
        self.assertFalse(control.is_valid(status))


if __name__ == '__main__':
    unittest.main()
