# Copyright 2026 Codemyriad OÜ
# SPDX-License-Identifier: GPL-3.0-or-later
"""Every CI apt entry point bounds acquisition and rejects partial indexes."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
DOCKERFILES = (
    "tests/whistle/Containerfile",
    "tests/desktop/Dockerfile",
    "tests/build-refresh/Dockerfile",
    "tests/browser-setup/Dockerfile",
    "tests/recording/Audio.Dockerfile",
    "build-aux/deb/Dockerfile",
)
POLICY = {
    "Acquire::Retries": "5",
    "Acquire::Retries::Delay": "true",
    "Acquire::Retries::Delay::Maximum": "5",
    "Acquire::http::Timeout": "15",
    "Acquire::https::Timeout": "15",
    "APT::Update::Error-Mode": "any",
}


@pytest.mark.parametrize("name", DOCKERFILES)
def test_container_apt_policy_precedes_all_network_calls_and_survives_refresh(name):
    text = (ROOT / name).read_text()
    first_call = re.search(r"\bapt-get\s+(?:update|install)", text).start()
    before = text[:first_call]
    settings = dict(re.findall(r"'([\w:-]+) \"([^\"]+)\";'", before))
    assert all(settings.get(key) == value for key, value in POLICY.items())
    assert "/etc/apt/apt.conf.d/80cassini-network" in before
    assert text.index("FROM ") < before.index('Acquire::Retries "5";')
    if "FROM ${HARNESS}" in text:
        # The cacheable harness owns the file, so the refreshed stage inherits
        # it. Its Dockerfile participates in the existing harness cache key.
        assert before.index('Acquire::Retries "5";') < text.index("FROM ${HARNESS}")
        refresh = text[text.index("FROM ${HARNESS}") :]
        if name == "tests/whistle/Containerfile":
            # Built from stdin (no context to copy the helper from); no app.deb.
            assert "RUN apt-get update && apt-get -y --no-install-recommends dist-upgrade" in refresh
        else:
            # D-1229: the per-run refresh is wall-clock bounded and fails over
            # to other mirrors, and its run.sh puts the helper in the context.
            assert "COPY apt-install-bounded.sh /tmp/apt-install-bounded.sh" in refresh
            assert "RUN bash /tmp/apt-install-bounded.sh --dist-upgrade --no-install-recommends /tmp/app.deb" in refresh
            assert not re.search(r"\bapt-get\s", refresh)
            run_sh = (ROOT / name).with_name("run.sh").read_text()
            assert '"$source_root/build-aux/ci/apt-install-bounded.sh"' in run_sh


def test_build_deb_network_installs_use_the_bounded_helper():
    """D-1229: Build .deb stalled 30 minutes on one 22.7 kB fetch through retry.sh."""
    build = (ROOT / "build-aux/deb/build.sh").read_text()
    assert not re.search(r"\bapt-get\s", build), "build.sh calls raw apt-get"
    assert 'bash /ci/apt-install-bounded.sh -qq --no-install-recommends "/d/$OUT"' in build
    migration = (ROOT / "build-aux/ci/package_migration.py").read_text()
    deb = migration[migration.index('elif kind == "deb":') : migration.index("elif shutil.which")]
    assert 'with_name("apt-install-bounded.sh")' in deb and "apt-get" not in deb and "retry" not in deb


def test_workflow_apt_commands_use_bounded_mirror_fallback_helper():
    helper_calls = 0
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for line in path.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            assert not re.search(r"\bapt-get\s", line), (
                f"{path.name} calls raw apt-get instead of build-aux/ci/apt-install-bounded.sh: {line}"
            )
            if "build-aux/ci/apt-install-bounded.sh" in line:
                helper_calls += 1
    assert helper_calls >= 9

    helper_text = (ROOT / "build-aux/ci/apt-install-bounded.sh").read_text()
    assert "80cassini-network" in helper_text
    settings = dict(re.findall(r'^([\w:-]+)\s+"([^"]+)";$', helper_text, re.M))
    assert all(settings.get(key) == value for key, value in POLICY.items()), settings
    assert "mirrors.edge.kernel.org/ubuntu/" in helper_text
