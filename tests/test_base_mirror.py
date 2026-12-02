# SPDX-License-Identifier: GPL-3.0-or-later
"""D-1234: pinned bases whose registry deletes old digests (registry.opensuse.org's Tumbleweed) are pinned to
their single-platform manifest, copied byte for byte into the base mirror by ci-images.yml, and pulled from the
mirror once the registry drops them."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
TUMBLEWEED = "registry.opensuse.org/opensuse/tumbleweed:latest"
MIRROR = "ghcr.io/codemyriad/cassini-gnome-ci"
DIGEST = "sha256:" + "a" * 64


def _pin_images():
    spec = importlib.util.spec_from_file_location("pin_images_d1234", ROOT / "build-aux/ci/pin_images.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mirrored_lists_agree_and_tumbleweed_is_pinned_to_its_amd64_manifest():
    pin_images = _pin_images()
    shell = (ROOT / "build-aux/container.sh").read_text()
    listed = re.search(r'^BASE_MIRRORED="([^"]*)"$', shell, re.M).group(1).split()
    assert tuple(listed) == pin_images.MIRRORED_IMAGES == (TUMBLEWEED,)
    assert re.search(r"^BASE_MIRROR=\$\{CASSINI_BASE_MIRROR:-" + re.escape(MIRROR) + r"\}", shell, re.M)
    entry = pin_images.load_pins()["images"][TUMBLEWEED]
    assert entry["digest"] == entry["amd64_digest"]


def _copy_pins(tmp_path, mutate):
    pin_images = _pin_images()
    data = json.loads((ROOT / pin_images.PINS_FILE).read_text())
    mutate(data)
    (tmp_path / pin_images.PINS_FILE).parent.mkdir(parents=True)
    (tmp_path / pin_images.PINS_FILE).write_text(json.dumps(data))
    return pin_images


def test_a_multi_arch_index_pin_of_a_mirrored_base_is_rejected(tmp_path):
    def index_pin(data):
        data["images"][TUMBLEWEED]["digest"] = "sha256:" + "f" * 64

    pin_images = _copy_pins(tmp_path, index_pin)
    with pytest.raises(ValueError, match="linux/amd64 manifest"):
        pin_images.load_pins(tmp_path)
    # Other images keep their multi-arch index pin.
    assert pin_images.pin_single_platform("fedora:44", {"digest": "x", "amd64_digest": "y"}) == {
        "digest": "x",
        "amd64_digest": "y",
    }
    assert pin_images.pin_single_platform(TUMBLEWEED, {"digest": "x", "amd64_digest": "y"}) == {
        "digest": "y",
        "amd64_digest": "y",
    }


def test_check_requires_the_mirror_step_for_every_pinned_mirrored_base(tmp_path):
    pin_images = _pin_images()
    wf = pin_images.MIRROR_WORKFLOW
    pinned = f"{TUMBLEWEED}@{pin_images.load_pins()['images'][TUMBLEWEED]['digest']}"
    text = (ROOT / wf).read_text()
    assert pin_images.MIRROR_STEP_RE.findall(text) == [f'"{pinned}"']
    for broken in (
        text.replace(f'mirror-base.sh "{pinned}"', 'mirror-base.sh "fedora:44@sha256:' + "0" * 64 + '"'),
        text.replace("run: build-aux/ci/mirror-base.sh", "run: echo"),
    ):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        for rel in (pin_images.PINS_FILE.as_posix(), wf):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, root / rel)
        (root / wf).write_text(broken)
        assert any(wf in p and "mirror-base.sh" in p for p in pin_images.check_repo(root))


def _stub_engine(tmp_path, script):
    """A fake container engine on PATH (named docker) whose behaviour is SCRIPT; it logs its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    engine = bin_dir / "docker"
    engine.write_text('#!/bin/sh\necho "$*" >> "$STUB_LOG"\n' + script)
    engine.chmod(0o755)
    (bin_dir / "sleep").write_text("#!/bin/sh\n")  # retry's pauses
    (bin_dir / "sleep").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CASSINI_")}
    env |= {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CONTAINER_ENGINE": "docker",
        "STUB_LOG": str(tmp_path / "log"),
    }
    return env


def _pull(tmp_path, image, script):
    env = _stub_engine(tmp_path, script)
    out = subprocess.run(
        ["sh", "-c", '. build-aux/container.sh; container_pull "$1"; echo "status=$? PULLED=$PULLED"', "sh", image],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    log = (tmp_path / "log").read_text().splitlines() if (tmp_path / "log").exists() else []
    return out, log


def test_container_pull_falls_back_to_the_mirror_only_for_a_dropped_mirrored_digest(tmp_path):
    upstream = f"{TUMBLEWEED}@{DIGEST}"
    mirror = f"{MIRROR}@{DIGEST}"
    # The registry dropped the digest: the same digest comes from the mirror.
    out, log = _pull(tmp_path / "a", upstream, f'case "$*" in "pull -q {upstream}"|"image inspect"*) exit 1;; esac\n')
    assert out.stdout.strip().endswith(f"status=0 PULLED={mirror}"), out
    assert log == [f"image inspect {upstream}", f"pull -q {upstream}", f"image inspect {mirror}", f"pull -q {mirror}"]
    assert "using the same digest from" in out.stderr
    # The registry still has it: no mirror.
    out, log = _pull(tmp_path / "b", upstream, 'case "$*" in "image inspect"*) exit 1;; esac\n')
    assert out.stdout.strip().endswith(f"status=0 PULLED={upstream}"), out
    assert log == [f"image inspect {upstream}", f"pull -q {upstream}"]
    # Neither has it: retried (both, three times), then fails.
    out, log = _pull(tmp_path / "c", upstream, "exit 1\n")
    assert "status=1" in out.stdout, out
    assert log.count(f"pull -q {upstream}") == 3 and log.count(f"pull -q {mirror}") == 3
    # Any other image never touches the mirror.
    fedora = f"fedora:44@{DIGEST}"
    out, log = _pull(tmp_path / "d", fedora, "exit 1\n")
    assert f"status=1 PULLED={fedora}" in out.stdout, out
    assert log == [f"image inspect {fedora}"] + [f"pull -q {fedora}"] * 3
    # An unpinned rolling tag (the nightly legs) has no digest to mirror.
    out, log = _pull(tmp_path / "e", TUMBLEWEED, "exit 1\n")
    assert not any(MIRROR in line for line in log)


def _mirror_base(tmp_path, refs, manifest=b"the pinned manifest", mirrored=False):
    script = f"""case "$*" in
  "buildx imagetools inspect --raw {MIRROR}@"*) [ "$STUB_MIRRORED" = 1 ] || exit 1; printf '%s' "$STUB_MANIFEST";;
  "buildx imagetools inspect --raw {MIRROR}:"*) printf '%s' "$STUB_MANIFEST";;
  "buildx imagetools create"*) ;;
  *) exit 1;;
esac
"""
    env = _stub_engine(tmp_path, script) | {
        "STUB_MANIFEST": manifest.decode(),
        "STUB_MIRRORED": "1" if mirrored else "0",
    }
    out = subprocess.run(
        ["sh", "build-aux/ci/mirror-base.sh", *refs], cwd=ROOT, env=env, capture_output=True, text=True
    )
    log = (tmp_path / "log").read_text().splitlines() if (tmp_path / "log").exists() else []
    return out, log


def test_mirror_base_copies_the_exact_digest_and_refuses_anything_else(tmp_path):
    manifest = b"the pinned manifest"
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    ref = f"{TUMBLEWEED}@{digest}"
    dest = f"{MIRROR}:base-registry.opensuse.org-opensuse-tumbleweed-latest-{digest[7:19]}"
    out, log = _mirror_base(tmp_path / "a", [ref], manifest)
    assert out.returncode == 0, out
    assert f"buildx imagetools create --prefer-index=false -t {dest} {ref}" in log
    assert f"mirrored {ref} as {dest}" in out.stdout
    # Already there: left alone.
    out, log = _mirror_base(tmp_path / "b", [ref], manifest, mirrored=True)
    assert out.returncode == 0 and not any("create" in line for line in log), out
    # A copy with other bytes than the pin fails.
    out, _ = _mirror_base(tmp_path / "c", [ref], b"something else")
    assert out.returncode == 1 and "not the pinned" in out.stderr
    # Only digest-pinned mirrored bases.
    for other in (f"fedora:44@{digest}", TUMBLEWEED):
        out, log = _mirror_base(tmp_path / other.replace("/", "_"), [other], manifest)
        assert out.returncode == 1 and "not a digest-pinned mirrored base" in out.stderr
        assert not any("create" in line for line in log)
