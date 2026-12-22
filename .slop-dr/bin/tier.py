#!/usr/bin/env python3
# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Slop Doctor risk tier: how many people a change needs (1 or 2), and why.

Standard library only, imports nothing from the slopdr package: it is copied into a repository as
.slop-dr/bin/tier.py, beside check.py, whose config rules and guarded files it shares. Everything that judges (the tier
settings, the components) is read from the base ref, so a change cannot lower its own tier.
"""
import argparse
import fnmatch
import functools
import http.client
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Before any definition: their annotations need a newer Python. Keep this file parseable by 3.8.
if sys.hexversion < 0x030B0000:  # 3.11.0
    sys.stderr.write(f"Slop Doctor needs Python 3.11 or newer (found {sys.version_info[0]}.{sys.version_info[1]})\n")
    sys.exit(2)

HERE = Path(__file__).resolve().parent
CONFIG = ".slop-dr/config.json"
LEVELS = ".slop-dr/levels.json"
MODES = ("off", "observe", "enforce")
REVERTS = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
# (result, tree) of a `Slop-Dr-Verified: <result> tree=<hash>` line; `Slop-Dr-Verified: none` has no tree
STAMP = re.compile(r"^Slop-Dr-Verified:[ \t]*(\S+)(?:[ \t]+tree=([0-9a-f]+))?[ \t]*$", re.MULTILINE)
OWN_PREFIXES = (".github/workflows/", ".slop-dr/")
MAX_PATHS = 5
MAX_SUBJECTS = 3  # names per `would be 0` blocker


class GitError(Exception):
    pass


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=repo, capture_output=True, check=False,
                          text=True, encoding="utf-8", errors="surrogateescape")
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _commit(repo: Path, ref: str) -> str:
    try:
        return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    except GitError:
        raise GitError(f"ref {ref!r} not found; fetch it before running the tier") from None


def _show(repo: Path, ref: str, path: str) -> str | None:
    if not _git(repo, "ls-tree", "--name-only", ref, "--", path).strip():
        return None
    return _git(repo, "show", f"{ref}:./{path}")


def _glob_matches(path: str, glob: str) -> bool:
    # Same three forms as slopdr/config.py, repeated because this script stands alone.
    if glob == "**":
        return True
    if glob.endswith("/**"):
        return path.startswith(glob[:-2])
    return fnmatch.fnmatch(path, glob)


def _owner(path: str, components: list[dict]) -> dict | None:
    """The component whose longest glob matches `path`, as in check.py."""
    best, best_len = None, -1
    for c in components:
        for g in c["paths"]:
            if _glob_matches(path, g) and len(g) > best_len:
                best, best_len = c, len(g)
    return best


@functools.cache
def check_script():
    """check.py beside this script: the config's key rules and the files the ratchet guards."""
    sys.dont_write_bytecode = True  # loading it must not leave a __pycache__/ in the repository
    spec = importlib.util.spec_from_file_location("slopdr_check_script", HERE / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _globs(value, key: str) -> list[str]:
    if not (isinstance(value, list) and all(isinstance(g, str) for g in value)):
        raise ValueError(f"{CONFIG}: tier.{key} must be a list of path globs")
    return value


def load_settings(repo: Path, base: str, head: str) -> dict:
    """Tier settings and components from the base's config; the head's on first adoption."""
    text = _show(repo, base, CONFIG)
    where = base
    if text is None:
        text, where = _show(repo, head, CONFIG), head
    try:
        config = json.loads(text) if text is not None else {}
    except ValueError as e:
        raise ValueError(f"{where}:{CONFIG}: {e}") from e
    config = config if isinstance(config, dict) else {}
    # The change's own config is held to the same key rules as check.py holds it, so a misspelt key it adds fails
    # here too; the base's, which the change cannot edit, is read as it is.
    head_text = text if where == head else _show(repo, head, CONFIG)
    try:
        problems = check_script().key_problems(json.loads(head_text)) if head_text is not None else []
    except ValueError as e:
        raise ValueError(f"{head}:{CONFIG}: {e}") from e
    for problem in problems[:1]:
        raise ValueError(f"{CONFIG}: {problem}")
    tier = config.get("tier", {})
    if not isinstance(tier, dict):
        raise TypeError(f"{CONFIG}: tier must be an object")
    mode = tier.get("mode", "observe")
    if mode not in MODES:
        raise ValueError(f"{CONFIG}: tier.mode must be one of {', '.join(MODES)}")
    threshold = tier.get("revert_threshold", 0.1)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        raise ValueError(f"{CONFIG}: tier.revert_threshold must be a number in [0, 1]")
    min_level = tier.get("min_level", 2)
    if isinstance(min_level, bool) or not isinstance(min_level, int) or not 0 <= min_level <= 3:
        raise ValueError(f"{CONFIG}: tier.min_level must be an integer from 0 to 3")
    window = config.get("revert_window", 200)
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise ValueError(f"{CONFIG}: revert_window must be a positive integer")
    components = []
    comps = config.get("components", [])
    for c in comps if isinstance(comps, list) else []:
        if not (isinstance(c, dict) and isinstance(c.get("name"), str)):
            continue
        paths = c.get("paths")
        globs = [g for g in paths if isinstance(g, str)] if isinstance(paths, list) else []
        # Anything unclear counts as sensitive.
        components.append({"name": c["name"], "paths": globs, "sensitive": c.get("sensitive", True) is not False})
    return {"mode": mode, "threshold": threshold, "min_level": min_level, "window": window, "components": components,
            "always_person": _globs(tier.get("always_person", []), "always_person"),
            "two_person": _globs(tier.get("two_person", []), "two_person")}


def changed_paths(repo: Path, base: str, head: str) -> list[str]:
    merge_base = _git(repo, "merge-base", base, head).strip()
    out = _git(repo, "diff", "--name-only", "-z", "--no-renames", merge_base, head)
    return sorted(set(filter(None, out.split("\0"))))


def _is_ancestor(repo: Path, ancestor: str, sha: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, sha], cwd=repo, capture_output=True,
                          check=False).returncode == 0


def revert_rates(repo: Path, base: str, window: int, components: list[dict]) -> dict[str, float]:
    """Per component: the share of its commits in the last `window` on `base` that a later one there reverts."""
    log = _git(repo, "log", f"-n{window}", "--no-renames", "--name-only", "-z", "--format=%x01%H%x02%B%x03", base)
    commits = []  # (sha, message, owners touched), newest first
    for chunk in log.split("\x01")[1:]:
        sha, rest = chunk.split("\x02", 1)
        message, touched = rest.split("\x03", 1)
        owners = {o["name"] for p in filter(None, touched.strip("\n\0").split("\0"))
                  if (o := _owner(p, components))}
        commits.append((sha, message, owners))
    # A revert is "later" when it is newer, so earlier in the list. ponytail: O(window^2) prefix scan, fine at 200.
    # A target counts only when it is an ancestor of the revert: a squash-merged PR naming a commit squashed away
    # (missing, or on a side branch) reverts nothing on the main line.
    targets = [[t for t in REVERTS.findall(message) if _is_ancestor(repo, t, sha)] for sha, message, _ in commits]
    reverted = [any(sha.startswith(t) for later in targets[:i] for t in later) for i, (sha, _, _) in enumerate(commits)]
    rates = {}
    for c in components:
        touching = [i for i, (_, _, owners) in enumerate(commits) if c["name"] in owners]
        if touching:
            rates[c["name"]] = sum(reverted[i] for i in touching) / len(touching)
    return rates


def fresh_trailer(repo: Path, head: str) -> bool:
    stamps = STAMP.findall(_git(repo, "log", "-1", "--format=%B", head))
    if not stamps:
        return False
    result, tree = stamps[-1]
    return result == "proven" and tree == _git(repo, "rev-parse", f"{head}^{{tree}}").strip()


def base_levels(repo: Path, base: str) -> dict:
    """Per component, its levels per layer from the base's levels.json; {} when missing or unreadable."""
    try:
        data = json.loads(_show(repo, base, LEVELS) or "{}")
    except ValueError:
        return {}
    comps = data.get("components") if isinstance(data, dict) else None
    if not isinstance(comps, dict):
        return {}
    return {name: c["levels"] for name, c in comps.items()
            if isinstance(c, dict) and isinstance(c.get("levels"), dict)}


def _listed(paths: list[str]) -> str:
    shown = ", ".join(paths[:MAX_PATHS])
    return shown + (f" and {len(paths) - MAX_PATHS} more" if len(paths) > MAX_PATHS else "")


def _blocker(category: str, subjects) -> str:
    """`category (a, b, c and <k> more)`: the sorted subjects that triggered it, at most MAX_SUBJECTS named."""
    names = sorted(set(subjects))
    if not names:
        return category
    shown = ", ".join(names[:MAX_SUBJECTS])
    return f"{category} ({shown}" + (f" and {len(names) - MAX_SUBJECTS} more" if len(names) > MAX_SUBJECTS else "") + ")"


def guarded_changes(repo: Path, base: str, head: str, paths: list[str]) -> list[str]:
    """Changed files outside .slop-dr/ and the workflows that check.py reports as guardrail changes: a rule file a
    base check names, or the part of a check tool's config file that tool reads."""
    check = check_script()
    text = _show(repo, base, CONFIG)
    try:
        checks = json.loads(text).get("checks") if text is not None else None
    except (ValueError, AttributeError):
        checks = None
    if not isinstance(checks, list):
        return []
    # From the merge base, as changed_paths is, so a config edit on the base branch alone is not the change's.
    since = _git(repo, "merge-base", base, head).strip()
    try:
        tracked = check._blobs_at(repo, since, ".")
        rules = check._rule_blobs(repo, tracked, checks, skip=set())
        lines = check._tool_config_changes(repo, tracked, checks, skip=set(rules),
                                           read=lambda p: _show(repo, head, p))
    except check.ToolFailure as e:
        raise GitError(str(e)) from None
    configs = {line.split(": ", 1)[1].split(" [")[0].split(" (no longer")[0] for line in lines}
    return sorted(p for p in paths if (p in rules or p in configs) and not p.startswith(OWN_PREFIXES))


def judge(repo: Path, base: str, head: str, settings: dict) -> tuple[int, list[str], list[str]]:
    """(tier, reason lines, blockers of `would be 0`, each naming what triggered it)."""
    paths = changed_paths(repo, base, head)
    comps = settings["components"]
    tier, reasons = 1, ["any change needs one person"]
    hits = {}  # blocker category -> subjects (component names or paths)
    two = [p for p in paths if any(_glob_matches(p, g) for g in settings["two_person"])]
    if two:
        tier = 2
        reasons.append(f"two-person path: {_listed(two)}")
        hits["two-person path"] = two
    owners = {o["name"]: o for p in paths if (o := _owner(p, comps))}
    if owners:
        rates = revert_rates(repo, base, settings["window"], comps)
        for name in sorted(owners):
            rate = rates.get(name, 0)
            if rate > settings["threshold"]:
                tier = min(tier + 1, 2)
                reasons.append(f"revert rate {round(rate, 4):g} above {settings['threshold']:g} for {name}")
                hits.setdefault("revert rate", []).append(name)
    own = [p for p in paths if p.startswith(OWN_PREFIXES)]
    if own:
        hits["workflow or .slop-dr path"] = own
    guarded = guarded_changes(repo, base, head, paths)
    if guarded:
        hits["guardrail change"] = guarded
    always = [p for p in paths if any(_glob_matches(p, g) for g in settings["always_person"])]
    if always:
        hits["always-person path"] = always
    if owners:
        known, floor = base_levels(repo, base), settings["min_level"]
        for name in owners:
            # null (no applicable check) is ignored; a level that is not an int counts as unknown
            if name not in known or any(lv is not None and (isinstance(lv, bool) or not isinstance(lv, int))
                                        for lv in known[name].values()):
                hits.setdefault("levels unknown", []).append(name)
            elif any(lv is not None and lv < floor for lv in known[name].values()):
                hits.setdefault(f"component below level {floor}", []).append(name)
    sensitive = [name for name, o in owners.items() if o["sensitive"]]
    if sensitive:
        hits["sensitive component"] = sensitive
    if not fresh_trailer(repo, head):
        hits["no fresh proven trailer"] = []
    return tier, sorted(reasons), [_blocker(c, hits[c]) for c in sorted(hits)]


def count_approvals(reviews, head_sha: str) -> int:
    """Per login, the latest approved / changes-requested / dismissed review; approved, on the head, by a User."""
    if not (isinstance(reviews, list) and all(isinstance(r, dict) for r in reviews)):
        raise ValueError("reviews must be a JSON list of review objects")
    latest = {}

    def order(r):
        return (str(r.get("submitted_at") or ""), r.get("id") if isinstance(r.get("id"), int) else 0)
    for r in sorted(reviews, key=order):
        user = r.get("user")
        if isinstance(user, dict) and isinstance(user.get("login"), str) and \
                r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[user["login"]] = r
    return sum(r["state"] == "APPROVED" and r.get("commit_id") == head_sha and r["user"].get("type") == "User"
               for r in latest.values())


class NotCounted(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would resend the Authorization header to wherever a redirect points; a redirect is an HTTP error."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _next_link(header: str | None) -> str | None:
    for part in (header or "").split(","):
        m = re.fullmatch(r'\s*<([^>]*)>\s*;\s*rel="next"\s*', part)
        if m:
            return m[1]
    return None


def fetch_reviews(head_sha: str) -> list:
    env = os.environ
    for key in ("GITHUB_EVENT_PATH", "GITHUB_REPOSITORY", "GITHUB_TOKEN"):
        if not env.get(key):
            raise NotCounted(f"no {key}")
    try:
        pr = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())["pull_request"]
        number, event_head = int(pr["number"]), pr["head"]["sha"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise NotCounted(f"no pull request in event ({type(e).__name__})") from None
    if event_head != head_sha:
        raise NotCounted("event head is not the head ref")
    api = env.get("GITHUB_API_URL") or "https://api.github.com"
    api = api.rstrip("/")
    url, reviews = f"{api}/repos/{env['GITHUB_REPOSITORY']}/pulls/{number}/reviews?per_page=100", []
    while url:
        # The token goes only to the API host.
        if not url.startswith(api + "/"):
            raise NotCounted("next page off the API URL")
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {env['GITHUB_TOKEN']}",
                                                   "Accept": "application/vnd.github+json"})
        try:
            with _OPENER.open(req, timeout=20) as resp:
                page = json.loads(resp.read())
                url = _next_link(resp.headers.get("Link"))
        except urllib.error.HTTPError as e:
            raise NotCounted(f"HTTP {e.code}") from None
        except (OSError, ValueError, http.client.HTTPException) as e:  # network, timeout, bad body: never echo it
            raise NotCounted(type(e).__name__) from None
        if not isinstance(page, list):
            raise NotCounted("response is not a list")
        reviews += page
    return reviews


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="tier.py", description="Slop Doctor risk tier.")
    parser.add_argument("--base-ref", required=True, help="the branch the change merges into")
    parser.add_argument("--repo", type=Path, default=HERE.parent.parent,
                        help="repository root (default: two levels above this script)")
    parser.add_argument("--head-ref", default="HEAD", help="the change's head commit (default: HEAD)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--reviews-file", type=Path, help="JSON list of pull request reviews")
    source.add_argument("--github", action="store_true", help="fetch the reviews from GitHub Actions' context")
    args = parser.parse_args(argv)
    try:
        base, head = _commit(args.repo, args.base_ref), _commit(args.repo, args.head_ref)
        settings = load_settings(args.repo, base, head)
        if settings["mode"] == "off":
            lines = ["slop-dr tier: off"]
        else:
            tier, reasons, blockers = judge(args.repo, base, head, settings)
            approvals = None
            if args.reviews_file:
                approvals = count_approvals(json.loads(args.reviews_file.read_text()), head)
                counted = f"{approvals} of {tier} on {head[:12]}"
            elif args.github:
                try:
                    approvals = count_approvals(fetch_reviews(head), head)
                    counted = f"{approvals} of {tier} on {head[:12]}"
                except (NotCounted, ValueError) as e:
                    counted = f"not counted ({e})"
            else:
                counted = "not counted"
            lines = [f"slop-dr tier: {tier} ({settings['mode']})", *(f"reason: {r}" for r in reasons),
                     f"would be 0: {'no (' + ', '.join(blockers) + ')' if blockers else 'yes'}",
                     f"approvals: {counted}"]
    except (GitError, OSError, TypeError, ValueError) as e:
        print(f"slop-dr tier: error: {e}", file=sys.stderr)
        return 2
    text = "\n".join(lines) + "\n"
    print(text, end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("```\n" + text + "```\n")
    if settings["mode"] == "enforce" and (approvals is None or approvals < tier):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
