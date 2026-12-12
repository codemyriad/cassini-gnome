#!/usr/bin/env python3
"""Reference launcher for the host and broker lifecycle vectors (D-1405); not a product host.

    lifecycle-fixture.py service        start a service (the platform's single entry point)
    lifecycle-fixture.py client KIND    connect, starting a service if none runs (the service charges the budget)
    lifecycle-fixture.py status         print the running service's status line, if one answers
    lifecycle-fixture.py quit           explicit user quit: the service ends itself; returns once it has

Linux mechanism from SPEC-CONTROL.md: a 0600 Unix socket in a 0700 directory and an `flock`
election next to it. The winner charges the service-start budget (service_budget.py, record at
the socket path plus `.start-budget.json`) before initializing; a refused start exits at once
and its client reports `held`. The service is the only process that ever closes its endpoint.
A starting client blocks on the service's stdout pipe: the service writes `ready` once it
listens (or `held` when refused) and closes it; a crash or a lost election ends it empty.

CASSINI_LIFECYCLE_FIXTURE_MUTANT selects a deliberately broken variant the self-tests must
see fail: `retire` (a client replaces a service of another installation), `retire-watcher`
(only the watcher does), `retire-from-a` (only installation-a's clients do), `takeover` (a
second service unlinks and rebinds the endpoint), `slow-takeover` (it does so after a delay,
before any election), `replace-on-mismatch` (a client replaces a service of another protocol)
`retire-audio-host` (only the native audio host does), `charge-before-election` (a service
charges the start budget before its election, so a losing start consumes it too),
`no-budget` (a service ignores a refusal by the start budget), `always-held` (a client of a
crashing service reports `held` without starting one), `early-hold` (a service is refused once
the record holds any admission), `budget-elsewhere` (the budget record is not at the
endpoint-derived path), `quit-fails-from-a` (installation-a's quit exits 7 and stops nothing),
`quit-hangs` (quit never returns) or `quit-leaves-service` (quit exits 0 and stops nothing).
"""
import fcntl
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_budget  # noqa: E402

DIRECTORY = Path(os.environ['CASSINI_LIFECYCLE_DIR'])
ENDPOINT = os.environ['CASSINI_CONTROL_SOCKET']
IDENTITY = os.environ.get('CASSINI_LIFECYCLE_IDENTITY', 'installation')
PROTOCOL = int(os.environ.get('CASSINI_LIFECYCLE_PROTOCOL', '1'))
MUTANT = os.environ.get('CASSINI_LIFECYCLE_FIXTURE_MUTANT', '')
START_BOUND = 3.0   # failure-only bound on a service coming up or answering
IDLE_EXIT = 300.0   # a service nobody talks to ends itself


def now_ms():
    return int(time.time() * 1000)


def request(message, timeout=2.0):
    """One NDJSON request on the endpoint; None when no service answers."""
    try:
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(timeout)
            peer.connect(ENDPOINT)
            peer.sendall((json.dumps(message) + '\n').encode())
            line = peer.makefile('r', encoding='utf-8').readline(65536)
            return json.loads(line) if line else None
    except (OSError, ValueError):
        return None


def log(kind):
    with open(DIRECTORY / 'starts.ndjson', 'a', encoding='utf-8') as stream:
        stream.write(json.dumps(dict(type=kind, identity=IDENTITY, pid=os.getpid())) + '\n')


def tell(line):
    """Write the readiness line and close the pipe the starting client blocks on."""
    sys.stdout.write(line + '\n')
    sys.stdout.flush()
    os.close(1)


def service():
    log('start')
    lock = open(DIRECTORY / 'service.lock', 'a')
    record = service_budget.path_for(ENDPOINT)
    if MUTANT == 'budget-elsewhere':
        record = DIRECTORY / 'budget.json'   # wrong: not the endpoint-derived record
    began = now_ms()
    if MUTANT == 'charge-before-election':
        early = service_budget.admit(record, began)   # wrong: a start that loses below has consumed the budget
    if MUTANT == 'slow-takeover':
        time.sleep(0.5)
    if MUTANT not in ('takeover', 'slow-takeover'):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(0)   # the service already running wins
    if MUTANT == 'early-hold' and (service_budget.load(record) or {}).get('admissionsMs'):
        tell(json.dumps(dict(outcome='held', holdMs=service_budget.HOLD_BASE_MS)))   # wrong: budget not exhausted
        return
    admitted, wait = early if MUTANT == 'charge-before-election' else service_budget.admit(record, began)
    if not admitted and MUTANT != 'no-budget':
        tell(json.dumps(dict(outcome='held', holdMs=wait)))
        return   # refused: exit cheaply, before any initialization
    log('admitted')
    if os.environ.get('CASSINI_LIFECYCLE_FAIL_AT_START') == '1':
        sys.exit(1)   # crash before listening, with no end recorded
    try:
        os.unlink(ENDPOINT)   # under the election lock, a leftover socket is stale
    except FileNotFoundError:
        pass
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(ENDPOINT)
    os.chmod(ENDPOINT, 0o600)
    bound = os.stat(ENDPOINT).st_ino
    listener.listen(16)
    listener.settimeout(1.0)
    tell('ready')
    instance = secrets.token_hex(8)
    stop = threading.Event()
    last = [time.monotonic()]

    def serve(peer):
        with peer:
            peer.settimeout(2.0)
            try:
                message = json.loads(peer.makefile('r', encoding='utf-8').readline(65536) or 'null')
            except (OSError, ValueError):
                return
            kind = message.get('type') if isinstance(message, dict) else None
            if kind == 'service-status':
                reply = dict(type='service-status', protocol=PROTOCOL, identity=IDENTITY, instance=instance, pid=os.getpid())
            elif kind == 'quit':
                reply = dict(type='quit')
                stop.set()
                try:
                    listener.shutdown(socket.SHUT_RDWR)   # wakes the blocked accept at once
                except OSError:
                    pass
            else:
                return
            try:
                peer.sendall((json.dumps(reply) + '\n').encode())
            except OSError:
                pass

    healthy = False
    while not stop.is_set() and time.monotonic() - last[0] < IDLE_EXIT:
        if not healthy and now_ms() - began >= service_budget.HEALTHY_AFTER_MS:
            service_budget.healthy(record)
            healthy = True
        try:
            peer, _ = listener.accept()
        except socket.timeout:
            continue   # the timeout only paces the idle exit and the healthy mark
        except OSError:
            break   # shut down by a quit
        last[0] = time.monotonic()
        threading.Thread(target=serve, args=(peer,), daemon=True).start()
    listener.close()
    try:
        if os.stat(ENDPOINT).st_ino == bound:
            os.unlink(ENDPOINT)   # only the service closes its own endpoint
    except FileNotFoundError:
        pass
    if not healthy:
        service_budget.ended(record, now_ms(), now_ms())   # an orderly end before 60 s is short


def start():
    """Start a service and block until it listens, is refused, or ends: (status, result)."""
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'service'], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    lines = []
    reader = threading.Thread(target=lambda: lines.append(child.stdout.read().decode()), daemon=True)
    reader.start()
    reader.join(START_BOUND)
    if reader.is_alive():
        sys.exit('lifecycle-fixture: the service neither listened nor ended')
    told = lines[0].strip()
    if told.startswith('{'):
        return None, json.loads(told)   # held by the start budget
    status = request(dict(type='service-status'), timeout=START_BOUND)   # ours, or a concurrent winner
    return (status, None) if status else (None, dict(outcome='unavailable'))


def replace():
    """What a client must never do; only the mutants reach it."""
    quit()
    return start()


def retires(kind, status):
    """The mutants' broken client rule; the reference launcher never replaces a service."""
    foreign = status.get('identity') != IDENTITY and status.get('protocol') == PROTOCOL
    return ((MUTANT == 'retire' and foreign)
            or (MUTANT == 'retire-watcher' and foreign and kind == 'watcher')
            or (MUTANT == 'retire-from-a' and foreign and IDENTITY == 'installation-a')
            or (MUTANT == 'retire-audio-host' and foreign and kind == 'audio-host')
            or (MUTANT == 'replace-on-mismatch' and status.get('protocol') != PROTOCOL))


def client(kind):
    if MUTANT == 'always-held' and os.environ.get('CASSINI_LIFECYCLE_FAIL_AT_START') == '1':
        print(json.dumps(dict(outcome='held', holdMs=service_budget.HOLD_BASE_MS)), flush=True)
        return   # wrong: never starts a service, never consults the budget
    status = request(dict(type='service-status'))
    result = None
    if status is None:
        status, result = start()
    elif retires(kind, status):
        status, result = replace()
    if result is None:
        outcome = 'connected' if status.get('protocol') == PROTOCOL else 'incompatible'
        result = dict(outcome=outcome, protocol=status.get('protocol'))
    print(json.dumps(result), flush=True)


def status():
    reply = request(dict(type='service-status'))
    if reply:
        print(json.dumps(reply), flush=True)


def quit():
    """Ask the service to end itself, then wait on the event that it has: the election lock it
    holds for its whole life is released when its process exits."""
    request(dict(type='quit'))
    with open(DIRECTORY / 'service.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'service':
        service()
    elif command == 'client' and len(sys.argv) == 3:
        client(sys.argv[2])
    elif command == 'status':
        status()
    elif command == 'quit':
        if MUTANT == 'quit-fails-from-a' and IDENTITY == 'installation-a':
            sys.exit(7)   # wrong: fails and stops nothing
        elif MUTANT == 'quit-hangs':
            threading.Event().wait()   # wrong: never returns
        elif MUTANT != 'quit-leaves-service':   # wrong for that mutant: reports success, stops nothing
            quit()
    else:
        sys.exit('usage: lifecycle-fixture.py service | client KIND | status | quit')
