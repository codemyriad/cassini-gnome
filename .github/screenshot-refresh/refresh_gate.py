#!/usr/bin/env python3
# SPDX-License-Identifier: CC0-1.0
"""Nightly refresh-on-UI-change for committed screenshots (D-1138).

App repos vendor this file, apps.json and screenshot-refresh.yml unchanged
(see README.md next to it). Three steps, one per workflow job:

  check    Is any UI-facing commit on main newer than the last commit that
           touched the committed screenshots (or than the last successful
           refresh run)? Reads git history only, so an idle day is a no-op
           that takes about a second.
  collect  After the app regenerated its screenshots in place, copy the
           changed and new files (and list the deleted ones) into an
           artifact directory.
  publish  On a GitHub-hosted runner, apply that artifact to main, push the
           branch screenshot-refresh/<app> and open or update its PR.

Python standard library, git and (publish only) gh.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "apps.json")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
LISTED_COMMITS = 30
SEAT = "bot-screenshots"
TICKET = "D-1138"
BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
MANIFEST = "refresh.json"
SOURCE_TRAILER = "Screenshot-Source"
SOURCE_RE = re.compile(r"^%s: ([0-9a-f]{40})\s*$" % SOURCE_TRAILER, re.MULTILINE)


class GateError(Exception):
    """A configuration or repository problem the workflow must surface."""


# --- configuration -----------------------------------------------------------------------------

def load_config(path: str = DEFAULT_CONFIG) -> dict:
    with open(path, encoding="utf-8") as stream:
        config = json.load(stream)
    problems = validate_config(config)
    if problems:
        raise GateError("invalid %s: %s" % (path, "; ".join(problems)))
    return config


def _is_plain_relpath(path: str) -> bool:
    return (
        isinstance(path, str)
        and bool(path)
        and not path.startswith(("/", ":", "-"))
        and "\\" not in path
        and "\n" not in path
        and posixpath.normpath(path) == path
        and ".." not in path.split("/")
    )


def validate_config(config: dict) -> list[str]:
    problems = []
    apps = config.get("apps")
    if not isinstance(apps, dict) or not apps:
        return ["no apps"]
    if not isinstance(config.get("branch"), str) or not config["branch"]:
        problems.append("missing branch")
    repositories = set()
    for app_id, app in apps.items():
        where = "apps.%s" % app_id
        if not re.fullmatch(r"[a-z][a-z0-9-]*", app_id):
            problems.append("%s: bad id" % where)
        for key in ("label", "repository", "command"):
            if not isinstance(app.get(key), str) or not app[key]:
                problems.append("%s: missing %s" % (where, key))
        repository = app.get("repository", "")
        if repository in repositories:
            problems.append("%s: repository %s listed twice" % (where, repository))
        repositories.add(repository)
        shots = app.get("shots")
        if not isinstance(shots, list) or not shots or not all(_is_plain_relpath(s) for s in shots):
            problems.append("%s: shots must be a non-empty list of plain relative paths" % where)
        ui = app.get("ui")
        if not isinstance(ui, list) or not all(isinstance(p, str) and p for p in ui):
            problems.append("%s: ui must be a list of pathspecs" % where)
        else:
            includes = [p for p in ui if not p.startswith(":(exclude")]
            if not includes:
                problems.append("%s: ui needs at least one include pathspec" % where)
            if not all(p.startswith(":(exclude") or _is_plain_relpath(p) for p in ui):
                problems.append("%s: ui entries are plain relative paths or :(exclude...) pathspecs" % where)
        if not _is_plain_relpath(app.get("command", "")):
            problems.append("%s: command must be a script path inside the repo" % where)
        runs_on = app.get("runs_on")
        if not isinstance(runs_on, list) or not runs_on or not all(isinstance(r, str) and r for r in runs_on):
            problems.append("%s: runs_on must be a non-empty list of labels" % where)
        elif any("devicefarm" in r.lower() for r in runs_on):
            problems.append("%s: AWS Device Farm is not allowed for screenshot refresh" % where)
        timeout = app.get("timeout_minutes")
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 360:
            problems.append("%s: timeout_minutes must be 1..360" % where)
    return problems


def app_for(config: dict, repository: str) -> tuple[str, dict]:
    for app_id, app in config["apps"].items():
        if app["repository"].lower() == repository.lower():
            return app_id, app
    raise GateError("repository %s is not listed in apps.json" % repository)


# --- git ----------------------------------------------------------------------------------------

def git(repo: str, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if check and done.returncode != 0:
        raise GateError("git %s failed: %s" % (" ".join(args), done.stderr.strip()))
    return done.stdout if done.returncode == 0 else ""


def _git_ok(repo: str, *args: str) -> bool:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True).returncode == 0


def _usable_since(repo: str, since: str | None, head: str) -> str | None:
    """A previous refresh run's commit counts only if it is a real ancestor of head."""
    if not since:
        return None
    since = since.strip().lower()
    if not SHA_RE.fullmatch(since):
        return None
    if not _git_ok(repo, "cat-file", "-e", since + "^{commit}"):
        return None
    if not _git_ok(repo, "merge-base", "--is-ancestor", since, head):
        return None
    return since


def _rendered_source(repo: str, last_shot: str) -> str | None:
    """The main commit a refresh commit was rendered from, read from its Screenshot-Source trailer.

    A squash or rebase merge of a refresh PR puts the screenshots on top of UI commits that landed after the
    render, so last_shot's ancestry is not what the pictures show; the rendered commit is. The trailer is in
    both the refresh commit and the PR body, so it survives merge, squash (commit messages or PR body) and
    rebase. It counts only if it is an ancestor of last_shot; the last such trailer wins."""
    message = git(repo, "log", "-1", "--format=%B", last_shot)
    for source in reversed(SOURCE_RE.findall(message)):
        if _git_ok(repo, "cat-file", "-e", source + "^{commit}") and \
                _git_ok(repo, "merge-base", "--is-ancestor", source, last_shot):
            return source
    return None


def check(repo: str, app: dict, since: str | None = None, ref: str = "HEAD") -> dict:
    if git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise GateError("shallow clone: fetch the full history (fetch-depth: 0, filter: blob:none)")
    head = git(repo, "rev-parse", "--verify", ref + "^{commit}").strip()
    last_shot = git(repo, "log", "-1", "--format=%H", head, "--", *app["shots"]).strip() or None
    since = _usable_since(repo, since, head)
    command_present = bool(git(repo, "ls-tree", "--name-only", head, "--", app["command"]).strip())
    rendered = _rendered_source(repo, last_shot) if last_shot else None
    result = {
        "head": head,
        "last_shot": last_shot,
        "rendered": rendered,
        "since": since,
        "command": app["command"],
        "command_present": command_present,
        "ui_commit_count": 0,
        "ui_commits": [],
    }
    if last_shot is None:
        result.update(stale=True, reason="no commit has touched %s yet" % ", ".join(app["shots"]))
    else:
        excluded = ["^" + (rendered or last_shot)] + (["^" + since] if since else [])
        listing = git(repo, "rev-list", "--no-merges", "--format=%s", head, *excluded, "--", *app["ui"])
        commits = _parse_rev_list(listing)
        result["ui_commit_count"] = len(commits)
        result["ui_commits"] = commits[:LISTED_COMMITS]
        if commits:
            result.update(stale=True, reason="%d UI-facing commit(s) after the screenshots" % len(commits))
        else:
            result.update(stale=False, reason="no UI-facing commit after the screenshots")
    result["run"] = bool(result["stale"] and command_present)
    if result["stale"] and not command_present:
        result["reason"] += "; %s is missing, so nothing is regenerated" % app["command"]
    return result


def _parse_rev_list(listing: str) -> list[dict]:
    commits = []
    sha = None
    for line in listing.splitlines():
        if line.startswith("commit ") and SHA_RE.fullmatch(line[7:].strip()):
            sha = line[7:].strip()
            commits.append({"sha": sha, "subject": ""})
        elif sha is not None and not commits[-1]["subject"]:
            commits[-1]["subject"] = line.strip()
    return commits


# --- collect (app runner, read-only) ------------------------------------------------------------

def under_shots(path: str, shots: list[str]) -> bool:
    if not _is_plain_relpath(path):
        return False
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in shots)


def changed_shots(repo: str, app: dict) -> tuple[list[str], list[str]]:
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames",
              "--", *app["shots"])
    changed, deleted = [], []
    for entry in out.split("\0"):
        if not entry:
            continue
        status, path = entry[:2], entry[3:]
        if not under_shots(path, app["shots"]):
            raise GateError("refusing an unexpected path from git status: %r" % path)
        (deleted if "D" in status else changed).append(path)
    return sorted(changed), sorted(deleted)


def collect(repo: str, app: dict, out: str) -> dict:
    if os.path.exists(out) and os.listdir(out):
        raise GateError("%s is not empty" % out)
    changed, deleted = changed_shots(repo, app)
    os.makedirs(os.path.join(out, "files"), exist_ok=True)
    for path in changed:
        source = os.path.join(repo, path)
        if os.path.islink(source) or not os.path.isfile(source):
            raise GateError("refusing %s: not a regular file" % path)
        target = os.path.join(out, "files", path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(source, target)
    manifest = {"head": git(repo, "rev-parse", "HEAD").strip(), "changed": changed, "deleted": deleted}
    with open(os.path.join(out, MANIFEST), "w", encoding="utf-8") as stream:
        json.dump(manifest, stream, indent=1, sort_keys=True)
        stream.write("\n")
    return manifest


# --- publish (GitHub-hosted, contents: write) ---------------------------------------------------

def read_artifact(artifact: str, app: dict) -> dict:
    with open(os.path.join(artifact, MANIFEST), encoding="utf-8") as stream:
        manifest = json.load(stream)
    if not SHA_RE.fullmatch(str(manifest.get("head", ""))):
        raise GateError("artifact manifest has no head commit")
    for key in ("changed", "deleted"):
        paths = manifest.get(key)
        if not isinstance(paths, list):
            raise GateError("artifact manifest has no %s list" % key)
        for path in paths:
            if not under_shots(path, app["shots"]):
                raise GateError("artifact path outside %s: %r" % (", ".join(app["shots"]), path))
    if set(manifest["changed"]) & set(manifest["deleted"]):
        raise GateError("artifact lists a path as both changed and deleted")
    for path in manifest["changed"]:
        source = os.path.join(artifact, "files", path)
        if os.path.islink(source) or not os.path.isfile(source):
            raise GateError("artifact is missing %s" % path)
    return manifest


def apply_artifact(repo: str, artifact: str, manifest: dict) -> list[str]:
    for path in manifest["changed"]:
        target = os.path.join(repo, path)
        if os.path.islink(target):
            os.unlink(target)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(os.path.join(artifact, "files", path), target)
    for path in manifest["deleted"]:
        target = os.path.join(repo, path)
        if os.path.lexists(target):
            os.unlink(target)
    touched = manifest["changed"] + manifest["deleted"]
    if touched:
        git(repo, "add", "--all", "--", *touched)
    staged = git(repo, "diff", "--cached", "--name-only", "-z").split("\0")
    return sorted(p for p in staged if p)


def branch_name(app_id: str) -> str:
    return "screenshot-refresh/" + app_id


def pr_title(app: dict) -> str:
    return "Refresh the %s screenshots" % app["label"]


def pr_body(app: dict, gate: dict, files: list[str]) -> str:
    lines = [
        "Seat: " + SEAT,
        "Refs " + TICKET,
        "",
        "## Summary",
        "- Nightly refresh-on-UI-change: `%s` regenerated %d committed screenshot file(s) at main `%s`."
        % (app["command"], len(files), gate["head"][:12]),
        "- Last screenshot commit: `%s`%s." % ((gate.get("last_shot") or "none")[:12],
                                               " (rendered at `%s`)" % gate["rendered"][:12]
                                               if gate.get("rendered") else ""),
        "- Why: %s." % gate["reason"],
    ]
    for commit in gate.get("ui_commits", []):
        subject = commit["subject"].replace("`", "'")
        lines.append("  - `%s` %s" % (commit["sha"][:9], subject))
    hidden = gate.get("ui_commit_count", 0) - len(gate.get("ui_commits", []))
    if hidden > 0:
        lines.append("  - and %d more" % hidden)
    lines += [
        "",
        "## Review focus",
        "- Look at each picture: it shows synthetic sample data only, and the change matches the commits above.",
        "- Generated by `screenshot-refresh.yml`; this branch is force-updated each night until it merges.",
        "",
        "## Changed files",
    ]
    lines += ["- `%s`" % path for path in files]
    lines += [
        "",
        "## Checked bug classes",
        "- All N/A: generated screenshots only, no code.",
        "",
        "%s: %s" % (SOURCE_TRAILER, gate["head"]),
    ]
    return "\n".join(lines) + "\n"


def _run(argv: list[str], env: dict | None = None, cwd: str | None = None) -> str:
    done = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=cwd)
    if done.returncode != 0:
        raise GateError("%s failed: %s" % (argv[0] + " " + argv[1], done.stderr.strip()))
    return done.stdout


def open_or_update_pr(repository: str, branch: str, base: str, title: str, body: str, run=_run) -> str:
    number = run(["gh", "pr", "list", "-R", repository, "--head", branch, "--base", base,
                  "--state", "open", "--json", "number", "--jq", ".[0].number // empty"]).strip()
    if number:
        run(["gh", "pr", "edit", number, "-R", repository, "--title", title, "--body", body])
        action = "updated"
    else:
        url = run(["gh", "pr", "create", "-R", repository, "--base", base, "--head", branch,
                   "--title", title, "--body", body]).strip()
        number = url.rstrip("/").rsplit("/", 1)[-1]
        action = "opened"
    try:  # Visual change: humans look after merge (AGENTS.md). A missing label must not fail the run.
        run(["gh", "pr", "edit", number, "-R", repository, "--add-label", "needs-human"])
    except GateError as error:
        print("warning: %s" % error, file=sys.stderr)
    return "%s #%s" % (action, number)


def _redact(text: str) -> str:
    return re.sub(r"x-access-token:[^@\s]*@", "x-access-token:***@", text.strip())


def push(repo: str, url: str, branch: str) -> None:
    """Force-push without ever echoing the tokenised URL."""
    done = subprocess.run(["git", "-C", repo, "push", "--quiet", "--force", url, "HEAD:refs/heads/" + branch],
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise GateError("git push to %s failed: %s" % (branch, _redact(done.stderr)))


def retire_refresh(repo: str, url: str, repository: str, branch: str, base: str, head: str, run=_run) -> str:
    """Main already matches its own screenshots: an open refresh PR (made for an older UI, say one that was
    reverted since) is obsolete and must not merge, so close it and delete its branch."""
    number = run(["gh", "pr", "list", "-R", repository, "--head", branch, "--base", base,
                  "--state", "open", "--json", "number", "--jq", ".[0].number // empty"]).strip()
    if number:
        run(["gh", "pr", "close", number, "-R", repository, "--comment",
             "Closed by the nightly screenshot refresh: the screenshots on main `%s` already match the "
             "current UI, so this PR is obsolete." % head[:12]])
    done = subprocess.run(["git", "-C", repo, "ls-remote", "--heads", url, "refs/heads/" + branch],
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise GateError("git ls-remote for %s failed: %s" % (branch, _redact(done.stderr)))
    deleted = False
    if done.stdout.strip():
        done = subprocess.run(["git", "-C", repo, "push", "--quiet", url, "--delete", "refs/heads/" + branch],
                              capture_output=True, text=True)
        if done.returncode != 0:
            raise GateError("deleting %s failed: %s" % (branch, _redact(done.stderr)))
        deleted = True
    parts = ["screenshots already match main"]
    if number:
        parts.append("closed obsolete #%s" % number)
    if deleted:
        parts.append("deleted %s" % branch)
    return "; ".join(parts) if len(parts) > 1 else parts[0] + "; nothing to publish"


def publish(repo: str, repository: str, app_id: str, app: dict, artifact: str, base: str,
            since: str | None, push_url: str | None, run=_run) -> str:
    manifest = read_artifact(artifact, app)
    head = git(repo, "rev-parse", "HEAD").strip()
    if manifest["head"] != head:
        raise GateError("artifact was made at %s, checkout is %s" % (manifest["head"], head))
    gate = check(repo, app, since=since)
    files = apply_artifact(repo, artifact, manifest)
    branch = branch_name(app_id)
    if not files:
        if push_url is None:
            return "screenshots already match main; nothing to publish (no push)"
        return retire_refresh(repo, push_url, repository, branch, base, head, run=run)
    git(repo, "checkout", "-B", branch)
    git(repo, "-c", "user.name=" + BOT_NAME, "-c", "user.email=" + BOT_EMAIL, "-c", "commit.gpgsign=false",
        "commit", "--quiet", "-m", "%s (main %s)\n\nRefs %s\n%s: %s" % (pr_title(app), head[:12], TICKET,
                                                                  SOURCE_TRAILER, head))
    if push_url is None:
        return "committed %d file(s) on %s (no push)" % (len(files), branch)
    push(repo, push_url, branch)
    return open_or_update_pr(repository, branch, base, pr_title(app), pr_body(app, gate, files), run=run)


# --- command line -------------------------------------------------------------------------------

def write_github_output(path: str, values: dict) -> None:
    with open(path, "a", encoding="utf-8") as stream:
        for key, value in values.items():
            text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"))
            if "\n" in text:
                raise GateError("output %s spans lines" % key)
            stream.write("%s=%s\n" % (key, text))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--repo", default=".", help="the app checkout")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY", ""),
                        help="owner/name, selects the app in apps.json")
    sub = parser.add_subparsers(dest="step", required=True)
    p_check = sub.add_parser("check")
    p_check.add_argument("--since", default="", help="head commit of the last successful refresh run")
    p_check.add_argument("--github-output", default="")
    p_collect = sub.add_parser("collect")
    p_collect.add_argument("--out", required=True)
    p_publish = sub.add_parser("publish")
    p_publish.add_argument("--artifact", required=True)
    p_publish.add_argument("--since", default="")
    p_publish.add_argument("--no-push", action="store_true", help="commit locally only")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        app_id, app = app_for(config, args.repository)
        if args.step == "check":
            result = check(args.repo, app, since=args.since or None)
            print(json.dumps({"app": app_id, **result}, indent=1))
            if args.github_output:
                write_github_output(args.github_output, {
                    "app": app_id,
                    "stale": "true" if result["stale"] else "false",
                    "run": "true" if result["run"] else "false",
                    "head": result["head"],
                    "since": result["since"] or "",
                    "command": app["command"],
                    "runs_on": app["runs_on"],
                    "timeout_minutes": str(app["timeout_minutes"]),
                })
            if result["stale"] and not result["command_present"]:
                print("::warning::%s" % result["reason"])
        elif args.step == "collect":
            manifest = collect(args.repo, app, args.out)
            print("%d changed, %d deleted" % (len(manifest["changed"]), len(manifest["deleted"])))
        else:
            push_url = None
            if not args.no_push:
                token = os.environ.get("GH_TOKEN", "")
                if not token:
                    raise GateError("GH_TOKEN is not set")
                push_url = "https://x-access-token:%s@github.com/%s.git" % (token, app["repository"])
            print(publish(args.repo, app["repository"], app_id, app, args.artifact, config["branch"],
                          args.since or None, push_url))
    except GateError as error:
        print("error: %s" % error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
