"""Independent oracle for the churn budget (D-1401); extension reconnects.

Every extension control connection that ends before
HEALTHY_AFTER counts as a short end. CHURN_LIMIT short ends inside CHURN_WINDOW trip the
budget; from then on every short end holds further attempts for HOLD_BASE doubling up to
HOLD_MAX, until one connection lives HEALTHY_AFTER or the budget stays quiet for HEALTHY_AFTER
after its last hold ended. The state is wall-clock milliseconds so it survives process (or
MV3 worker) restarts; a clock that moved backwards cannot stretch a hold beyond HOLD_MAX
from the moment it is checked, and ends from the future do not count.
"""
CHURN_WINDOW = 60000
CHURN_LIMIT = 3
HEALTHY_AFTER = 60000
HOLD_BASE = 30000
HOLD_MAX = 300000


def fresh():
    return {'ends': [], 'strikes': 0, 'notBefore': 0}


def check(state, now):
    """(state, milliseconds until the budget allows the next attempt; 0: allowed now)."""
    if state['notBefore'] - now > HOLD_MAX:
        state = dict(state, notBefore=now + HOLD_MAX)
    return state, max(0, state['notBefore'] - now)


def ended(state, now, lifetime):
    """Record one connection end; returns (new state, hold in milliseconds from now)."""
    if lifetime >= HEALTHY_AFTER or (state['strikes'] and now - state['notBefore'] >= HEALTHY_AFTER):
        state = fresh()
    if lifetime >= HEALTHY_AFTER:
        return state, 0
    ends = [end for end in state['ends'] if 0 <= now - end < CHURN_WINDOW] + [now]
    strikes = state['strikes']
    if strikes == 0 and len(ends) < CHURN_LIMIT:
        return {'ends': ends, 'strikes': 0, 'notBefore': 0}, 0
    strikes += 1
    hold = min(HOLD_BASE * 2 ** min(strikes - 1, 16), HOLD_MAX)
    return {'ends': ends[-CHURN_LIMIT:], 'strikes': strikes, 'notBefore': now + hold}, hold


def load(value):
    """Accept a persisted record, or start fresh when it is missing or malformed."""
    if not isinstance(value, dict):
        return fresh()
    ends, strikes, not_before = value.get('ends'), value.get('strikes'), value.get('notBefore')
    if (not isinstance(ends, list) or not all(type(end) is int for end in ends)
            or type(strikes) is not int or strikes < 0 or type(not_before) is not int):
        return fresh()
    return {'ends': ends[-CHURN_LIMIT:], 'strikes': strikes, 'notBefore': not_before}


def run(case):
    """Each step's observed hold: `ended` records an end, `check` reloads the persisted record."""
    state, persisted, observed = fresh(), None, []
    for step in case['steps']:
        now = step['atMs']
        if 'ended' in step:
            state, hold = ended(state, now, step['ended'])
        else:
            state, hold = check(load(step['stored'] if 'stored' in step else persisted), now)
        persisted = dict(state, ends=list(state['ends']))
        observed.append(hold)
    return observed
