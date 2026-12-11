#!/usr/bin/env python3
"""Drive a host launcher through the service-start budget vectors (D-1401).

    run-service-budget.py [--case NAME]... LAUNCHER [ARG...]

Runs `startupCrash`, `serviceBudgetCases` and `serviceBudgetLoops` from
host-lifecycle-vectors.json. Every attempt is a fresh `LAUNCHER [ARG...] service`
process with:

    CASSINI_CONTROL_SOCKET      private endpoint of this case (never the user's)
    CASSINI_INSTALLATION        installation identity, alternating per attempt
    CASSINI_BUDGET_CLOCK_MS     the attempt's logical time, Unix epoch ms
    CASSINI_BUDGET_LIVED_MS     only if admitted: elapsed life (else crash before listening)
    CASSINI_BUDGET_ABRUPT_EXIT  "1": skip exit cleanup, so no end is recorded

The launcher writes one JSON line {"admitted": bool[, "retryAfterMs": int]}
on stdout after the budget check and exits. The runner opens no IPC and sends no
signal; each launcher exit is waited on with a failure-only bound.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / 'conformance/control/host-lifecycle-vectors.json').read_text())
RECORD = Draft202012Validator(json.loads((ROOT / 'schemas/service-start-budget.schema.json').read_text()))
SUFFIX = '.start-budget.json'
WINDOW_MS = 60_000
LIMIT = 3
LAUNCHER_BOUND_S = 30


def loop_attempts(loop):
    """Expand a loop vector into the literal attempt list it stands for."""
    times = range(0, loop['untilMs'] + 1, loop['everyMs'])
    admitted = set(loop['expectAdmittedAtMs'])
    attempts = []
    for now in times:
        attempt = dict(atMs=now, admitted=now in admitted)
        if attempt['admitted'] and loop.get('retiredByNextAttempt'):
            attempt['livedMs'] = loop['everyMs']  # the other installation's client retires it
        attempts.append(attempt)
    return attempts


def cases():
    crash = VECTORS['startupCrash']
    yield dict(name='startup crash', installations=crash['alternateInstallations'], attempts=crash['attempts'])
    installations = crash['alternateInstallations']
    for case in VECTORS['serviceBudgetCases']:
        yield dict(case, installations=installations)
    for loop in VECTORS['serviceBudgetLoops']:
        yield dict(name=loop['name'], installations=loop['installations'], attempts=loop_attempts(loop), loop=loop)


def launch(launcher, env):
    result = subprocess.run([*launcher, 'service'], env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=LAUNCHER_BOUND_S)
    lines = result.stdout.decode('utf-8', 'replace').splitlines()
    if len(lines) != 1:
        raise AssertionError(f'launcher wrote {len(lines)} stdout lines, expected 1')
    report = json.loads(lines[0])
    if not isinstance(report, dict) or type(report.get('admitted')) is not bool:
        raise AssertionError('launcher report lacks a boolean "admitted"')
    retry = report.get('retryAfterMs')
    if retry is not None and (type(retry) is not int or retry < 0):
        raise AssertionError('retryAfterMs is not a non-negative integer')
    return report


def seeded_newer(stored):
    """Whether the case seeds a record from a newer reader (an integer version above 1)."""
    return isinstance(stored, dict) and type(stored.get('version')) is int and stored['version'] > 1


def check_record(budget, seeded, newer):
    """Check the record after an attempt. `newer` comes from the seeded input, never from
    the file now on disk, so a launcher that replaces a newer record with a valid v1 one
    still fails."""
    if not budget.exists():
        raise AssertionError('no budget record next to the endpoint')
    if stat.S_IMODE(budget.stat().st_mode) != 0o600:
        raise AssertionError('budget record is not user-only (0600)')
    data = budget.read_bytes()
    if newer and data != seeded:
        raise AssertionError('a newer record was rewritten')
    record = json.loads(data.decode('utf-8'))
    if not newer:
        errors = sorted(error.message for error in RECORD.iter_errors(record))
        if errors:
            raise AssertionError('budget record violates its schema: ' + errors[0])
    return record


def run_case(launcher, case):
    with tempfile.TemporaryDirectory(prefix='cassini-budget-') as directory:
        os.chmod(directory, 0o700)
        endpoint = Path(directory) / 'browser.sock'
        budget = Path(str(endpoint) + SUFFIX)
        seeded, newer = None, seeded_newer(case.get('stored'))
        if 'stored' in case:
            seeded = json.dumps(case['stored']).encode()
            budget.write_bytes(seeded)
            os.chmod(budget, 0o600)
        admitted_at, promises = [], []
        for index, probe in enumerate(case['attempts']):
            where = f"{case['name']}: attempt at {probe['atMs']} ms"
            now = probe['atMs']
            env = dict(os.environ, CASSINI_CONTROL_SOCKET=str(endpoint),
                       CASSINI_INSTALLATION=case['installations'][index % len(case['installations'])],
                       CASSINI_BUDGET_CLOCK_MS=str(now))
            for key in ('CASSINI_BUDGET_LIVED_MS', 'CASSINI_BUDGET_ABRUPT_EXIT'):
                env.pop(key, None)
            if 'livedMs' in probe:
                env['CASSINI_BUDGET_LIVED_MS'] = str(probe['livedMs'])
            if probe.get('abruptExit'):
                env['CASSINI_BUDGET_ABRUPT_EXIT'] = '1'
            try:
                report = launch(launcher, env)
            except (AssertionError, ValueError, subprocess.TimeoutExpired) as error:
                raise AssertionError(f'{where}: {error}') from None
            if report['admitted'] is not probe['admitted']:
                raise AssertionError(f"{where}: admitted={report['admitted']}, expected {probe['admitted']}")
            if report['admitted']:
                admitted_at.append(now)
                broken = [t for t in promises if now < t]
                if broken:
                    raise AssertionError(f'{where}: admitted before an earlier retryAfterMs elapsed')
                recent = [t for t in admitted_at if now - WINDOW_MS < t <= now]
                if len(recent) > LIMIT:
                    raise AssertionError(f'{where}: more than {LIMIT} starts in {WINDOW_MS} ms')
            elif report.get('retryAfterMs') is not None:
                promises.append(now + report['retryAfterMs'])
            try:
                record = check_record(budget, seeded, newer)
            except (AssertionError, ValueError) as error:
                raise AssertionError(f'{where}: {error}') from None
            if 'expectHoldUntilMs' in probe and record.get('holdUntilMs') != probe['expectHoldUntilMs']:
                raise AssertionError(f"{where}: holdUntilMs={record.get('holdUntilMs')}, "
                                     f"expected {probe['expectHoldUntilMs']}")
        return len(case['attempts']), len(admitted_at)


def main(argv):
    selected = []
    while argv[:1] == ['--case']:
        selected.append(argv[1])
        argv = argv[2:]
    if not argv:
        sys.exit(__doc__)
    known = [case['name'] for case in cases()]
    unknown = set(selected) - set(known)
    if unknown:
        sys.exit('unknown case: ' + ', '.join(sorted(unknown)))
    failed = 0
    for case in cases():
        if selected and case['name'] not in selected:
            continue
        try:
            attempts, starts = run_case(argv, case)
            print(f"PASS {case['name']}: {starts} starts in {attempts} attempts")
        except AssertionError as error:
            failed += 1
            print(f'FAIL {error}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
