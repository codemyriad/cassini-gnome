"""calls-v2 (D-1441): the independent oracles reproduce every literal vector, the
built-in meeting-site list is well formed, and the wire examples fit the schemas."""
import importlib.util
import json
from pathlib import Path
import re
import unittest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
CALLS = ROOT / 'conformance/calls'


def module(name):
    spec = importlib.util.spec_from_file_location('calls_' + name, CALLS / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


origins, producer, policy = module('origins'), module('producer'), module('policy')


def load(name):
    return json.loads((CALLS / name).read_text())


def schema(name):
    value = json.loads((ROOT / 'schemas' / (name + '.schema.json')).read_text())
    Draft202012Validator.check_schema(value)
    return Draft202012Validator(value)


class MeetingOriginsTests(unittest.TestCase):
    def test_list_fits_schema_and_grammar(self):
        listed = load('meeting-origins.json')
        schema('meeting-origins').validate(listed)
        ids = [site['id'] for site in listed['sites']]
        self.assertEqual(len(ids), len(set(ids)))
        for site in listed['sites']:
            for pattern in site['matches']:
                origins.check_pattern(pattern)
        for bad in ['https://*/*', 'http://meet.google.com/*', 'https://meet.google.com/', 'https://*.com/x*',
                    'https://meet.google.com/a?b*', 'https://.example.com/*', 'https://ex..ample.com/*']:
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, origins.check_pattern, bad)

    def test_zoom_and_catch_all_hosts_are_not_listed(self):
        patterns = [p for site in load('meeting-origins.json')['sites'] for p in site['matches']]
        self.assertFalse([p for p in patterns if 'zoom' in p])
        self.assertFalse([p for p in patterns if re.match(r'^https://\*/\*$', p)])

    def test_origin_vectors(self):
        sites = load('meeting-origins.json')['sites']
        cases = load('origin-vectors.json')['cases']
        self.assertEqual(len({(c['url'], json.dumps(c.get('userSites'))) for c in cases}), len(cases))
        for case in cases:
            with self.subTest(url=case['url']):
                found = origins.match(case['url'], sites, case.get('userSites', ()))
                self.assertEqual(list(found) if found else None, case['expect'])
        matched = {c['expect'][1] for c in cases if c['expect'] and c['expect'][0] == 'builtin'}
        self.assertEqual(matched, {site['id'] for site in sites}, 'every built-in site has a positive vector')

    def test_extension_copy_is_byte_identical_once_shipped(self):
        shipped = ROOT / 'extension/meeting-origins.json'
        if shipped.exists():
            self.assertEqual(shipped.read_bytes(), (CALLS / 'meeting-origins.json').read_bytes())


class ProducerTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(load('producer-vectors.json')['constants'], {'CALL_END_GRACE_MS': producer.CALL_END_GRACE_MS})
        self.assertEqual(producer.CALL_END_GRACE_MS, 2000)

    def test_literal_cases(self):
        cases = load('producer-vectors.json')['cases']
        self.assertEqual(len({case['name'] for case in cases}), len(cases))
        for case in cases:
            with self.subTest(case=case['name']):
                self.assertEqual(producer.run(case['steps']), case['expect'])

    def test_mute_and_silence_are_inert_at_any_point(self):
        base = [{'atMs': 0, 'pc': 'A', 'connection': 'connected', 'remoteAudio': 1},
                {'atMs': 10000, 'pc': 'A', 'connection': 'closed', 'remoteAudio': 0},
                {'atMs': 20000, 'tick': True}]
        expected = producer.run(base)
        for at in (0, 5000, 10000, 11000, 12000, 15000):
            for key in producer.INERT:
                steps = sorted(base + [{'atMs': at, key: True}], key=lambda step: step['atMs'])
                self.assertEqual(producer.run(steps), expected, (at, key))

    def test_unknown_inputs_are_rejected(self):
        self.assertRaises(ValueError, producer.run, [{'atMs': 0, 'heard': True}])


class PolicyTests(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(load('policy-vectors.json')['constants'],
                         dict(RELOAD_GRACE_MS=policy.RELOAD_GRACE_MS, FALLBACK_START_MS=policy.FALLBACK_START_MS,
                              FALLBACK_END_MS=policy.FALLBACK_END_MS, FALSE_START_MS=policy.FALSE_START_MS))
        self.assertEqual((policy.RELOAD_GRACE_MS, policy.FALLBACK_START_MS, policy.FALLBACK_END_MS, policy.FALSE_START_MS),
                         (30000, 2000, 10000, 60000))

    def test_literal_cases(self):
        cases = load('policy-vectors.json')['cases']
        self.assertEqual(len({case['name'] for case in cases}), len(cases))
        for case in cases:
            with self.subTest(case=case['name']):
                self.assertEqual(policy.run(case), case['expect'])

    def test_mac_never_takes_the_pipewire_route(self):
        for case in load('policy-vectors.json')['cases']:
            actions = policy.run(dict(case, platform='mac'))
            self.assertFalse([a for a in actions if a['route'] == 'pipewire'], case['name'])

    def test_a_user_stop_holds_across_routes(self):
        # Whichever route the user stops, and whenever the hook announces the same call,
        # nothing starts automatically while the browser keeps its microphone and output.
        routes = {2: [{'atMs': 0, 'callStarted': {'tabId': 2, 'callId': 'a'}},
                      {'atMs': 1000, 'pipewire': {'mic': True, 'output': True}}],
                  'pipewire': [{'atMs': 0, 'pipewire': {'mic': True, 'output': True}}]}
        for route, opening in routes.items():
            for verb in ('userStop', 'userDiscard'):
                for late in (None, 6000, 120000):
                    steps = opening + [{'atMs': 5000, verb: route}, {'atMs': 600000, 'tick': True}]
                    if late is not None:
                        steps.append({'atMs': late, 'callStarted': {'tabId': 2, 'callId': 'a'}})
                    steps.sort(key=lambda step: step['atMs'])
                    with self.subTest(route=route, verb=verb, late=late):
                        actions = policy.run({'steps': steps})
                        self.assertIn({'atMs': 5000, 'action': 'stop', 'reason': 'user'},
                                      [{k: a.get(k) for k in ('atMs', 'action', 'reason')} for a in actions])
                        self.assertEqual([a for a in actions if a['action'] == 'start' and a['atMs'] > 5000], [])

    def test_snapshot_without_the_call_ends_it_unless_held(self):
        start = [{'atMs': 0, 'callStarted': {'tabId': 2, 'callId': 'a'}}, {'atMs': 1000, 'remoteSpeech': 2},
                 {'atMs': 90000, 'disconnected': True}]
        for rows, expected in (([{'tabId': 2, 'callId': None}], 'callEnded'), ([{'tabId': 2}], 'callEnded'),
                               ([{'tabId': 2, 'callId': 'b'}], 'callEnded'), ([], 'pageGone'),
                               ([{'tabId': 2, 'callId': 'a'}], None)):
            with self.subTest(rows=rows):
                actions = policy.run({'steps': start + [{'atMs': 120000, 'meetings': rows}]})
                self.assertEqual([a.get('reason') for a in actions if a['action'] == 'stop'], [expected] if expected else [])
        held = start[:2] + [{'atMs': 100000, 'callEnded': {'tabId': 2, 'callId': 'a', 'reason': 'reloaded'}},
                            {'atMs': 105000, 'disconnected': True},
                            {'atMs': 110000, 'meetings': [{'tabId': 2, 'callId': None}]}]
        self.assertEqual([a['action'] for a in policy.run({'steps': held})], ['start', 'hold'])

    def test_producer_events_drive_the_policy(self):
        # A muted joiner, five minutes muted, two minutes of remote silence, then a hang-up.
        steps = [{'atMs': 0, 'pc': 'A', 'connection': 'connected', 'remoteAudio': 1},
                 {'atMs': 1, 'micMuted': True}, {'atMs': 300000, 'remoteSilent': True},
                 {'atMs': 420000, 'pc': 'A', 'connection': 'closed', 'remoteAudio': 0},
                 {'atMs': 430000, 'tick': True}]
        events = producer.run(steps)
        inputs = [{'atMs': e['atMs'], e['event']: dict({'tabId': 2, 'callId': e['callId']},
                                                       **({'reason': e['reason']} if 'reason' in e else {}))}
                  for e in events]
        actions = policy.run({'steps': inputs})
        self.assertEqual([(a['atMs'], a['action'], a.get('reason')) for a in actions],
                         [(0, 'start', None), (422000, 'stop', 'callEnded')])


class WireTests(unittest.TestCase):
    def test_events_rows_and_configure(self):
        extension, host = schema('control-extension'), schema('control-host')
        extension.validate({'type': 'callStarted', 'tabId': 2, 'callId': 'c'})
        for reason in ('peersClosed', 'navigated', 'reloaded', 'tabClosed'):
            extension.validate({'type': 'callEnded', 'tabId': 2, 'callId': 'c', 'reason': reason})
        for bad in ({'type': 'callEnded', 'tabId': 2, 'callId': 'c', 'reason': 'muted'},
                    {'type': 'callEnded', 'tabId': 2, 'callId': 'c', 'reason': 'silence'},
                    {'type': 'callEnded', 'tabId': 2, 'callId': 'c'},
                    {'type': 'callStarted', 'tabId': -1, 'callId': 'c'},
                    {'type': 'callStarted', 'tabId': 2, 'callId': ''},
                    {'type': 'callStarted', 'tabId': 2, 'callId': 'x' * 201}):
            self.assertFalse(extension.is_valid(bad), bad)
        row = {'tabId': 2, 'title': 'Call', 'url': 'https://meet.google.com/x', 'sourceCount': 1, 'heard': True,
               'service': 'Google Meet', 'hook': 'ready', 'callId': 'c'}
        extension.validate({'type': 'meetings', 'meetings': [row]})
        self.assertFalse(extension.is_valid({'type': 'meetings', 'meetings': [dict(row, hook='reloadRequired')]}))
        for kind, validator in (('configure', host), ('configured', extension)):
            validator.validate({'type': kind, 'capabilities': ['calls-v2']})
            validator.validate({'type': kind, 'capabilities': ['call-signals-v1', 'verified-auto-admission-v1']})
            self.assertFalse(validator.is_valid({'type': kind, 'capabilities': ['calls-v2', 'call-signals-v1']}))
            self.assertFalse(validator.is_valid({'type': kind, 'capabilities': ['calls-v3']}))

    def test_popup_record_request_forms(self):
        extension = schema('control-extension')
        ask = {'type': 'recordRequest', 'requestId': 'popup-1', 'tabId': 2}
        legacy = dict(ask, action='start', callGeneration='call-A', title='Weekly sync',
                      url='https://meet.example/call', documentGeneration='doc-A', pageState='present')
        for good in (dict(ask, action='start', callId='c'),     # calls-v2 Start on a tab with a call
                     dict(ask, action='start'),                  # calls-v2 Start on a tab without one
                     dict(ask, action='stop'),                   # Stop while the Start is pending
                     dict(ask, action='stop', captureId='capture-1'),
                     legacy):                                    # popup-record-v1 Start is unchanged
            with self.subTest(good=good):
                extension.validate(good)
        for bad in (dict(legacy, callId='c'),                    # never both forms at once
                    dict(ask, action='start', callId='c', title='Weekly sync'),
                    dict(ask, action='start', callId='c', pageState='present'),
                    dict(ask, action='start', callGeneration='call-A'),
                    dict(ask, action='start', callId=''),
                    dict(ask, action='start', callId='c', captureId='capture-1'),
                    dict(ask, action='stop', callId='c'),
                    dict(ask, action='stop', callGeneration='call-A')):
            with self.subTest(bad=bad):
                self.assertFalse(extension.is_valid(bad))

    def test_spec_names_every_constant_and_file(self):
        spec = (ROOT / 'SPEC-CONTROL.md').read_text()
        section = spec[spec.index('## Simple call signals (`calls-v2`, D-1441)'):]
        for text in ('CALL_END_GRACE_MS = 2000', 'RELOAD_GRACE_MS = 30000', 'FALLBACK_START_MS = 2000',
                     'FALLBACK_END_MS = 10000', 'FALSE_START_MS = 60000', 'meeting-origins.json',
                     'origin-vectors.json', 'producer-vectors.json', 'policy-vectors.json', '**32**'):
            self.assertIn(text, section)


if __name__ == '__main__':
    unittest.main()
