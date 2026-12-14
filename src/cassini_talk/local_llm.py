# SPDX-License-Identifier: GPL-3.0-or-later
"""Linux hardware selection and private, one-job llama-server transport."""

import ctypes
import json
import os
import re
import signal
import socket
import subprocess
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory

from . import inference_gate

CATALOG = Path(__file__).with_name("local-llm-tiers.json")
GIB = 1 << 30
PR_SET_PDEATHSIG = 1


@dataclass(frozen=True)
class Hardware:
    ram: float
    disk: float
    vram: float = 0


def free_vram():
    # Only this binary's offload devices count. A host GPU may be invisible
    # to the installed build, and separate cards cannot pool their free VRAM.
    try:
        output = subprocess.check_output(
            ["llama-server", "--list-devices"],
            text=True,
            timeout=5,
            stderr=subprocess.STDOUT,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return 0
    best = 0
    for line in output.splitlines():
        match = re.fullmatch(r"\s*(?:CUDA|ROCm|HIP|Vulkan|SYCL|MUSA)\d+: .*\((\d+) MiB, (\d+) MiB free\)\s*", line)
        if match:
            total, free = map(int, match.groups())
            if free <= total:
                best = max(best, free / 1024)
    return best


def probe(directory):
    ram = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                ram = int(line.split()[1]) * 1024 / GIB
                break
    except (OSError, IndexError, ValueError):
        pass
    space = os.statvfs(directory)
    return Hardware(ram, space.f_bavail * space.f_frsize / GIB, free_vram())


def select(hw, directory=None, tier="auto"):
    tiers = sorted(json.loads(CATALOG.read_bytes())["tiers"], key=lambda t: -t["rank"])
    for item in tiers:
        if tier not in ("auto", item["id"]) or hw.disk < item["min_disk_gib"]:
            continue
        gpu = item["min_vram_gib"] is not None and hw.vram >= item["min_vram_gib"]
        if not gpu and hw.ram < item["min_free_ram_gib"]:
            continue
        model = item["default_model"]
        # The two KV precisions share the same quantized weights.
        weights = model["id"]
        threshold = "high_vram_threshold_gib" if gpu else "high_ram_threshold_gib"
        if threshold in model and (hw.vram if gpu else hw.ram) >= model[threshold]:
            model.update(id=model["id_high_ram"], kv_cache=model["kv_cache_high_ram"])
        if directory is not None:
            path = directory / (model["id"] + ".gguf")
            if not path.is_file():
                path = directory / (weights + ".gguf")
            if not path.is_file():
                continue
            model["path"] = path
        return dict(model, tier=item["id"], gpu=gpu)
    return None


def command(model, address):
    budget = model["thinking_budget"]
    kv = model["kv_cache"]
    args = [
        "llama-server",
        "--host",
        address,
        "-m",
        str(model["path"]),
        "-np",
        "1",
        "-c",
        str(model["ctx_size"]),
        "-ngl",
        "all" if model["gpu"] else "0",
        "-ctk",
        kv,
        "-ctv",
        kv,
        "-fa",
        "on" if model["flash_attn"] else "off",
        "--reasoning",
        "on" if budget else "off",
        "--reasoning-budget",
        str(budget),
    ]
    if budget:
        args.extend(["--reasoning-format", "deepseek"])
    return args


class LocalConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.host)


class UnsupportedFormat(RuntimeError):
    """Server does not accept a structured title request."""


class Backend:
    def __init__(self, address, model):
        self.address = address
        self.model = model

    def request(self, route, payload=None):
        with closing(LocalConnection(self.address, timeout=1800)) as conn:
            conn.request(
                "GET" if payload is None else "POST",
                route,
                None if payload is None else json.dumps(payload).encode(),
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            if response.status == 400 and payload and "response_format" in payload:
                raise UnsupportedFormat
            if response.status != 200:
                raise RuntimeError(f"llama-server HTTP {response.status}")
            return json.load(response)

    def count(self, text):
        return len(self.request("/tokenize", {"content": text})["tokens"])

    def complete(self, system, user, limit, **options):
        budget = self.model["thinking_budget"]
        if not budget:
            options["chat_template_kwargs"] = {"enable_thinking": False}
        choice = self.request(
            "/v1/chat/completions",
            dict(
                model=self.model["id"],
                messages=[dict(role="system", content=system), dict(role="user", content=user)],
                temperature=self.model["temperature"],
                max_tokens=limit + budget,
                **options,
            ),
        )["choices"][0]
        return choice["message"]["content"] or "", choice["finish_reason"]


@contextmanager
def server(model):
    # A private directory prevents other local users from accessing the transcript.
    with TemporaryDirectory(dir="/tmp") as directory:
        address = directory + "/summary.sock"
        # Arm the Linux parent-death signal before exec, while this command
        # is still single-threaded. SIGKILL bypasses the cleanup below.
        parent = os.getpid()
        prctl = ctypes.CDLL(None).prctl

        def bind_to_parent():
            # Also cover a parent killed between fork and prctl.
            if prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
                os._exit(1)

        process = subprocess.Popen(
            command(model, address), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=bind_to_parent
        )
        done = threading.Event()
        interrupted = threading.Event()

        def watch():
            while not done.wait(0.25):
                if inference_gate.suspended():
                    interrupted.set()
                    process.kill()
                    return

        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()
        try:
            backend = Backend(address, model)
            deadline = time.monotonic() + 180
            while True:
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("llama-server unavailable")
                try:
                    backend.request("/health")
                    break
                except (OSError, RuntimeError):
                    done.wait(0.1)
            yield backend
            if interrupted.is_set():
                raise BlockingIOError
        except Exception as error:
            if interrupted.is_set():
                raise BlockingIOError from error
            raise
        finally:
            done.set()
            monitor.join()
            process.kill()
            process.wait()
