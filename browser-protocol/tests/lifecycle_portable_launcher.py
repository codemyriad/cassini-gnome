#!/usr/bin/env python3
"""Portable lifecycle launcher for the runner's Windows smoke test (D-1405); not a product host.

It uses `multiprocessing.connection`, the stdlib wrapper over each platform's own IPC: a named
pipe on Windows and a Unix socket elsewhere. The election is a non-blocking exclusive lock on a
file next to the endpoint. It implements no start budget, so it covers the convergence,
incumbent-wins and protocol-mismatch cases only. It proves the runner drives a host and
cleans up without Unix-only calls; conformance/control/lifecycle-fixture.py is the reference
launcher for the rules themselves.

Every wait blocks on an event, never on a sleep, and every bound fails the command:
- start: the client reads the service's stdout pipe, which the service closes once it listens
  (`ready`) and which ends without `ready` if the service loses its election or crashes;
- status: the reply on the connection;
- quit: the service answers `bye` after it has closed its endpoint and released its election
  lock, then the connection reaches end-of-file when the service process is gone.
"""
import hashlib
import json
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading

DIRECTORY = Path(os.environ['CASSINI_LIFECYCLE_DIR'])
ENDPOINT = os.environ['CASSINI_CONTROL_SOCKET']
IDENTITY = os.environ.get('CASSINI_LIFECYCLE_IDENTITY', 'installation')
PROTOCOL = int(os.environ.get('CASSINI_LIFECYCLE_PROTOCOL', '1'))
BOUND = 5.0         # failure-only bound on every wait
IDLE_EXIT = 120.0   # a stub nobody quits ends itself
if os.name == 'nt':
    import msvcrt
    FAMILY = 'AF_PIPE'
    ADDRESS = r'\\.\pipe\cassini-lifecycle-' + hashlib.sha256(ENDPOINT.encode()).hexdigest()[:32]
else:
    import fcntl
    FAMILY, ADDRESS = 'AF_UNIX', ENDPOINT


def fail(message):
    sys.exit(f'lifecycle_portable_launcher: {message}')


def elect():
    """The election: an exclusive lock that nobody waits on. Returns the held descriptor or None."""
    descriptor = os.open(DIRECTORY / 'service.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == 'nt':
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(descriptor)
        return None
    return descriptor


def resign(descriptor):
    if os.name == 'nt':
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    os.close(descriptor)


def request(message):
    """One request to the running service: (connection, reply), or (None, None) if none listens."""
    try:
        connection = Client(ADDRESS, FAMILY)
    except OSError:   # no endpoint, or a stale socket file nobody listens on
        return None, None
    try:
        connection.send(message)
        if not connection.poll(BOUND):
            fail(f'no reply to {message!r}')
        return connection, connection.recv()
    except (EOFError, OSError):   # the service ended while answering
        connection.close()
        return None, None


def status():
    connection, reply = request('status')
    if connection is not None:
        connection.close()
    return reply


def service():
    with open(DIRECTORY / 'starts.ndjson', 'a', encoding='utf-8') as log:
        log.write(json.dumps(dict(type='start', identity=IDENTITY, pid=os.getpid())) + '\n')
    lock = elect()
    if lock is None:
        return   # the service already running wins
    with open(DIRECTORY / 'starts.ndjson', 'a', encoding='utf-8') as log:   # no budget: every winner is admitted
        log.write(json.dumps(dict(type='admitted', identity=IDENTITY, pid=os.getpid())) + '\n')
    if FAMILY == 'AF_UNIX':
        try:
            os.unlink(ADDRESS)   # under the election lock, a leftover socket is stale
        except FileNotFoundError:
            pass
    listener = Listener(ADDRESS, FAMILY)
    record = dict(type='service-status', protocol=PROTOCOL, identity=IDENTITY,
                  instance=secrets.token_hex(8), pid=os.getpid())
    quitting = threading.Event()
    quits = []   # quit connections: `bye` once the endpoint is closed and the election released, then EOF at exit

    def serve(connection):
        try:
            message = connection.recv() if connection.poll(BOUND) else None
            if message == 'status':
                connection.send(record)
            elif message == 'quit':
                quits.append(connection)
                quitting.set()
                return
        except (EOFError, OSError):
            pass
        connection.close()

    def accept():
        while not quitting.is_set():
            try:
                connection = listener.accept()
            except OSError:   # the listener closed
                return
            threading.Thread(target=serve, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    sys.stdout.write('ready\n')
    sys.stdout.flush()
    os.close(1)   # the end of the readiness pipe: the starting client stops waiting
    quitting.wait(IDLE_EXIT)
    listener.close()
    resign(lock)
    for connection in quits:   # these stay open until the process is gone
        try:
            connection.send('bye')
        except OSError:
            pass


def start():
    """Start a service and block until it listens or ends (losing its election, or crashing)."""
    detach = (dict(creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
              if os.name == 'nt' else dict(start_new_session=True))
    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'service'], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **detach)
    lines = []
    reader = threading.Thread(target=lambda: lines.append(child.stdout.read()), daemon=True)
    reader.start()
    reader.join(BOUND)
    if reader.is_alive():
        fail('the service neither listened nor ended')
    return lines[0].strip() == b"ready"


def client():
    current = status()
    if current is None:
        start()   # if it lost a concurrent election, the winner answers below
        current = status()
    if current is None:
        print(json.dumps(dict(outcome='unavailable')))
    else:
        outcome = 'connected' if current['protocol'] == PROTOCOL else 'incompatible'
        print(json.dumps(dict(outcome=outcome, protocol=current['protocol'])))


def quit():
    connection, reply = request('quit')
    if connection is None:
        return   # no service runs
    with connection:
        if reply != 'bye':
            fail(f'unexpected quit reply {reply!r}')
        try:
            if not connection.poll(BOUND):
                fail('the service did not end after quitting')
            connection.recv()
        except (EOFError, OSError):
            return   # end of file: the service process is gone
        fail('the service sent more after quitting')


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'service':
        service()
    elif command == 'client' and len(sys.argv) == 3:
        client()
    elif command == 'status':
        current = status()
        if current is not None:
            print(json.dumps(current))
    elif command == 'quit':
        quit()
    else:
        sys.exit('usage: lifecycle_portable_launcher.py service | client KIND | status | quit')
