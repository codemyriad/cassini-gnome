#!/usr/bin/env python3
"""Reference launcher for run-service-budget.py, using the Linux mechanism.

`service-budget-fixture.py service` is one service start from one installation:
election under an exclusive flock next to the endpoint, then the start budget,
then (instead of expensive initialization) the behaviour the runner asked for.
It never listens, touches a real socket, or reads the user's app state.

CASSINI_BUDGET_FIXTURE_MUTANT selects a deliberately broken variant so the
tests can show each budget rule is load-bearing.
"""
import fcntl
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_budget  # noqa: E402

MUTANTS = {'', 'no-budget', 'per-installation', 'forget-crash', 'charge-refusal', 'downgrade-newer'}


def main():
    if sys.argv[1:] != ['service']:
        sys.exit('usage: service-budget-fixture.py service')
    mutant = os.environ.get('CASSINI_BUDGET_FIXTURE_MUTANT', '')
    if mutant not in MUTANTS:
        sys.exit('unknown mutant')
    endpoint = os.environ['CASSINI_CONTROL_SOCKET']
    installation = os.environ['CASSINI_INSTALLATION']
    now = int(os.environ['CASSINI_BUDGET_CLOCK_MS'])
    lived = os.environ.get('CASSINI_BUDGET_LIVED_MS')
    abrupt = os.environ.get('CASSINI_BUDGET_ABRUPT_EXIT') == '1'
    path = service_budget.path_for(endpoint + ('.' + installation if mutant == 'per-installation' else ''))

    descriptor = os.open(endpoint + '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    admitted, wait = service_budget.admit(path, now)
    record = service_budget.load(path)
    if mutant == 'no-budget':
        admitted, wait = True, 0  # charges the budget but ignores its answer
    if mutant == 'downgrade-newer' and service_budget.newer(record):
        # Treats a newer record as malformed and replaces it with a valid v1 hold that outlasts
        # the case, so every answer stays a refusal and only the record check can tell.
        service_budget.store(path, dict(service_budget.fresh(), holdMs=service_budget.HOLD_MAX_MS,
                                        holdUntilMs=now + 10 * service_budget.HOLD_MAX_MS))
    elif service_budget.valid(record):
        if mutant == 'per-installation':  # mirror it where the runner looks
            service_budget.store(service_budget.path_for(endpoint), record)
        if mutant == 'forget-crash' and admitted:
            record['pending'] = None
            service_budget.store(path, record)
        if mutant == 'charge-refusal' and not admitted:
            record['admissionsMs'] = (record['admissionsMs'] + [now])[-service_budget.LIMIT:]
            service_budget.store(path, record)
    print(json.dumps(dict(admitted=admitted, retryAfterMs=wait)), flush=True)
    if not admitted or lived is None:
        return  # refused: exit cheaply; admitted without a lifetime: crash before listening
    lived = int(lived)
    if lived >= service_budget.HEALTHY_AFTER_MS:
        service_budget.healthy(path)
    elif not abrupt:
        service_budget.ended(path, now + lived, now + lived)


if __name__ == '__main__':
    main()
