# SPDX-License-Identifier: GPL-3.0-or-later
"""D42 immutable startup identity and verified installed-build discovery.

All discovery runs on a worker. Flatpak's /app is the running deployment, so
query its host installation through the existing bridge, never that old mount.
"""

import hashlib
import json
import logging
import os
import re
import stat
import subprocess
from pathlib import Path, PurePosixPath
from uuid import uuid4

LIMIT = 128 * 1024


def lifecycle_log(message, *args):
    logger = logging.getLogger("zirmeto.lifecycle")
    logger.setLevel(logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(log_formatter())
        root.addHandler(handler)
    logger.info(message, *args)


def log_formatter():
    """Local time to the millisecond, so stalls and lifecycle lines form a timeline (D-1437)."""
    return logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")


def source_revision(root):
    """The `git describe` of a build made from a checkout, or None (D-1437).

    meson.build keeps the last stable version until the next stable bump, so a
    local build of a later main announces itself by its revision too. It is not
    part of the build identity: a rebuild of the same files stays the same build.
    """
    try:
        with _open_regular(Path(root) / "source-revision") as stream:
            value = stream.read(257).decode("ascii").strip()
    except (OSError, UnicodeError):
        return None
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~-]{0,127}", value) else None


def _native_files(value):
    # Keep the original eight-file bound for older processes discovering
    # this upgrade. They already include unknown fields in the build hash.
    baseline = value.get("nativeFiles", {})
    variants = value.get("nativeCpuModules", {})
    if any(not isinstance(group, dict) or len(group) > 8 for group in (baseline, variants)):
        raise ValueError("Invalid native application identity")
    if baseline.keys() & variants.keys():
        raise ValueError("Duplicate native application identity path")
    return baseline | variants


def decode(raw):
    if len(raw) > LIMIT:
        raise ValueError("Application identity exceeds limit")
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or (type(value.get("schema")) is not int or value["schema"] != 1)
        or not isinstance(value.get("version"), str)
        or not isinstance(value.get("files"), dict)
        or not 1 <= len(value["files"]) <= 512
    ):
        raise ValueError("Invalid application identity")
    native = _native_files(value)
    for digest in [value.get("buildId"), value.get("launcher"), *value["files"].values(), *native.values()]:
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid application identity hash")
    for name in [*value["files"], *native]:
        path = PurePosixPath(name)
        if (
            not name
            or path.is_absolute()
            or path.as_posix() != name
            or ".." in path.parts
            or any(c in name for c in "\n\r\\\0")
        ):
            raise ValueError("Invalid application identity path")
    fields = {key: val for key, val in value.items() if key != "buildId"}
    actual = hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if actual != value["buildId"]:
        raise ValueError("Application identity is damaged")
    return value


def _open_regular(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise OSError("Application identity contains a non-regular file")
    return os.fdopen(descriptor, "rb")


def read(path):
    with _open_regular(path) as stream:
        return decode(stream.read(LIMIT + 1))


def file_digest(path):
    digest = hashlib.sha256()
    size = 0
    with _open_regular(path) as stream:
        while data := stream.read(65536):
            size += len(data)
            if size > 16 * 1024 * 1024:
                raise OSError("Application identity file exceeds limit")
            digest.update(data)
    return digest.hexdigest()


def verified(value, root, launcher):
    """An unpack in progress is not a completed upgrade, even at the same version."""
    try:
        return (
            os.access(launcher, os.X_OK)
            and file_digest(launcher) == value["launcher"]
            and all(file_digest(Path(root) / name) == digest for name, digest in value["files"].items())
            and all(
                file_digest(Path(launcher).parent.parent / name) == digest
                for name, digest in _native_files(value).items()
            )
        )
    except OSError:
        return False


def host_identity():
    """Current immutable Flatpak deployment, even from an old /app mount."""
    from .flatpak_bridge import deployment, host_command, host_info

    try:
        target = deployment()
        _, _, flatpak, _ = host_info()
        command = [flatpak, "info", "--show-location", "--arch=" + target.arch, target.application, target.branch]
        result = subprocess.run(host_command(command, watch=True), capture_output=True, check=True, timeout=5)
        location = result.stdout.decode().strip()
        if len(result.stdout) > 4096 or not location.startswith("/") or any(c in location for c in "\r\n\\\0"):
            raise OSError("Invalid installed application location")
        root = Path(location) / "files/share/zirmeto"
        identity = root / "build-info.json"
        result = subprocess.run(
            host_command(["head", "-c", str(LIMIT + 1), "--", str(identity)], watch=True),
            capture_output=True,
            check=True,
            timeout=5,
        )
        value = decode(result.stdout)
        return value, Path(location)
    except (subprocess.SubprocessError, UnicodeError, ValueError) as error:
        raise OSError("Could not inspect installed Flatpak identity") from error


class InstalledBuild:
    def __init__(self, root, launcher, version, *, flatpak=False):
        self.root, self.launcher = Path(root), Path(launcher)
        self.running = read(self.root / "build-info.json")
        self.running_version = version
        self.flatpak = flatpak
        self.restart = None

    def announce(self):
        revision = source_revision(self.root)
        lifecycle_log(
            "Zirmeto %s%s build=%s start=%s pid=%s",
            self.running_version,
            f" ({revision})" if revision else "",
            self.running["buildId"],
            uuid4().hex,
            os.getpid(),
        )

    def changed(self):
        if self.flatpak:
            return self._host_changed()
        value = read(self.root / "build-info.json")
        if (value["version"], value["buildId"]) == (self.running_version, self.running["buildId"]):
            return False
        # The manifest can be unpacked before the remaining package files.
        if not verified(value, self.root, self.launcher):
            raise OSError("Application update is still being installed")
        return read(self.root / "build-info.json") == value

    def _host_changed(self):
        from .flatpak_bridge import host_command

        value, location = host_identity()
        root = location / "files/share/zirmeto"
        if (value["version"], value["buildId"]) == (self.running_version, self.running["buildId"]):
            return False
        pairs = [(str(root / name), digest) for name, digest in value["files"].items()]
        pairs.extend((str(Path(location) / "files" / name), digest) for name, digest in _native_files(value).items())
        pairs.append((str(Path(location) / "files/bin/zirmeto"), value["launcher"]))
        checks = "".join(f"{digest}  {name}\n" for name, digest in pairs).encode()
        subprocess.run(
            host_command(["sha256sum", "-c"], watch=True),
            input=checks,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=True,
            timeout=5,
        )
        return True

    def reexec(self, *, show, automatic, files=(), writing=False, record=False):
        arguments = list(files)
        if record:
            arguments.append("--zirmeto-resume-record")
        if not show:
            arguments.append("--zirmeto-resume-background")
            if writing:
                arguments.append("--zirmeto-resume-writing")
        if automatic:
            arguments.append("--zirmeto-resume-automatic")
        if self.flatpak:
            from .flatpak_bridge import deployment, detached_command, host_info

            target = deployment()
            _, _, flatpak, _ = host_info()
            command = detached_command(
                [
                    flatpak,
                    "run",
                    "--arch=" + target.arch,
                    "--branch=" + target.branch,
                    "--command=zirmeto",
                    target.application,
                    *arguments,
                ]
            )
            # Replace the old GTK process first, dropping its GApplication bus
            # owner before the host starts the new deployment. No --watch-bus.
            os.execv(command[0], command)
        # Honour the newly installed interpreter and launcher flags too.
        os.execv(str(self.launcher), [str(self.launcher), *arguments])
