#!/usr/bin/env python3
# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Slop Doctor ratchet: fail CI on lint violations that are not in the recorded baseline.

Standalone: standard library only, imports nothing from the slopdr package, so it can be
copied alone into a repository as .slop-dr/bin/check.py.
"""
import argparse
import configparser
import difflib
import fnmatch
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

# Before any definition: their annotations need a newer Python. Keep this file parseable by 3.8.
if sys.hexversion < 0x030B0000:  # 3.11.0
    sys.stderr.write(f"Slop Doctor needs Python 3.11 or newer (found {sys.version_info[0]}.{sys.version_info[1]})\n")
    sys.exit(2)

# Loading a normalizer would otherwise write a __pycache__/ beside it, inside the repository, where it gets
# committed and then differs from run to run.
sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
SUPPRESSIONS_TOOL = "suppressions"
ZERO_SHA = re.compile(r"0{40}|0{64}")  # GitHub's `before` on the first push of a branch


class ToolFailure(Exception):
    """A lint tool could not be run or its output could not be read."""


def list_files(repo: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files", "-z", "-co", "--exclude-standard"],
        cwd=repo, capture_output=True,
    )
    if proc.returncode == 0:
        names = [n for n in proc.stdout.decode("utf-8", "surrogateescape").split("\0") if n]
        # Tracked files deleted in the work tree and submodule entries are not files to scan.
        return sorted(n for n in set(names) if (repo / n).is_file())
    found = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            found.append(Path(root, name).relative_to(repo).as_posix())
    return sorted(found)


def rel_posix(path: str, repo: Path, cwd: Path) -> str:
    p = path.replace("\\", "/")
    full = Path(p) if os.path.isabs(p) else Path(cwd) / p
    rel = os.path.relpath(os.path.normpath(full), os.path.normpath(repo))
    if rel == ".." or rel.startswith("../"):
        # The tool may print a symlink-resolved path (e.g. /private/tmp on macOS).
        resolved = os.path.relpath(Path(full).resolve(), Path(repo).resolve())
        if not (resolved == ".." or resolved.startswith("../")):
            rel = resolved
    return Path(rel).as_posix()


def _generic(stdout: str) -> list[dict]:
    return json.loads(stdout)


def load_normalizer(fmt: str, normalizers_dir: Path) -> Callable[[str], list[dict]]:
    if fmt == "generic":
        return _generic
    if not re.fullmatch(r"[A-Za-z0-9_]+", fmt):
        raise ToolFailure(f"invalid format name {fmt!r}")
    file = Path(normalizers_dir) / f"{fmt}.py"
    if not file.is_file():
        raise ToolFailure(f"no normalizer for format {fmt!r} at {file}")
    try:
        spec = importlib.util.spec_from_file_location(f"slopdr_normalizer_{fmt}", file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.normalize
    except Exception as e:
        raise ToolFailure(f"could not load normalizer {file}: {e}") from e


def _valid(item) -> bool:
    return (
        isinstance(item, dict)
        and isinstance(item.get("rule"), str)
        and isinstance(item.get("path"), str)
        and isinstance(item.get("line"), int) and not isinstance(item.get("line"), bool)
        and isinstance(item.get("message"), str)
    )


def run_check(entry: dict, repo: Path, normalizers_dir: Path, reveal: bool = False) -> list[dict]:
    """Run one check. `reveal` allows tool output in failure messages (no sensitive component)."""
    tool, command = entry["tool"], entry["command"]
    cwd = Path(repo) / entry["cwd"]
    normalize = load_normalizer(entry["format"], normalizers_dir)
    try:
        proc = subprocess.run(
            command, shell=True, cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
        )
    except OSError as e:
        raise ToolFailure(f"{tool}: could not run {command!r} in {entry['cwd']!r}: {e}") from e
    where = f"{tool}: command {command!r} exited {proc.returncode}"
    stderr = (proc.stderr.strip()[-2000:] if reveal
              else f"output withheld (sensitive component); re-run locally: {command}")
    if proc.returncode == 127 and (missing := _not_found(proc.stderr)):
        raise ToolFailure(f"{tool}: {missing!r} was not found on PATH (command {command!r} exited 127); "
                          "install it where the check runs (in CI: the workflow's install steps)")
    # 126/127: not executable / not found. Negative or >128: killed by a signal, so any
    # output may be truncated and must not be read as a smaller violation count.
    if proc.returncode in (126, 127) or proc.returncode < 0 or proc.returncode > 128:
        raise ToolFailure(f"{where}\n{stderr}")
    try:
        items = normalize(proc.stdout)
    except Exception as e:
        # A normalizer's exception may quote the output it could not read.
        raise ToolFailure(f"{where}; output could not be parsed" + (f": {e}" if reveal else "")
                          + f"\n{stderr}") from e
    if not isinstance(items, list) or not all(_valid(i) for i in items):
        raise ToolFailure(f"{where}; output is not a list of violations with rule, path, line, message")
    if proc.returncode != 0 and not items:
        raise ToolFailure(f"{where} and reported no violations\n{stderr}")
    violations = [
        {"tool": tool, "rule": i["rule"], "path": rel_posix(i["path"], Path(repo), cwd),
         "line": i["line"], "message": i["message"]}
        for i in items
    ]
    return [v for v in violations if not _ours(v["path"])]


def _ours(path: str) -> bool:
    """Slop Doctor's own files (the vendored scripts, deliberate bad fixtures, baselines) are never counted, in a
    nested .slop-dr/ too: a copy vendored into a subfolder by mistake must not turn the real ratchet red."""
    return ".slop-dr" in path.split("/")


# The shell's own message for a missing program: `sh: 1: ruff: not found`, `bash: ruff: command not found`,
# `/bin/sh: ruff: command not found`. Only a word that looks like a program name is taken from it, so nothing else
# of the (possibly sensitive) output is shown.
NOT_FOUND = re.compile(r"^[^:\n]*sh(?:: line \d+|: \d+)?: ([\w./+@-]{1,100}): "
                       r"(?:command not found|not found|No such file or directory)\s*$", re.MULTILINE)


def _not_found(stderr: str) -> str | None:
    m = NOT_FOUND.search(stderr or "")
    return m.group(1) if m else None


def _bytes_pattern(regex: str) -> re.Pattern | None:
    """The same pattern over bytes, for a cheap whole-file pre-check; None when it cannot be one."""
    try:
        return re.compile(regex.encode("ascii"), re.MULTILINE)
    except (UnicodeEncodeError, re.error):
        return None


def _gated(repo: Path, gate: dict, files: list[str]) -> bool:
    rx, globs = re.compile(gate.get("regex", "(?!)"), re.MULTILINE), gate.get("globs", [])
    # a glob matches the file name, or with a slash in it the whole path (`.github/workflows/*`)
    return any(any(fnmatch.fnmatchcase(rel if "/" in g else rel.rsplit("/", 1)[-1], g) for g in globs)
               and rx.search((Path(repo) / rel).read_text(encoding="utf-8", errors="replace")) for rel in files)


def scan_suppressions(repo: Path, patterns: list[dict], files: list[str]) -> list[dict]:
    # two stacks may list one pattern (generic's and go's nolint): each name is scanned once
    patterns = list({p["name"]: p for p in patterns}.values())
    # a pattern with a `gate` counts only where a file its globs name matches its regex (a coverage-ignore pragma
    # is a suppression where a coverage threshold fails the run)
    patterns = [p for p in patterns if not isinstance(p.get("gate"), dict) or _gated(repo, p["gate"], files)]
    compiled = [(p["name"], re.compile(p["regex"]), _bytes_pattern(p["regex"]), p["globs"]) for p in patterns]
    found = []
    for rel in files:
        base = rel.rsplit("/", 1)[-1]
        active = [(n, rx, quick) for n, rx, quick, globs in compiled
                  if any(fnmatch.fnmatchcase(base, g) for g in globs)]
        if not active:
            continue
        data = (Path(repo) / rel).read_bytes()
        # Most files hold no suppression: one search over the raw bytes skips decoding and line splitting.
        active = [(n, rx) for n, rx, quick in active if quick is None or quick.search(data)]
        if not active:
            continue
        text = data.decode("utf-8", "replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, rx in active:
                if rx.search(line):
                    found.append({"tool": SUPPRESSIONS_TOOL, "rule": name, "path": rel,
                                  "line": lineno, "message": name})  # never the source line
    return found


def baseline_dir(repo: Path) -> Path:
    return Path(repo) / ".slop-dr" / "baseline"


def baseline_path(repo: Path, tool: str, rule: str) -> Path:
    name = f"{tool}--{rule}".replace("/", "__")
    name = re.sub(r"[^A-Za-z0-9@._-]", "_", name)
    return baseline_dir(repo) / f"{name}.json"


def write_baseline(repo, tool, rule, paths: dict[str, int]) -> None:
    path = baseline_path(repo, tool, rule)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"tool": tool, "rule": rule, "total": sum(paths.values()), "paths": paths}
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _key_baselines(named: list[tuple[str, str]], strict: bool = True) -> dict[tuple[str, str], dict]:
    """Parse (filename, text) pairs into baselines keyed by (tool, rule).

    Not `strict` for the base ref's files: a change cannot edit those, so rejecting them would leave no change
    that could pass, including the one that repairs them. The totals the growth check reads are still checked.
    """
    out = {}
    for name, text in named:
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ValueError(f"baseline {name} is not valid JSON: {e}") from None
        if not (isinstance(data, dict) and isinstance(data.get("tool"), str)
                and isinstance(data.get("rule"), str) and isinstance(data.get("total"), int)
                and isinstance(data.get("paths"), dict)):
            raise ValueError(f"baseline {name} is malformed")
        if strict and not (_count(data["total"]) and all(_count(n) for n in data["paths"].values())):
            raise ValueError(f"baseline {name}: counts must be whole numbers of 0 or more")
        if strict and sum(data["paths"].values()) != data["total"]:
            # A hand edit to one side only: which one the author meant cannot be told.
            raise ValueError(f"baseline {name}: total {data['total']} is not the sum of its paths "
                             f"({sum(data['paths'].values())}); re-record it with check.py baseline")
        key = (data["tool"], data["rule"])
        if key in out:
            # Two files for one rule would let the larger silently win.
            raise ValueError(f"baseline {name} duplicates tool {key[0]!r} rule {key[1]!r}")
        out[key] = data
    return out


def _count(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and n >= 0


def load_baselines(repo: Path) -> dict[tuple[str, str], dict]:
    files = sorted(baseline_dir(repo).glob("*.json"))
    return _key_baselines([(f".slop-dr/baseline/{f.name}", f.read_text()) for f in files])


def _counts(violations: list[dict]) -> dict[tuple[str, str], dict[str, int]]:
    counts: dict[tuple[str, str], dict[str, int]] = {}
    for v in violations:
        paths = counts.setdefault((v["tool"], v["rule"]), {})
        paths[v["path"]] = paths.get(v["path"], 0) + 1
    return counts


def compare(violations: list[dict], baselines: dict) -> list[dict]:
    found: dict[tuple[str, str, str], list[dict]] = {}
    for v in sorted(violations, key=lambda v: v["line"]):
        found.setdefault((v["tool"], v["rule"], v["path"]), []).append(v)
    regressions = []
    for key, paths in sorted(_counts(violations).items()):
        base = baselines.get(key, {})
        base_total = base.get("total", 0)
        current_total = sum(paths.values())
        if current_total <= base_total:
            continue
        base_paths = base.get("paths", {})
        rose = [
            {"path": p, "baseline": base_paths.get(p, 0), "current": n, "violations": found[(*key, p)]}
            for p, n in sorted(paths.items()) if n > base_paths.get(p, 0)
        ]
        regressions.append({"tool": key[0], "rule": key[1], "baseline_total": base_total,
                            "current_total": current_total, "paths": rose})
    return regressions


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def baseline_growth(repo: Path, base_ref: str) -> list[str]:
    if ZERO_SHA.fullmatch(base_ref):
        return []
    # An unknown ref (e.g. a shallow CI clone) must fail loudly, not look like "all files are new".
    if _git(repo, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}").returncode != 0:
        raise ToolFailure(f"base ref {base_ref!r} not found; fetch it before running the check")
    listing = _git(repo, "ls-tree", "-r", "--name-only", base_ref, "--", ".slop-dr/baseline/")
    if listing.returncode != 0:
        raise ToolFailure(f"git ls-tree {base_ref} failed: {listing.stderr.strip()}")
    old = []
    for name in sorted(listing.stdout.splitlines()):
        if not name.endswith(".json"):
            continue
        shown = _git(repo, "show", f"{base_ref}:./{name}")
        if shown.returncode != 0:
            raise ToolFailure(f"git show {base_ref}:{name} failed: {shown.stderr.strip()}")
        old.append((f"{base_ref}:{name}", shown.stdout))
    # Matched by (tool, rule), not filename, so renaming a baseline file cannot hide growth.
    before = _key_baselines(old, strict=False)
    messages = []
    for key, now in sorted(load_baselines(repo).items()):
        if key in before and now["total"] > before[key]["total"]:
            messages.append(f"baseline for {key[0]} {key[1]} grew from {before[key]['total']} "
                            f"to {now['total']} since {base_ref}")
    return messages


WORKFLOWS = [".github/workflows/slop-dr.yml", ".github/workflows/slop-dr-tier.yml"]
BIN_DIR = ".slop-dr/bin/"
RULE_DIRS = (".slop-dr/checkers/", ".slop-dr/rules/")  # custom checkers and ast-grep rules from the encode scaffolds
PATHS_DEFAULT = {"paths": ["*"]}  # a check entry without paths covers every file


def _show(repo: Path, ref: str, path: str) -> str | None:
    """A file's text at `ref`, or None when the ref has no such file."""
    listing = _git(repo, "ls-tree", "--name-only", ref, "--", path)
    if listing.returncode != 0:
        raise ToolFailure(f"git ls-tree {ref} failed: {listing.stderr.strip()}")
    if not listing.stdout.strip():
        return None
    shown = _git(repo, "show", f"{ref}:./{path}")
    if shown.returncode != 0:
        raise ToolFailure(f"git show {ref}:{path} failed: {shown.stderr.strip()}")
    return shown.stdout


def _blobs_at(repo: Path, ref: str, path: str) -> dict[str, str]:
    """{path: blob hash} for the files under `path` at `ref`."""
    listing = _git(repo, "ls-tree", "-r", "-z", ref, "--", path)
    if listing.returncode != 0:
        raise ToolFailure(f"git ls-tree {ref} failed: {listing.stderr.strip()}")
    out = {}
    for line in filter(None, listing.stdout.split("\0")):
        meta, name = line.split("\t", 1)
        out[name] = meta.split()[2]
    return out


def _blobs_now(repo: Path, names: list[str]) -> dict[str, str]:
    if not names:
        return {}
    hashed = _git(repo, "hash-object", "--", *names)
    if hashed.returncode != 0:
        raise ToolFailure(f"git hash-object failed: {hashed.stderr.strip()}")
    return dict(zip(names, hashed.stdout.split()))


def _file_changes(label: str, before: dict[str, str], now: dict[str, str], added: bool = True) -> list[str]:
    out = [f"{label} removed: {p}" for p in before if p not in now]
    out += [f"{label} changed: {p}" for p in before if p in now and before[p] != now[p]]
    if added:
        out += [f"{label} added: {p}" for p in now if p not in before]
    return out


def _by_key(items, key) -> dict:
    return {key(i): i for i in items if isinstance(i, dict)} if isinstance(items, list) else {}


def guardrail_changes(repo: Path, base_ref: str, suppressions_file: Path) -> tuple[list[str], str]:
    """Weakenings of the guardrail since `base_ref`, sorted, and the base's mode (observe or enforce)."""
    if ZERO_SHA.fullmatch(base_ref):
        return [], "observe"
    text = _show(repo, base_ref, ".slop-dr/config.json")
    if text is None:
        return [], "observe"  # first adoption: nothing to weaken
    try:
        old = json.loads(text)
    except ValueError as e:
        raise ValueError(f"{base_ref}:.slop-dr/config.json: {e}") from e
    old = old if isinstance(old, dict) else {}
    # The base decides, so a change cannot switch enforcement off for itself.
    mode = "enforce" if old.get("guardrail_changes") == "enforce" else "observe"
    new = _read_config(repo)
    new = new if isinstance(new, dict) else {}
    lines = []
    if mode == "enforce" and new.get("guardrail_changes") != "enforce":
        lines.append("guardrail_changes switched from enforce to observe")

    def check_key(e):
        return (e.get("tool"), e.get("cwd"))
    now_checks = _by_key(new.get("checks"), check_key)
    for key, e in _by_key(old.get("checks"), check_key).items():
        where = f"tool={key[0]} cwd={key[1]}"
        if key not in now_checks:
            lines.append(f"check entry removed: {where}")
            continue
        n = now_checks[key]
        # Names of the keys only: the command text may be sensitive.
        changed = [k for k in ("command", "format", "paths")
                   if e.get(k, PATHS_DEFAULT.get(k)) != n.get(k, PATHS_DEFAULT.get(k))]
        if changed:
            lines.append(f"check entry changed: {where} ({', '.join(changed)})")

    now_comps = _by_key(new.get("components"), lambda c: c.get("name"))
    for name, c in _by_key(old.get("components"), lambda c: c.get("name")).items():
        if c.get("sensitive", True) is not False and now_comps.get(name, {}).get("sensitive") is False:
            lines.append(f"component no longer sensitive: {name}")
    for name in sorted(set(_enforced_patterns(old)) - set(_enforced_patterns(new))):
        lines.append(f"enforced pattern dropped: {name}")
    widened = sorted(set(_exclude(new)) - set(_exclude(old)))
    if widened:
        lines.append(f"exclude widened: {', '.join(widened)}")

    rel = os.path.relpath(Path(suppressions_file).resolve(), Path(repo).resolve())
    inside = not (rel == ".." or rel.startswith(".." + os.sep))
    # When CI runs the base branch's copy from outside the repo, the repo's own pattern file is the one the change
    # may have edited, so that is the one compared.
    rel = Path(rel).as_posix() if inside else BIN_DIR + "suppressions.json"
    old_text = _show(repo, base_ref, rel)
    if old_text is not None:
        before = _by_key(json.loads(old_text), lambda p: p.get("name"))
        # A deleted file counts as no patterns.
        now = _by_key(_load_patterns(Path(repo) / rel) or [], lambda p: p.get("name"))
        for name, p in before.items():
            if name not in now:
                lines.append(f"suppression pattern removed: {name}")
                continue
            changed = [k for k in ("regex", "globs") if p.get(k) != now[name].get(k)]
            # Becoming observed stops a pattern failing the check; the reverse is not a weakening.
            if now[name].get("observed") is True and p.get("observed") is not True:
                changed.append("observed")
            if changed:
                lines.append(f"suppression pattern changed: {name} ({', '.join(changed)})")

    # Bytecode left by loading normalizers is not part of the guardrail.
    # The suppression file is compared pattern by pattern above, so adding a pattern prints nothing.
    bin_now = [f for f in list_files(repo) if f.startswith(BIN_DIR) and "__pycache__/" not in f and f != rel]
    # The same on both sides: bytecode committed at the base is not a bin file either.
    bin_before = {p: h for p, h in _blobs_at(repo, base_ref, BIN_DIR).items()
                  if p != rel and "__pycache__/" not in p}
    if bin_before or not bin_now:
        lines += _file_changes("bin file", bin_before, _blobs_now(repo, bin_now))
    else:  # adopting the ratchet: one line, not one per script
        lines.append(f"bin file added: {BIN_DIR} ({len(bin_now)} files; the base had none)")
    for wf in WORKFLOWS:
        wf_now = [wf] if (Path(repo) / wf).is_file() else []
        lines += _file_changes("workflow", _blobs_at(repo, base_ref, wf), _blobs_now(repo, wf_now), added=False)
    tracked = _blobs_at(repo, base_ref, ".")
    rules_before = _rule_blobs(repo, tracked, old.get("checks"), skip={rel, *WORKFLOWS})
    now = _blobs_now(repo, [p for p in rules_before if (Path(repo) / p).is_file()])
    # The CI workflow restores the base's checkers and rules into the working tree before this runs, so the working
    # tree alone would show the base's copies: the committed head is read too, and a change in either counts.
    head = _blobs_at(repo, "HEAD", ".") if _git(repo, "rev-parse", "--verify", "--quiet", "HEAD").returncode == 0 \
        else now
    for p, blob in rules_before.items():
        if p not in now or p not in head:
            lines.append(f"rule file removed: {p}")
        elif now[p] != blob or head[p] != blob:
            lines.append(f"rule file changed: {p}")
    lines += _tool_config_changes(repo, tracked, old.get("checks"), skip={rel, *WORKFLOWS, *rules_before})
    return sorted(lines), mode


# The config files each format's tool reads without being told, looked for in the check's cwd and every folder
# above it up to the repository root. `file#section` is a file other tools share: only the tool's own section of
# it is compared, so an unrelated edit to the file is not reported.
TOOL_CONFIGS = {
    "ruff": ("ruff.toml", ".ruff.toml", "pyproject.toml#tool.ruff"),
    "mypy": ("mypy.ini", ".mypy.ini", "pyproject.toml#tool.mypy", "setup.cfg#mypy"),
    "pyright": ("pyrightconfig.json", "pyproject.toml#tool.pyright"),
    "eslint": (*(f"eslint.config.{e}" for e in ("js", "mjs", "cjs", "ts", "mts", "cts")),
               *(f".eslintrc{e}" for e in ("", ".js", ".cjs", ".json", ".yaml", ".yml")), "package.json#eslintConfig"),
    "tsc": ("tsconfig.json",),
    "golangci": tuple(f".golangci.{e}" for e in ("yml", "yaml", "toml", "json")),
    "ast_grep": ("sgconfig.yml", "sgconfig.yaml"),
    # clippy runs through a generic entry (a wrapper script); a lint is switched off in Cargo.toml's lint tables, in
    # clippy.toml, or by a `-A` in the rustflags of a .cargo config.
    "clippy": ("Cargo.toml#lints", "Cargo.toml#workspace.lints", "clippy.toml", ".clippy.toml",
               ".cargo/config.toml", ".cargo/config"),
}


def _config_tool(entry: dict) -> str | None:
    """The TOOL_CONFIGS key of a check entry: its format, or clippy for a generic entry that runs clippy."""
    if entry.get("format") in TOOL_CONFIGS:
        return entry["format"]
    if any("clippy" in v for v in (entry.get("tool"), entry.get("command")) if isinstance(v, str)):
        return "clippy"
    return None


def _up_from(cwd) -> list[str]:
    """The check's cwd and each folder above it, as repo-relative prefixes ("" for the root); none outside the repo."""
    d = Path(os.path.normpath(cwd if isinstance(cwd, str) else ".")).as_posix()
    if d == ".." or d.startswith("../") or os.path.isabs(d):
        return []
    out = []
    while d not in (".", ""):
        out.append(d + "/")
        d = os.path.dirname(d)
    return out + [""]


def _blob_text(repo: Path, blob: str, path: str) -> str:
    shown = _git(repo, "cat-file", "blob", blob)
    if shown.returncode != 0:
        raise ToolFailure(f"reading {path} at the base failed: {shown.stderr.strip()}")
    return shown.stdout


def _tool_part(path: str, section: str | None, text: str | None) -> str | None:
    """What the tool reads of a config file: all of it, or the one section of a shared file (None when it has
    none). A file that does not parse is compared whole."""
    if text is not None and PurePosixPath(path).name in ("sgconfig.yml", "sgconfig.yaml"):
        # A comment line or a blank line changes nothing ast-grep reads.
        return "\n".join(line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#"))
    if text is None or section is None:
        return text
    try:
        if path.endswith(".toml"):
            import tomllib  # here, so the script still starts, and says why it stops, on a Python without it
            value = tomllib.loads(text)
            for key in section.split("."):
                value = value.get(key) if isinstance(value, dict) else None
        elif path.endswith(".cfg"):
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(text)
            # mypy reads [mypy] and the per-module [mypy-<pattern>] sections.
            value = {s: dict(parser[s]) for s in parser.sections() if s == section or s.startswith(section + "-")}
            value = value or None
        else:
            value = json.loads(text)
            value = value.get(section) if isinstance(value, dict) else None
    except (ValueError, configparser.Error):  # tomllib's decode error is a ValueError
        return text
    return None if value is None else json.dumps(value, sort_keys=True)


def _working_tree(repo: Path):
    def read(path: str) -> str | None:
        file = Path(repo) / path
        return file.read_text(encoding="utf-8", errors="replace") if file.is_file() else None
    return read


def _ledger_rules(repo: Path, tracked: dict[str, str]) -> list[str]:
    """The rule ids of the base's ledger entries (the base's, so deleting an entry cannot hide its rule)."""
    rules = set()
    for path, blob in tracked.items():
        if path.startswith(".slop-dr/ledger/") and path.endswith(".json"):
            try:
                data = json.loads(_blob_text(repo, blob, path))
            except (ValueError, ToolFailure):
                continue
            if isinstance(data, dict) and isinstance(data.get("rule"), str) and data["rule"].strip():
                rules.add(data["rule"].strip())
    return sorted(rules)


def _named(rule: str, text: str) -> bool:
    """Whether a config text names the rule, whole or by its last part (`clippy::unwrap_used` as `unwrap_used`)."""
    names = {rule, re.split(r"::|/", rule)[-1]}
    return any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text) for n in names if n)


def _tool_config_changes(repo: Path, tracked: dict[str, str], checks, skip: set[str], read=None) -> list[str]:
    """A line for each default config file of a base check's tool that was added, removed or changed. `read` gives
    a file's text now (default: the working tree)."""
    read = read or _working_tree(repo)
    wanted = set()
    for e in checks if isinstance(checks, list) else []:
        if isinstance(e, dict) and (tool := _config_tool(e)):
            for prefix in _up_from(e.get("cwd")):
                for spec in TOOL_CONFIGS[tool]:
                    name, _, section = spec.partition("#")
                    wanted.add((prefix + name, section or None))
    lines, rules = [], None
    for path, section in sorted(wanted):
        if path in skip or path.startswith(BIN_DIR):
            continue
        before = _tool_part(path, section, _blob_text(repo, tracked[path], path)) if path in tracked else None
        now = _tool_part(path, section, read(path))
        if before != now:
            state = "added" if before is None else "removed" if now is None else "changed"
            line = f"tool config {state}: {path}" + (f" [{section}]" if section else "")
            if before is not None:
                # A ledger rule the config named and no longer names tells a weakening from an ordinary edit.
                rules = _ledger_rules(repo, tracked) if rules is None else rules
                gone = [r for r in rules if _named(r, before) and not _named(r, now or "")]
                if gone:
                    line += f" (no longer names {', '.join(gone)})"
            lines.append(line)
    return lines


def _sg_rule_dirs(text: str) -> list[str]:
    """The `ruleDirs` of an sgconfig.yml, as a block list or a flow list (no YAML parser in the standard library)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"ruleDirs:\s*(.*)$", line)
        if not m:
            continue
        rest = m.group(1).split("#")[0].strip()
        if rest.startswith("["):
            items = rest.strip("[]").split(",")
        else:
            items = []
            for nxt in lines[i + 1:]:
                item = nxt.strip()
                if not item or item.startswith("#"):
                    continue
                if not item.startswith("-"):
                    break
                items.append(item[1:])
        return [x for x in (i.split("#")[0].strip().strip("'\"") for i in items) if x]
    return []


def _rule_blobs(repo: Path, tracked: dict[str, str], checks, skip: set[str]) -> dict[str, str]:
    """{path: blob} at the base for checker scripts, ast-grep rules (under .slop-dr/rules/ or a `ruleDirs` folder of
    the sgconfig.yml a base ast_grep check finds), and repo files named in a base check command.

    Files already compared elsewhere (.slop-dr/bin/, workflows, the suppression file) are left out.
    """
    named = {p for p in tracked if p.startswith(RULE_DIRS)}
    for e in checks if isinstance(checks, list) else []:
        if isinstance(e, dict) and e.get("format") == "ast_grep":
            for prefix in _up_from(e.get("cwd")):
                for sg in (prefix + "sgconfig.yml", prefix + "sgconfig.yaml"):
                    if sg in tracked:
                        for d in _sg_rule_dirs(_blob_text(repo, tracked[sg], sg)):
                            folder = Path(os.path.normpath(prefix + d)).as_posix() + "/"
                            named |= {p for p in tracked if p.startswith(folder)}
    for e in checks if isinstance(checks, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get("command"), str):
            continue
        cwd = e.get("cwd") if isinstance(e.get("cwd"), str) else "."
        try:
            words = shlex.split(e["command"])
        except ValueError:
            words = e["command"].split()
        for w in words:
            for base in (cwd, "."):
                p = Path(os.path.normpath(os.path.join(base, w))).as_posix()
                if p in tracked and not (Path(repo) / p).is_dir():  # a submodule is not a rule file
                    named.add(p)
    return {p: tracked[p] for p in sorted(named) if not p.startswith(BIN_DIR) and p not in skip}


def _read_config(repo: Path) -> dict:
    file = Path(repo) / ".slop-dr" / "config.json"
    try:
        return json.loads(file.read_text())
    except ValueError as e:
        raise ValueError(f"{file}: {e}") from e


# The config's keys, one list for slopdr and every vendored script, so CI refuses what the audit refuses: a misspelt
# key would otherwise leave its setting at the default without a word. Keys drafting writes for review
# (exclude_reasons, folded, notes, proposed_kinds) are accepted though nothing reads them.
KINDS = ("unclassified", "ui", "agent-pipeline", "api", "cli", "data-model", "native-app", "library")
TOP_KEYS = ("version", "components", "checks", "revert_window", "reviewed", "guardrail_changes", "exclude", "tier",
            "garden", "enforce_patterns", "exclude_reasons", "folded", "notes")
COMPONENT_KEYS = ("name", "stack", "paths", "kind", "sensitive", "trust_level", "commands", "verify", "tools",
                  "declared", "proposed_kinds")
CHECK_KEYS = ("tool", "format", "command", "cwd", "paths")
COMMAND_KEYS = ("doctor", "verify", "drift", "migrate", "cli", "index", "run", "replay")
VERIFY_KEYS = ("threshold", "live_threshold", "live_runs", "local_cases_dir", "invariants", "required_tags",
               "not_met_outcomes", "coverage_exclude", "e2e", "snapshots", "contract", "cases_dir", "compat_dir",
               "contract_tests", "property_tests")
TIER_KEYS = ("mode", "always_person", "two_person", "revert_threshold", "min_level")
GARDEN_KEYS = ("instruction_line_budget",)


def unknown_key(obj: dict, known, inner=()) -> str | None:
    """The first key of obj not in known, quoted, with the likely spelling when one is close, or a note that it
    belongs in a component when it is one of inner's keys; else None."""
    extra = sorted(set(obj) - set(known))
    if not extra:
        return None
    if extra[0] in inner:
        return f"{json.dumps(extra[0])} (it belongs inside a component)"
    close = difflib.get_close_matches(extra[0], list(known), n=1)
    return json.dumps(extra[0]) + (f" (did you mean {json.dumps(close[0])}?)" if close else "")


def key_problems(config) -> list[str]:
    """Unknown keys, unknown kinds and check entries without their four strings, worded as slopdr words them."""
    if not isinstance(config, dict):
        return []
    out = []
    if u := unknown_key(config, TOP_KEYS, COMPONENT_KEYS):
        out.append(f"unknown key {u}")
    for block, known in (("tier", TIER_KEYS), ("garden", GARDEN_KEYS)):
        if isinstance(config.get(block), dict) and (u := unknown_key(config[block], known)):
            out.append(f"{json.dumps(block)} has unknown key {u}")
    checks = config.get("checks")
    for i, e in enumerate(checks if isinstance(checks, list) else []):
        if not (isinstance(e, dict) and all(isinstance(e.get(k), str) for k in CHECK_KEYS[:4])):
            out.append(f"check {i} needs string tool, format, command and cwd"
                       + (f" (unknown key {u})" if isinstance(e, dict) and (u := unknown_key(e, CHECK_KEYS)) else ""))
        elif u := unknown_key(e, CHECK_KEYS):
            out.append(f"check {i} ({e['tool']}): unknown key {u}")
    comps = config.get("components")
    for c in comps if isinstance(comps, list) else []:
        if not (isinstance(c, dict) and isinstance(c.get("name"), str)):
            continue
        where = f"component {c['name']!r}"
        if u := unknown_key(c, COMPONENT_KEYS):
            out.append(f"{where}: unknown key {u}")
        if c.get("kind", "unclassified") not in KINDS:
            out.append(f"{where}: \"kind\" must be one of {', '.join(KINDS)}")
        for block, known in (("commands", COMMAND_KEYS), ("verify", VERIFY_KEYS)):
            if isinstance(c.get(block), dict) and (u := unknown_key(c[block], known)):
                out.append(f"{where}: {json.dumps(block)} has unknown key {u}")
    return out


def _config_problems(config) -> list[str]:
    """The shape errors in the keys this script reads, then key_problems; slopdr validates the rest."""
    if not isinstance(config, dict):
        return ["must be a JSON object"]
    problems = []
    comps = config.get("components", [])
    if not isinstance(comps, list):
        problems.append("'components' must be a list")
    for c in comps if isinstance(comps, list) else []:
        if not (isinstance(c, dict) and isinstance(c.get("name"), str)):
            problems.append(f"each component needs a string name: {c!r}"[:200])
            continue
        if not (isinstance(c.get("paths", []), list) and all(isinstance(g, str) for g in c.get("paths", []))):
            problems.append(f"component {c['name']!r}: 'paths' must be a list of globs")
        if not isinstance(c.get("sensitive", True), bool):
            problems.append(f"component {c['name']!r}: 'sensitive' must be true or false")
    exclude = config.get("exclude", [])
    if not (isinstance(exclude, list) and all(isinstance(g, str) for g in exclude)):
        problems.append("'exclude' must be a list of globs")
    enforce = config.get("enforce_patterns", [])
    if not (isinstance(enforce, list) and all(isinstance(n, str) for n in enforce)):
        problems.append("'enforce_patterns' must be a list of suppression pattern names")
    return problems + key_problems(config)


def _load_checks(repo: Path) -> list[dict]:
    config = _read_config(repo)
    problems = _config_problems(config)
    if problems:
        # A config slopdr would reject must not pass here, with its components silently treated as none.
        raise ValueError(f"config.json: {problems[0]}")
    checks = config.get("checks", [])
    if not isinstance(checks, list):
        raise ValueError("config.json: 'checks' must be a list")
    for entry in checks:
        if not (isinstance(entry, dict)
                and all(isinstance(entry.get(k), str) for k in ("tool", "format", "command", "cwd"))):
            raise ValueError(f"config.json: check entry needs string tool, format, command, cwd: {entry!r}")
    return checks


def _load_components(repo: Path) -> list[dict]:
    """Components with string globs and a boolean `sensitive`; anything unclear counts as sensitive."""
    try:
        comps = _read_config(repo).get("components", [])
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for c in comps if isinstance(comps, list) else []:
        if not isinstance(c, dict):
            continue
        globs = [g for g in c.get("paths", []) if isinstance(g, str)] if isinstance(c.get("paths"), list) else []
        out.append({"paths": globs, "sensitive": c.get("sensitive", True) is not False})
    return out


def _glob_matches(path: str, glob: str) -> bool:
    # Same three forms as slopdr/config.py, repeated because this script stands alone.
    if glob == "**":
        return True
    if glob.endswith("/**"):
        prefix = glob[:-3]
        # a literal folder first (`routes/[[version]]/**` names a real folder), then `pkg/template-*/**`, whose
        # wildcards match whole path segments
        if path.startswith(prefix + "/") or not re.search(r"[*?\[]", prefix):
            return path.startswith(prefix + "/")
        if "**" not in prefix:
            n = prefix.count("/") + 1
            return path.count("/") >= n and fnmatch.fnmatch("/".join(path.split("/")[:n]), prefix)
    return fnmatch.fnmatch(path, glob)


def _shows_message(path: str, components: list[dict]) -> bool:
    """True only when the longest matching glob belongs to a component marked not sensitive."""
    best, best_len = None, -1
    for c in components:
        for g in c["paths"]:
            if _glob_matches(path, g) and len(g) > best_len:
                best, best_len = c, len(g)
    return best is not None and not best["sensitive"]


def _ledger_corrections(repo: Path) -> dict[tuple[str, str], list[str]]:
    """Each (tool, rule)'s authored correction texts from the ledger; unreadable entries are skipped."""
    out: dict[tuple[str, str], list[str]] = {}
    for file in sorted((Path(repo) / ".slop-dr" / "ledger").glob("*.json")):
        try:
            data = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        if not (isinstance(data, dict) and isinstance(data.get("tool"), str) and isinstance(data.get("rule"), str)
                and isinstance(data.get("correction"), str)):
            continue
        text = " ".join(data["correction"].split())
        text = text if len(text) <= 300 else text[:297] + "..."
        texts = out.setdefault((data["tool"], data["rule"]), [])
        if text and text not in texts:
            texts.append(text)
    return out


def _load_patterns(file: Path) -> list[dict] | None:
    if not file.is_file():
        return None
    patterns = json.loads(file.read_text())
    if not (isinstance(patterns, list) and all(
            isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("regex"), str)
            and isinstance(p.get("globs"), list) for p in patterns)):
        raise ValueError(f"{file}: expected a list of {{name, regex, globs}}")
    for p in patterns:
        try:
            re.compile(p["regex"])
        except re.error as e:
            raise ValueError(f"{file}: bad regex for {p['name']!r}: {e}") from e
    return patterns


def _enforced_patterns(config) -> list[str]:
    """The observed suppression patterns the config makes fail the check (`enforce_patterns`); only strings count."""
    names = config.get("enforce_patterns") if isinstance(config, dict) else None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def _exclude(config) -> list[str]:
    """The config's `exclude` globs (slopdr/config.py validates them; here only strings count)."""
    globs = config.get("exclude") if isinstance(config, dict) else None
    return sorted({g for g in globs if isinstance(g, str) and g}) if isinstance(globs, list) else []


def _excluded(path: str, globs: list[str]) -> bool:
    return any(_glob_matches(path, g) for g in globs)


def _suppressions(repo: Path, patterns: list[dict], exclude: list[str]) -> list[dict]:
    # Slop Doctor's own files (baselines, the pattern list) name the suppressions they count.
    files = [f for f in list_files(repo) if not _ours(f) and not _excluded(f, exclude)]
    return scan_suppressions(repo, patterns, files)


def _collect(args, tools: set[str] | None = None) -> tuple[list[dict], set[str]]:
    """Run the checks (all, or only those whose tool is in `tools`); return violations and tools run."""
    violations, ran = [], set()
    comps = _load_components(args.repo)
    exclude = _exclude(_read_config(args.repo))
    reveal = bool(comps) and not any(c["sensitive"] for c in comps)
    for entry in _load_checks(args.repo):
        if tools is None or entry["tool"] in tools:
            violations += [v for v in run_check(entry, args.repo, args.normalizers_dir, reveal)
                           if not _excluded(v["path"], exclude)]
            ran.add(entry["tool"])
    if tools is None or SUPPRESSIONS_TOOL in tools:
        patterns = _load_patterns(args.suppressions_file)
        if patterns is not None:
            violations += _suppressions(args.repo, patterns, exclude)
            ran.add(SUPPRESSIONS_TOOL)
    return violations, ran


def _quieter(repo: Path, base_ref: str, violations: list[dict], baselines: dict, ran: set[str]) -> list[str]:
    """Rules that now find fewer violations than their baseline in files unchanged since base_ref: the sign of a
    rule a config change switched off, which leaves its baseline counting nothing."""
    counts, out = _counts(violations), []
    for (tool, rule), base in sorted(baselines.items()):
        now = counts.get((tool, rule), {})
        dropped = sorted(p for p, n in base["paths"].items() if now.get(p, 0) < n)
        if tool in ran and dropped and sum(now.values()) < base["total"] and _git(repo, "diff", "--quiet", base_ref, "--", *dropped).returncode == 0:
            out.append(f"{tool} {rule} finds {sum(now.values())} where its baseline has {base['total']}, in files "
                       "this change leaves alone: a changed config may have switched the rule off")
    return out


def cmd_check(args) -> int:
    violations, ran = _collect(args)
    baselines = load_baselines(args.repo)
    regressions = compare(violations, baselines)
    growth = baseline_growth(args.repo, args.base_ref) if args.base_ref else []
    if args.base_ref and ZERO_SHA.fullmatch(args.base_ref):
        print(f"slop-dr: note: base ref {args.base_ref} is the all-zero SHA (first push); "
              "baseline growth not compared")
    guard, mode = (guardrail_changes(args.repo, args.base_ref, args.suppressions_file)
                   if args.base_ref else ([], "observe"))
    # An observed pattern's hits are listed but never fail the check, unless the config's enforce_patterns names it.
    observed = {p["name"] for p in _load_patterns(args.suppressions_file) or [] if p.get("observed") is True} - set(
        _enforced_patterns(_read_config(args.repo)))

    def is_observed(r: dict) -> bool:
        return r["tool"] == SUPPRESSIONS_TOOL and r["rule"] in observed
    failing = [r for r in regressions if not is_observed(r)]
    comps = _load_components(args.repo)
    corrections = _ledger_corrections(args.repo) if failing else {}
    for r in sorted(regressions, key=is_observed):  # stable: NEW VIOLATIONS first, each group sorted
        label = "OBSERVED" if is_observed(r) else "NEW VIOLATIONS"
        print(f"{label} {r['tool']} {r['rule']}: {r['current_total']} now, baseline {r['baseline_total']}")
        for p in r["paths"]:
            found = p["violations"]
            lines = ", ".join(str(v["line"]) for v in found[:10]) + (", ..." if len(found) > 10 else "")
            # Line numbers are not content; the tool's message is shown only for a non-sensitive owner.
            text = f": {found[0]['message']}" if not is_observed(r) and _shows_message(p["path"], comps) else ""
            print(f"  {p['path']}: {p['current']} (baseline {p['baseline']}), lines {lines}{text}")
        if is_observed(r):
            continue
        # The ledger's correction is authored and committed, so it is shown whatever `sensitive` says.
        texts = corrections.get((r["tool"], r["rule"]), [])
        for text in texts[:5]:
            print(f"  rule: {text}")
        if len(texts) > 5:
            print(f"  rule: and {len(texts) - 5} more in .slop-dr/ledger/")
    for message in growth:
        print(f"BASELINE GREW {message}")
    for line in guard:
        print(f"GUARDRAIL CHANGED {line}")
    if guard:
        for line in _quieter(args.repo, args.base_ref, violations, baselines, ran):
            print(f"slop-dr: note: {line}")
    if guard and mode == "observe":
        print('slop-dr: note: guardrail changes are observed, not enforced '
              '(set "guardrail_changes": "enforce" to fail on them)')
    elif guard:
        print('slop-dr: failing: the base\'s config enforces guardrail changes ("guardrail_changes": "enforce"). '
              'If the change is intended, a person reviews the lines above and merges it over this check. '
              'Switching "guardrail_changes" to "observe" is itself reported here, so it needs the same review')
    if failing or growth or (guard and mode == "enforce"):
        return 1
    print(f"slop-dr: no new violations ({len(violations)} known)")
    return 0


def cmd_baseline(args) -> int:
    violations, ran = _collect(args, {args.tool})
    if args.tool not in ran:
        where = args.suppressions_file if args.tool == SUPPRESSIONS_TOOL else ".slop-dr/config.json"
        raise ValueError(f"no check for tool {args.tool!r} ({where})")
    counts = {rule: paths for (tool, rule), paths in _counts(violations).items()}
    if args.rule is not None:
        rules = {args.rule}
    else:
        rules = set(counts) | {rule for tool, rule in load_baselines(args.repo) if tool == args.tool}
    if not any(rule in counts or baseline_path(args.repo, args.tool, rule).exists() for rule in rules):
        print("no violations; no baseline written")
    for rule in sorted(rules):
        path = baseline_path(args.repo, args.tool, rule)
        if rule in counts:
            write_baseline(args.repo, args.tool, rule, counts[rule])
            print(f"wrote {path.relative_to(args.repo).as_posix()}")
        elif path.exists():
            path.unlink()
            print(f"removed {path.relative_to(args.repo).as_posix()} (no violations)")
    return 0


def cmd_tighten(args) -> int:
    violations, ran = _collect(args)
    counts = _counts(violations)
    lowered = 0
    for (tool, rule), base in sorted(load_baselines(args.repo).items()):
        if tool not in ran:
            continue  # not measured this run; leave it alone
        paths = counts.get((tool, rule), {})
        total = sum(paths.values())
        if total >= base["total"]:
            continue
        path = baseline_path(args.repo, tool, rule)
        if total == 0:
            path.unlink()
            print(f"removed {path.relative_to(args.repo).as_posix()} ({base['total']} -> 0)")
        else:
            write_baseline(args.repo, tool, rule, paths)
            print(f"tightened {path.relative_to(args.repo).as_posix()} ({base['total']} -> {total})")
        lowered += 1
    print(f"slop-dr: {lowered} baseline{'s' * (lowered != 1)} lowered" if lowered
          else "slop-dr: nothing to tighten (no baseline is above its current count)")
    return 0


def main(argv: list[str]) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", type=Path, default=HERE.parent.parent,
                        help="repository root (default: two levels above this script)")
    common.add_argument("--normalizers-dir", type=Path, default=HERE / "normalizers",
                        help="directory of <format>.py normalizers (default: normalizers beside this script)")
    common.add_argument("--suppressions-file", type=Path, default=HERE / "suppressions.json",
                        help="suppression patterns (default: suppressions.json beside this script)")
    parser = argparse.ArgumentParser(prog="check.py", description="Slop Doctor ratchet.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check", parents=[common], help="fail on violations beyond the baseline")
    p.add_argument("--base-ref", help="also fail when a baseline grew since this git ref")
    p = sub.add_parser("baseline", parents=[common], help="record current violations as the baseline")
    p.add_argument("--tool", required=True, help=f"a check's tool, or {SUPPRESSIONS_TOOL!r}")
    p.add_argument("--rule", help="only this rule")
    sub.add_parser("tighten", parents=[common], help="lower baselines to current counts")
    args = parser.parse_args(argv)
    handler = {"check": cmd_check, "baseline": cmd_baseline, "tighten": cmd_tighten}[args.command]
    try:
        return handler(args)
    except ToolFailure as e:
        print(f"slop-dr: tool failure: {e}", file=sys.stderr)
    except (OSError, ValueError) as e:  # unreadable config, baseline, or pattern file
        print(f"slop-dr: error: {e}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
