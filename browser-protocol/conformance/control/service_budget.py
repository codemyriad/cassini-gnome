"""Reference service-start budget (SPEC-CONTROL.md, Host and broker lifecycle; D-1401).

Stdlib only, so a host launcher can import it as is. The caller holds endpoint
election (e.g. an exclusive flock) around `admit`, `ended` and `healthy`; this
module only owns the record at `path_for(endpoint)`.

Times are Unix epoch milliseconds. `admit` charges the budget before expensive
initialization; a refused candidate exits cheaply and is told how long to wait.
"""
import json
import os
from pathlib import Path
import tempfile

SUFFIX = '.start-budget.json'
WINDOW_MS = 60_000
LIMIT = 3
HOLD_BASE_MS = 30_000
HOLD_MAX_MS = 300_000
HEALTHY_AFTER_MS = 60_000
QUIET_MS = 60_000
HOLDS = (0, 30_000, 60_000, 120_000, 240_000, 300_000)


def path_for(endpoint):
    """The record lives next to the endpoint: the full socket path plus SUFFIX."""
    return Path(os.fspath(endpoint) + SUFFIX)


def fresh():
    return dict(version=1, admissionsMs=[], holdMs=0, holdUntilMs=0, pending=None)


def _integer(value):
    """JSON integers, including integral floats such as 1.0, but never booleans."""
    return type(value) is int or (type(value) is float and value.is_integer())


def _time(value):
    return _integer(value) and value >= 0


def _hold(value):
    return _integer(value) and value in HOLDS


def _normalized(record):
    pending = record['pending']
    return dict(version=1, admissionsMs=[int(t) for t in record['admissionsMs']], holdMs=int(record['holdMs']),
                holdUntilMs=int(record['holdUntilMs']),
                pending=None if pending is None else dict(admittedAtMs=int(pending['admittedAtMs']),
                                                          shortHoldMs=int(pending['shortHoldMs'])))


def valid(record):
    """Stdlib mirror of schemas/service-start-budget.schema.json."""
    if not isinstance(record, dict) or set(record) != {'version', 'admissionsMs', 'holdMs', 'holdUntilMs', 'pending'}:
        return False
    admissions, pending = record['admissionsMs'], record['pending']
    if (not _integer(record['version']) or record['version'] != 1 or not isinstance(admissions, list)
            or len(admissions) > LIMIT or not all(map(_time, admissions))
            or not _hold(record['holdMs']) or not _time(record['holdUntilMs'])):
        return False
    return pending is None or (isinstance(pending, dict) and set(pending) == {'admittedAtMs', 'shortHoldMs'}
                               and _time(pending['admittedAtMs']) and _hold(pending['shortHoldMs']))


def newer(record):
    """A positive integer version other than 1 belongs to a newer reader: hold, and never rewrite it."""
    if not isinstance(record, dict):
        return False
    version = record.get('version')
    return _integer(version) and version > 1


def _end(record, end, now):
    """Consume the pending start; a short end at or before now sets the hold it saved."""
    pending, record['pending'] = record['pending'], None
    if pending is not None and end <= now:
        hold = pending['shortHoldMs']
        record['holdMs'], record['holdUntilMs'] = hold, end + hold if hold else 0


def decide(record, now):
    """Pure election step: (admitted, record to persist, retry after ms when refused).

    The input is not modified. A record from a newer reader comes back unchanged.
    """
    if newer(record):
        return False, record, HOLD_MAX_MS
    record = _normalized(record) if valid(record) else fresh()
    if record['pending'] is not None:
        # Nobody recorded this start's end: it was abrupt, so it ended at admission.
        _end(record, record['pending']['admittedAtMs'], now)
    recent = [t for t in record['admissionsMs'] if now - WINDOW_MS < t <= now]
    record['admissionsMs'] = recent
    record['holdUntilMs'] = min(record['holdUntilMs'], now + HOLD_MAX_MS)
    if now >= record['holdUntilMs'] + QUIET_MS:
        record['holdMs'], record['holdUntilMs'] = 0, 0
    if now < record['holdUntilMs'] or len(recent) >= LIMIT:
        wait = max(record['holdUntilMs'] - now, recent[0] + WINDOW_MS - now if len(recent) >= LIMIT else 0)
        return False, record, wait
    recent.append(now)
    hold = min(HOLD_MAX_MS, 2 * record['holdMs'])
    if not hold and len(recent) == LIMIT:
        hold = HOLD_BASE_MS
    record['pending'] = dict(admittedAtMs=now, shortHoldMs=hold)
    return True, record, 0


def load(path):
    """The stored record, or None when missing or not JSON (decide() then starts fresh)."""
    try:
        return json.loads(Path(path).read_bytes().decode('utf-8'))
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def store(path, record):
    """Atomically replace the whole record with a user-only file."""
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(record, separators=(',', ':')).encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def admit(path, now):
    """Charge one start under election. Returns (admitted, retry after ms)."""
    stored = load(path)
    admitted, record, wait = decide(stored, now)
    if not newer(record) and record != stored:
        store(path, record)
    return admitted, wait


def ended(path, end, now):
    """A recorded exit of the admitted service at `end` (orderly or caught failure)."""
    record = load(path)
    if valid(record) and record['pending'] is not None:
        record = _normalized(record)
        _end(record, end, now)
        store(path, record)


def healthy(path):
    """At 60 s of life: clear pending and hold, keep the admissions."""
    record = load(path)
    if valid(record):
        record = dict(_normalized(record), pending=None, holdMs=0, holdUntilMs=0)
        store(path, record)
