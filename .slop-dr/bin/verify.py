#!/usr/bin/env python3
# Copied in by Slop Doctor (slopdr vendor): its linters and formatters skip this file.
# ruff: noqa
# flake8: noqa
# pylint: skip-file
# fmt: off
"""Slop Doctor verification: run each component's own verification commands and report.

Standard library only, imports nothing from the slopdr package: it is copied into a repository as
.slop-dr/bin/verify.py, beside check.py, whose config rules and messages it shares.

A component is sensitive by default: its data may be confidential records, so the output
of its commands is never printed or written anywhere by this script.
"""
import argparse
import copy
import difflib
import functools
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

# Before any definition: their annotations need a newer Python. Keep this file parseable by 3.8.
if sys.hexversion < 0x030B0000:  # 3.11.0
    sys.stderr.write(f"Slop Doctor needs Python 3.11 or newer (found {sys.version_info[0]}.{sys.version_info[1]})\n")
    sys.exit(2)

HERE = Path(__file__).resolve().parent
OUTPUT_TAIL = 2000

VERIFY_DEFAULTS = {
    "threshold": 1.0, "live_threshold": 0.9, "live_runs": 3, "local_cases_dir": None,
    "invariants": ["criteria_addressed", "evidence_cited", "evidence_exists"],
    "required_tags": ["missing_fields", "degraded_input", "contradictory"],
    "not_met_outcomes": ["not_met"], "coverage_exclude": [], "e2e": False, "snapshots": [],
}
SNAPSHOT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class ToolFailure(Exception):
    """A verification tool could not be run or its output could not be read."""


@dataclass
class StepResult:
    component: str
    step: str
    status: str  # pass, fail, error, skipped
    detail: str
    cases: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------- config

@functools.cache
def check_script():
    """check.py beside this script: the config's key rules, so CI refuses what slopdr refuses."""
    sys.dont_write_bytecode = True  # loading it must not leave a __pycache__/ in the repository
    spec = importlib.util.spec_from_file_location("slopdr_check_script", HERE / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_components(repo: Path) -> list[dict]:
    path = Path(repo) / ".slop-dr" / "config.json"
    file = ".slop-dr/config.json"  # the name in messages: CI logs need no absolute path
    try:
        config = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"{file}: {e}") from e
    for problem in check_script().key_problems(config)[:1]:
        raise ValueError(f"{file}: {problem}")
    components = config.get("components", []) if isinstance(config, dict) else None
    if not isinstance(components, list):
        raise ValueError(f"{file}: 'components' must be a list")
    out = []
    for c in components:
        if not (isinstance(c, dict) and isinstance(c.get("name"), str)):
            raise ValueError(f"{file}: component needs a string name: {c!r}")
        commands = c.get("commands", {})
        if not (isinstance(commands, dict) and all(isinstance(v, str) for v in commands.values())):
            raise ValueError(f"{file}: component {c['name']!r}: 'commands' must map names to strings")
        verify = c.get("verify", {})
        if not isinstance(verify, dict):
            raise ValueError(f"{file}: component {c['name']!r}: 'verify' must be an object")
        for problem in _snapshot_problems(verify.get("snapshots", [])):
            raise ValueError(f"{file}: component {c['name']!r}: verify.snapshots: {problem}")
        out.append({**c, "sensitive": c.get("sensitive", True), "kind": c.get("kind", "unclassified"),
                    "commands": commands, "verify": {**copy.deepcopy(VERIFY_DEFAULTS), **verify}})
    return out


def _snapshot_problems(entries) -> list[str]:
    if not isinstance(entries, list):
        return ["must be a list"]
    problems, seen = [], set()
    for i, e in enumerate(entries):
        if not (isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("name", "command", "file"))):
            problems.append(f"entry {i} needs string name, command and file")
            continue
        if not SNAPSHOT_NAME.fullmatch(e["name"]) or e["name"] in seen:
            problems.append(f"entry {i}: name must be unique letters, digits, '.', '_' or '-'")
        seen.add(e["name"])
        path = Path(e["file"])
        if path.is_absolute() or ".." in path.parts:
            problems.append(f"entry {i}: file must be a path inside the repository")
    return problems


# ---------------------------------------------------------------- running commands

def run_command(command: str, repo: Path, env: dict | None = None) -> tuple[int, str, str]:
    proc = subprocess.run(
        command, shell=True, cwd=repo, capture_output=True, stdin=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _withheld(command: str) -> str:
    return f"output withheld (sensitive component); re-run locally: {command}"


def _failed(code: int, stdout: str, stderr: str, command: str, sensitive: bool) -> str:
    """The detail of a failed command: a program missing from PATH is named, as check.py names it, whatever
    `sensitive` says (only a word that looks like a program name is taken from the shell's message)."""
    missing = check_script()._not_found(stderr) if code == 127 else None
    head = (f"{missing!r} was not found on PATH (command exited 127); install it where verify.py runs "
            "(in CI: the workflow's install steps)\n") if missing else ""
    return head + (_withheld(command) if sensitive else (stdout + stderr)[-OUTPUT_TAIL:])


def step_command(component: dict, step: str, repo: Path) -> StepResult:
    name = component["name"]
    command = component["commands"].get(step)
    if command is None:
        return StepResult(name, step, "skipped", "")
    try:
        code, stdout, stderr = run_command(command, repo)
    except OSError as e:
        # Could not start the shell at all: an error, never a pass.
        detail = _withheld(command) if component["sensitive"] else f"could not run {command!r}: {e}"
        return StepResult(name, step, "error", detail)
    if code == 0:
        return StepResult(name, step, "pass", "")
    # 126/127: not executable / not found. Negative or >128: killed by a signal.
    status = "error" if code in (126, 127) or code < 0 or code > 128 else "fail"
    return StepResult(name, step, status, _failed(code, stdout, stderr, command, component["sensitive"]))


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def step_snapshot(component: dict, entry: dict, repo: Path, evidence: Path | None) -> StepResult:
    """The entry's command must print exactly its committed file. The file is never written here."""
    name, step, command, rel = component["name"], f"snapshot:{entry['name']}", entry["command"], entry["file"]
    sensitive = component["sensitive"]
    try:
        want = _lf((Path(repo) / rel).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return StepResult(name, step, "error", f"committed file {rel} is missing or unreadable")
    try:
        code, stdout, stderr = run_command(command, repo)
    except OSError as e:
        return StepResult(name, step, "error", _withheld(command) if sensitive else f"could not run {command!r}: {e}")
    if code != 0:
        return StepResult(name, step, "error", f"command exited {code}\n{_failed(code, stdout, stderr, command, sensitive)}")
    got = _lf(stdout)
    if got == want:
        return StepResult(name, step, "pass", "")
    diff = list(difflib.unified_diff(want.splitlines(), got.splitlines(), f"{rel} (committed)",
                                     f"{command} (current)", lineterm=""))
    body = diff[2:]
    added = sum(line.startswith("+") for line in body)
    removed = sum(line.startswith("-") for line in body)
    lines = [f"output differs from {rel}: {added} added, {removed} removed"
             + ("" if body else " (only the final newline differs)")]
    if sensitive:
        # Only counts: the diff would carry the output and the committed file, both possibly confidential.
        lines.append(_withheld(command))
    else:
        text = "\n".join(diff) + "\n"
        if evidence is not None:
            out = Path(evidence) / "snapshots" / f"{entry['name']}.diff"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text)
            lines.append(f"diff written to {out}")
        lines.append(text[-OUTPUT_TAIL:])
    return StepResult(name, step, "fail", "\n".join(lines))


# ---------------------------------------------------------------- CLI scripted cases
#
# One JSON file per case in verify.cases_dir, run against commands.cli ("{repo}" becomes the repository path)
# in a fresh temporary directory. Messages for a sensitive component carry only case ids and part names.

CASE_KEYS = {"args", "stdin", "env", "files", "exit", "stdout", "stderr", "stdout_text", "stderr_text",
             "stdout_contains", "stderr_contains", "creates", "normalize", "timeout"}
CASE_TIMEOUT = 60
# The only variables a case inherits from the caller (those that exist); credentials and config overrides stay out.
CASE_ENV_ALLOWLIST = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR")
CASE_LOCALE = {"TZ": "UTC", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
CASE_XDG = (("XDG_CONFIG_HOME", ".config"), ("XDG_CACHE_HOME", ".cache"), ("XDG_DATA_HOME", ".local/share"),
            ("XDG_STATE_HOME", ".local/state"))


def _inside(rel) -> bool:
    return isinstance(rel, str) and rel != "" and not Path(rel).is_absolute() and ".." not in Path(rel).parts


def _number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _case_problems(case, folder: Path) -> list[str]:
    """Key names only, never values: these messages are printed for sensitive components too."""
    if not isinstance(case, dict):
        return ["must be a JSON object"]
    problems = [f"unknown key {k!r}" for k in sorted(set(case) - CASE_KEYS)]
    if not (isinstance(case.get("args"), list) and _strs(case["args"])):
        problems.append("args must be a list of strings")
    if not isinstance(case.get("stdin", ""), str):
        problems.append("stdin must be a string")
    for key in ("env", "files"):
        value = case.get(key, {})
        if not (isinstance(value, dict) and _strs(list(value.values()))):
            problems.append(f"{key} must map names to strings")
        elif key == "files" and not all(_inside(p) for p in value):
            problems.append("files must be paths inside the case directory")
    creates = case.get("creates", [])
    if not (isinstance(creates, list) and all(_inside(p) for p in creates)):
        problems.append("creates must be a list of paths inside the case directory")
    if not (_number(case.get("exit", 0)) and isinstance(case.get("exit", 0), int)):
        problems.append("exit must be an integer")
    if not (_number(case.get("timeout", CASE_TIMEOUT)) and case.get("timeout", CASE_TIMEOUT) > 0):
        problems.append("timeout must be a positive number of seconds")
    for stream in ("stdout", "stderr"):
        if stream in case and f"{stream}_text" in case:
            problems.append(f"give {stream} or {stream}_text, not both")
        if not isinstance(case.get(f"{stream}_text", ""), str):
            problems.append(f"{stream}_text must be a string")
        if stream in case and not (_inside(case[stream]) and (folder / case[stream]).is_file()):
            problems.append(f"{stream} must name a file in the cases directory")
        contains = case.get(f"{stream}_contains", [])
        if not (isinstance(contains, list) and _strs(contains)):
            problems.append(f"{stream}_contains must be a list of strings")
    rules = case.get("normalize", [])
    if not (isinstance(rules, list) and all(isinstance(r, list) and len(r) == 2 and _strs(r) for r in rules)):
        problems.append("normalize must be a list of [pattern, replacement] pairs")
    else:
        for pattern, _ in rules:
            try:
                re.compile(pattern)
            except re.error:
                problems.append("normalize has a pattern that does not compile")
    return problems


def _run_argv(argv: list[str], cwd: Path, env: dict, stdin: str, timeout: float) -> tuple[int | None, str, str]:
    """Run without a shell. On timeout the whole process group is killed and the code is None."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = proc.communicate(stdin.encode(), timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, 9)  # children (uv run, npx) would otherwise hold the pipes open
        except (AttributeError, OSError):  # no process groups (Windows), or already gone
            proc.kill()
        out, err = proc.communicate()
        code = None
    return code, _lf(out.decode("utf-8", "replace")), _lf(err.decode("utf-8", "replace"))


def _normalised(text: str, rules: list) -> str:
    for pattern, replacement in rules:
        text = re.sub(pattern, replacement, text, flags=re.MULTILINE)
    return text


def _one_cli_case(case: dict, folder: Path, cli: list[str]) -> tuple[list[str], list[str]]:
    """(parts that differ, diff lines). Raises OSError when the program cannot be started."""
    rules = case.get("normalize", [])
    with tempfile.TemporaryDirectory(prefix="slopdr-case-") as tmp:
        work, home, tmpdir = Path(tmp) / "work", Path(tmp) / "home", Path(tmp) / "tmp"
        for d in (work, home, tmpdir):
            d.mkdir()
        for rel, text in case.get("files", {}).items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text, encoding="utf-8")
        env = {**{k: os.environ[k] for k in CASE_ENV_ALLOWLIST if k in os.environ}, "HOME": str(home), "USERPROFILE": str(home), "TMPDIR": str(tmpdir),
               "TEMP": str(tmpdir), "TMP": str(tmpdir), **CASE_LOCALE,
               **{k: str(home / d) for k, d in CASE_XDG}, **case.get("env", {})}
        timeout = case.get("timeout", CASE_TIMEOUT)
        code, stdout, stderr = _run_argv(cli + case["args"], work, env, case.get("stdin", ""), timeout)
        if code is None:
            return ["timeout"], [f"timed out after {timeout}s"]
        parts, lines = [], []
        if code != case.get("exit", 0):
            parts.append("exit")
            lines.append(f"expected exit {case.get('exit', 0)}, got {code}")
        for stream, got in (("stdout", stdout), ("stderr", stderr)):
            got, want, label = _normalised(got, rules), None, f"{stream}_text"
            if stream in case:
                want, label = _lf((folder / case[stream]).read_text(encoding="utf-8", errors="replace")), case[stream]
            elif label in case:
                want = case[label]
            want = None if want is None else _normalised(want, rules)
            missing = [s for s in case.get(f"{stream}_contains", []) if s not in got]
            if want not in (None, got) or missing:
                parts.append(stream)
            if want not in (None, got):
                lines += difflib.unified_diff(want.splitlines(), got.splitlines(), f"{label} (expected)",
                                              f"{stream} (actual)", lineterm="")
            lines += [f"{stream} lacks {s!r}" for s in missing]
        absent = [p for p in case.get("creates", []) if not (work / p).exists()]
        if absent:
            parts.append("creates")
            lines += [f"not created: {p}" for p in absent]
        return parts, lines


def _load_cli_cases(folder: Path) -> tuple[dict, list[str]]:
    cases, invalid = {}, []
    for f in sorted(folder.glob("*.json")):
        try:
            case = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            invalid.append(f"{f.stem}: not readable JSON")
            continue
        problems = _case_problems(case, folder)
        if problems:
            invalid.append(f"{f.stem}: {'; '.join(problems)}")
        else:
            cases[f.stem] = case
    return cases, invalid


def _case_record(case_id: str, status: str, failures: list[str]) -> dict:
    """One scripted case, in the shape every kind's case records share (the agent pipeline's: one structural run),
    so `slopdr prove summary` reads them alike; `status` is kept for measure."""
    return {"id": case_id, "status": status, "judge": "structural", "runs": 1, "passed": int(status == "pass"),
            "failures": failures}


def step_cli_cases(component: dict, repo: Path, evidence: Path | None) -> StepResult:
    """Each case's exit code, output and created files must match. Nothing in the repository is written."""
    name, rel, sensitive = component["name"], component["verify"]["cases_dir"], component["sensitive"]
    root = Path(repo).resolve()
    cli = shlex.split(component["commands"].get("cli", "").replace("{repo}", str(root)))
    if not cli:
        return StepResult(name, "cases", "error", "verify.cases_dir is set but commands.cli is not")
    if "/" in cli[0] and not Path(cli[0]).is_absolute():
        cli[0] = str(root / cli[0])  # a repo-relative program still runs from the temporary directory
    if not (_inside(rel) and (root / rel).is_dir()):
        return StepResult(name, "cases", "error", f"verify.cases_dir {rel!r} is not a directory in the repository")
    cases, invalid = _load_cli_cases(root / rel)
    if invalid:
        return StepResult(name, "cases", "error", "\n".join([f"{len(invalid)} invalid case files"] + invalid[:10]))
    if not cases:
        return StepResult(name, "cases", "fail", f"no case files (*.json) in {rel}")
    results, lines, errors = [], [], []
    for case_id, case in cases.items():
        try:
            parts, diff = _one_cli_case(case, root / rel, cli)
        except OSError as e:
            missing = ": not found on PATH" if isinstance(e, FileNotFoundError) and "/" not in cli[0] else ""
            errors.append(f"{case_id}: could not start {cli[0]!r}" + (missing if sensitive or missing else f": {e}"))
            results.append(_case_record(case_id, "error", ["could_not_start"]))
            continue
        results.append(_case_record(case_id, "fail" if parts else "pass", parts))
        if not parts:
            continue
        lines.append(f"{case_id}: {', '.join(parts)}")
        if sensitive:
            continue  # ids and part names only: the diff carries the program's output and the expected text
        text = "\n".join(diff) + "\n"
        if evidence is not None:
            out = Path(evidence) / "cases" / f"{case_id}.diff"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text)
            lines.append(f"    diff written to {out}")
        lines += ["    " + line for line in text[-OUTPUT_TAIL:].splitlines()]
    passed = sum(r["status"] == "pass" for r in results)
    status = "error" if errors else "fail" if passed < len(results) else "pass"
    return StepResult(name, "cases", status, "\n".join([f"{passed}/{len(results)} cases passed"] + errors + lines),
                      results)


# ---------------------------------------------------------------- agent pipelines
#
# Nothing in this section may put case content or command output into a message: messages
# carry only counts, case ids, criterion ids, key names, and exit codes.

LEVELS = ("pipeline", "agent")
JUDGES = ("structural", "model")
ORIGINS = ("synthetic", "redacted", "real")


def _strs(x) -> bool:
    return isinstance(x, list) and all(isinstance(v, str) for v in x)


def index_path(repo: Path, component: dict) -> Path:
    return Path(repo) / ".slop-dr" / "verify" / component["name"] / "cases.json"


def _regenerate_hint(component: dict) -> str:
    command = component["commands"].get("index", "<index command>")
    return f"SLOP_DR_SET=committed {command} > .slop-dr/verify/{component['name']}/cases.json"


def validate_index(data) -> list[str]:
    if not isinstance(data, dict):
        return ["index must be a JSON object"]
    problems = []
    if data.get("version") != 1:
        problems.append("index version must be 1")
    pack = data.get("pack")
    if isinstance(pack, dict) and isinstance(pack.get("version"), str) and _strs(pack.get("criteria")):
        pack_criteria = pack["criteria"]
    else:
        problems.append("pack must have a string version and a list of string criteria")
        pack_criteria = []
    if not isinstance(data.get("settings"), dict):
        problems.append("settings must be an object")
    cases = data.get("cases")
    if not isinstance(cases, list):
        return problems + ["cases must be a list"]
    seen = set()
    for i, case in enumerate(cases):
        if not (isinstance(case, dict) and isinstance(case.get("id"), str)):
            problems.append(f"case at position {i} needs a string id")
            continue
        where = f"case {case['id']}"
        if case["id"] in seen:
            problems.append(f"{where}: duplicate id")
        seen.add(case["id"])
        for key, allowed in (("level", LEVELS), ("judge", JUDGES), ("origin", ORIGINS)):
            if case.get(key) not in allowed:
                problems.append(f"{where}: {key} must be one of {', '.join(allowed)}")
        if "agent" not in case or not (case["agent"] is None or isinstance(case["agent"], str)):
            problems.append(f"{where}: agent must be a string or null")
        if not isinstance(case.get("pack_version"), str):
            problems.append(f"{where}: pack_version must be a string")
        for key in ("tags", "fields"):
            if not _strs(case.get(key)):
                problems.append(f"{where}: {key} must be a list of strings")
        criteria = case.get("criteria", pack_criteria)
        if not _strs(criteria):
            problems.append(f"{where}: criteria must be a list of strings")
            criteria = []
        expected = case.get("expected")
        if not (isinstance(expected, dict) and all(isinstance(v, str) for v in expected.values())):
            problems.append(f"{where}: expected must map criteria to outcome strings")
        else:
            for c in sorted(set(expected) - set(criteria)):
                problems.append(f"{where}: expected criterion {c} is not in its criteria")
        evidence = case.get("expected_evidence", {})
        if not (isinstance(evidence, dict) and all(_strs(v) for v in evidence.values())):
            problems.append(f"{where}: expected_evidence must map criteria to lists of field names")
    return problems


def load_committed_index(component: dict, repo: Path) -> dict:
    path = index_path(repo, component)
    rel = path.relative_to(repo)
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise ToolFailure(f"committed index {rel} is missing; generate it with: "
                          f"{_regenerate_hint(component)}") from None
    except (OSError, ValueError):
        raise ToolFailure(f"committed index {rel} is unreadable or not JSON") from None
    problems = validate_index(data)
    if problems:
        raise ToolFailure(f"committed index {rel} is invalid: {'; '.join(problems)}")
    return data


def fetch_index(component: dict, repo: Path, case_set: str) -> dict:
    command = component["commands"].get("index")
    if command is None:
        raise ToolFailure("no index command configured")
    try:
        code, stdout, _ = run_command(command, repo, {**os.environ, "SLOP_DR_SET": case_set})
    except OSError:
        raise ToolFailure("index command could not be started") from None
    if code != 0:
        raise ToolFailure(f"index command exited {code}")
    try:
        data = json.loads(stdout)
    except ValueError:
        raise ToolFailure("index command printed something other than JSON") from None
    problems = validate_index(data)
    if problems:
        raise ToolFailure(f"index command printed an invalid index: {'; '.join(problems)}")
    return data


def _is_result(r) -> bool:
    return (isinstance(r, dict) and isinstance(r.get("case_id"), str)
            and isinstance(r.get("contract_errors"), list) and isinstance(r.get("outcomes"), dict)
            and all(isinstance(o, dict) and isinstance(o.get("outcome"), str) and _strs(o.get("evidence"))
                    for o in r["outcomes"].values()))


def check_case(case: dict, result: dict, pack: dict, settings: dict) -> list[str]:
    invariants = settings.get("invariants", [])
    outcomes = result["outcomes"]
    known = set(pack["criteria"])
    failures = []
    if result["case_id"] != case["id"]:
        failures.append("wrong_case_id")
    if result["contract_errors"]:
        failures.append("contract_errors")
    for c, want in sorted(case["expected"].items()):
        if outcomes.get(c, {}).get("outcome") != want:
            failures.append(f"mismatch:{c}")
    for c, fields in sorted(case.get("expected_evidence", {}).items()):
        if not set(fields) <= set(outcomes.get(c, {}).get("evidence", [])):
            failures.append(f"missing_evidence:{c}")
    if "criteria_addressed" in invariants:
        failures += [f"criteria_addressed:{c}" for c in case.get("criteria", pack["criteria"]) if c not in outcomes]
    # Outcome keys are chosen by the tool: only a pack criterion may appear in a code.
    if set(outcomes) - known:
        failures.append("unknown_criterion")
    for c, o in sorted(outcomes.items()):
        if c not in known:
            continue
        if "evidence_cited" in invariants and not o["evidence"]:
            failures.append(f"evidence_cited:{c}")
        if "evidence_exists" in invariants and not set(o["evidence"]) <= set(case["fields"]):
            failures.append(f"evidence_exists:{c}")
    return failures


def _run_case(command: str, repo: Path, case_id: str) -> dict:
    try:
        code, stdout, _ = run_command(command, repo)
    except OSError:
        raise ToolFailure(f"{case_id}: command could not be started") from None
    if code != 0:
        raise ToolFailure(f"{case_id}: command exited {code}")
    try:
        result = json.loads(stdout)
    except ValueError:
        result = None
    if not _is_result(result):
        raise ToolFailure(f"{case_id}: command printed something other than a result object")
    return result


def run_cases(component: dict, repo: Path, index: dict, mode: str, runs: int) -> list[dict]:
    template = component["commands"][mode]
    out = []
    for case in index["cases"]:
        command = template.replace("{case}", shlex.quote(case["id"]))
        passed, failures = 0, set()
        for _ in range(runs):
            codes = check_case(case, _run_case(command, repo, case["id"]), index["pack"], component["verify"])
            passed += not codes
            failures.update(codes)
        out.append({"id": case["id"], "judge": case["judge"], "runs": runs, "passed": passed,
                    "failures": sorted(failures)})
    return out


def _cases_result(name: str, step: str, cases: list[dict], threshold: float) -> StepResult:
    # Pass rate is over runs of structural cases; model-judged cases are reported, never counted.
    structural = [c for c in cases if c["judge"] == "structural"]
    total = sum(c["runs"] for c in structural)
    passed = sum(c["passed"] for c in structural)
    ok = total > 0 and passed / total >= threshold
    lines = [f"{sum(c['passed'] == c['runs'] for c in structural)}/{len(structural)} structural cases passed"]
    lines += [f"{c['id']}: {', '.join(c['failures'])}" for c in cases if c["failures"]]
    return StepResult(name, step, "pass" if ok else "fail", "\n".join(lines), cases)


def _index_step(component: dict, repo: Path) -> tuple[StepResult, dict | None]:
    name = component["name"]
    if "index" not in component["commands"]:
        return StepResult(name, "index", "skipped", ""), None
    try:
        committed = load_committed_index(component, repo)
        real = sorted(c["id"] for c in committed["cases"] if c["origin"] == "real")
        if component["sensitive"] and real:
            return StepResult(name, "index", "error",
                              "sensitive component has committed cases of origin real: "
                              f"{', '.join(real)}; move them to the local set"), None
        fresh = fetch_index(component, repo, "committed")
    except ToolFailure as e:
        return StepResult(name, "index", "error", str(e)), None
    if fresh != committed:
        return StepResult(name, "index", "fail",
                          f"committed index {index_path(repo, component).relative_to(repo)} is stale; "
                          f"regenerate it with: {_regenerate_hint(component)}"), None
    return StepResult(name, "index", "pass", ""), committed


def _committed_index(component: dict, repo: Path) -> tuple[StepResult, dict | None]:
    """The ci index step, for runs that call live models: no index command is an error, not a skip."""
    checked, index = _index_step(component, repo)
    if checked.status == "skipped":
        checked = StepResult(checked.component, checked.step, "error", "no index command configured")
    return checked, index


def _pipeline_steps(component: dict, repo: Path) -> list[StepResult]:
    name = component["name"]
    index_result, index = _index_step(component, repo)
    if index is None or "replay" not in component["commands"]:
        return [index_result, StepResult(name, "replay", "skipped", "")]
    try:
        cases = run_cases(component, repo, index, "replay", 1)
    except ToolFailure as e:
        return [index_result, StepResult(name, "replay", "error", str(e))]
    return [index_result, _cases_result(name, "replay", cases, component["verify"]["threshold"])]


def _live_steps(component: dict, repo: Path, case_set: str, runs: int | None) -> list[StepResult]:
    if component["kind"] != "agent-pipeline":
        return []
    name = component["name"]
    if "run" not in component["commands"]:
        return [StepResult(name, "live", "skipped", "")]
    if case_set == "committed":
        checked, index = _committed_index(component, repo)
        if index is None:
            return [StepResult(name, "live", checked.status, checked.detail)]
    try:
        if case_set == "local":
            # The local set may hold real records: it is fetched fresh and never written to disk.
            index = fetch_index(component, repo, "local")
        cases = run_cases(component, repo, index, "run", runs or component["verify"]["live_runs"])
    except ToolFailure as e:
        return [StepResult(name, "live", "error", str(e))]
    return [_cases_result(name, "live", cases, component["verify"]["live_threshold"])]


# ---------------------------------------------------------------- measurements

def measured_path(repo: Path, component: dict) -> Path:
    return Path(repo) / ".slop-dr" / "verify" / component["name"] / "measured.json"


def _load_measured(repo: Path, component: dict) -> dict:
    path = measured_path(repo, component)
    if not path.exists():
        return {"version": 1, "commit": None, "stability": {"runs": 0, "unstable": []},
                "replay_agreement": {"cases": 0, "disagree": []}, "sabotage": []}
    try:
        data = json.loads(path.read_text())
    except ValueError:
        raise ValueError(f"{path.relative_to(repo)} is not JSON") from None
    if not (isinstance(data, dict) and isinstance(data.get("sabotage", []), list)):
        raise ValueError(f"{path.relative_to(repo)} must be an object with a 'sabotage' list")
    return {**data, "sabotage": data.get("sabotage", [])}


def _write_measured(repo: Path, component: dict, data: dict) -> None:
    path = measured_path(repo, component)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _head_commit(repo: Path) -> str | None:
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True)
    except OSError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _signature(component: dict, repo: Path, mode: str, case_id: str) -> str:
    """One run's outcome per criterion, as a comparable string. Evidence is left out."""
    command = component["commands"][mode].replace("{case}", shlex.quote(case_id))
    outcomes = _run_case(command, repo, case_id)["outcomes"]
    return json.dumps({c: o["outcome"] for c, o in outcomes.items()}, sort_keys=True)


def _measure_steps(component: dict, repo: Path, runs: int) -> int:
    """Any kind but agent pipelines: run ci `runs` times; a step is unstable when its status changed."""
    rounds = []
    for _ in range(runs):
        results = [r for r in _ci_steps(component, repo) if r.status != "skipped"]
        # Each CLI case is keyed too ("cases:<id>"), so a flaky case is named, not only its step.
        rounds.append({r.step: r.status for r in results}
                      | {f"cases:{c['id']}": c["status"] for r in results if r.step == "cases" for c in r.cases})
    keys = set().union(*rounds)
    if not keys:
        raise ValueError(f"component {component['name']!r} has no ci step configured to measure")
    unstable = sorted(k for k in keys if len({r.get(k) for r in rounds}) > 1)
    data = _load_measured(repo, component)
    data.update(version=1, commit=_head_commit(repo), stability={"runs": runs, "unstable": unstable})
    _write_measured(repo, component, data)
    print(f"stability: {len(unstable)} unstable of {len(keys)}" + "".join(f"\n    {k}" for k in unstable))
    return 0


def measure(component: dict, repo: Path, runs: int | None) -> int:
    if component["kind"] != "agent-pipeline":
        return _measure_steps(component, repo, runs or 3)
    runs = runs or 5
    missing = [m for m in ("run", "replay") if m not in component["commands"]]
    if missing:
        raise ValueError(f"component {component['name']!r} has no {' or '.join(missing)} command configured")
    checked, index = _committed_index(component, repo)
    if index is None:
        print(f"slop-dr: {checked.status}: {checked.detail}", file=sys.stderr)
        return 1 if checked.status == "fail" else 2
    cases = [c["id"] for c in index["cases"] if c["judge"] == "structural"]
    unstable, disagree = [], []
    for case_id in cases:
        counts = Counter(_signature(component, repo, "run", case_id) for _ in range(runs))
        replay = _signature(component, repo, "replay", case_id)
        if len(counts) > 1:
            unstable.append(case_id)
        # On a tie for most common, agreeing with any of the tied signatures counts as agreement.
        if counts.get(replay, 0) < max(counts.values()):
            disagree.append(case_id)
    data = _load_measured(repo, component)
    data.update(version=1, commit=_head_commit(repo), stability={"runs": runs, "unstable": sorted(unstable)},
                replay_agreement={"cases": len(cases), "disagree": sorted(disagree)})
    _write_measured(repo, component, data)
    print(f"stability: {len(unstable)} unstable of {len(cases)}" + "".join(f"\n    {i}" for i in sorted(unstable)))
    print(f"replay agreement: {len(disagree)} disagree of {len(cases)}"
          + "".join(f"\n    {i}" for i in sorted(disagree)))
    return 0


def record_sabotage(component: dict, repo: Path, mutation: str, caught: bool) -> dict:
    data = _load_measured(repo, component)
    entry = {"mutation": mutation, "caught": caught}
    sabotage = data["sabotage"]
    # A history in insertion order: re-recording a mutation replaces it in place.
    same = [i for i, e in enumerate(sabotage) if isinstance(e, dict) and e.get("mutation") == mutation]
    if same:
        sabotage[same[0]] = entry
    else:
        sabotage.append(entry)
    _write_measured(repo, component, data)
    print(f"sabotage: {len(sabotage)} recorded, {sum(bool(e.get('caught')) for e in sabotage)} caught")
    return data


# ---------------------------------------------------------------- evidence

def write_evidence(evidence_dir: Path, results: list[StepResult], filename: str = "verify.json") -> None:
    evidence_dir = Path(evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    ordered = sorted(results, key=lambda r: (r.component, r.step))
    data = {"version": 1, "results": [asdict(r) for r in ordered]}
    (evidence_dir / filename).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


# ---------------------------------------------------------------- subcommands

def _doctor_steps(component: dict, repo: Path) -> list[StepResult]:
    return [step_command(component, "doctor", repo)]


def _ci_steps(component: dict, repo: Path, evidence: Path | None = None) -> list[StepResult]:
    steps = [step_command(component, "verify", repo)]
    # Keyed by config, not kind: a step runs only when its key is set, and leaves no row otherwise.
    steps += [step_command(component, s, repo) for s in ("drift", "migrate") if s in component["commands"]]
    steps += [step_snapshot(component, e, repo, evidence) for e in component["verify"]["snapshots"]]
    if component["verify"].get("cases_dir") is not None:
        steps.append(step_cli_cases(component, repo, evidence))
    if component["kind"] == "agent-pipeline":
        steps += _pipeline_steps(component, repo)
    return steps


def _selected(repo: Path, names: list[str] | None) -> list[dict]:
    components = load_components(repo)
    if not names:
        return components
    known = {c["name"] for c in components}
    unknown = sorted(set(names) - known)
    if unknown:
        raise ValueError(f"no component named {', '.join(map(repr, unknown))} in .slop-dr/config.json")
    return [c for c in components if c["name"] in names]


def _report(results: list[StepResult]) -> int:
    for r in results:
        print(f"{r.status} {r.component} {r.step}")
        for line in r.detail.splitlines():
            print(f"    {line}")
    statuses = {r.status for r in results}
    if statuses <= {"skipped"}:
        print("slop-dr: nothing to verify")
        return 0
    if "error" in statuses:
        return 2
    return 1 if "fail" in statuses else 0


def _one_component(repo: Path, names: list[str] | None) -> dict:
    if not names or len(names) != 1:
        raise ValueError("name exactly one component with --component")
    return _selected(repo, names)[0]


def main(argv: list[str]) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", type=Path, default=HERE.parent.parent,
                        help="repository root (default: two levels above this script)")
    common.add_argument("--component", action="append", metavar="NAME",
                        help="only this component (repeatable; default: all)")
    evidence = argparse.ArgumentParser(add_help=False)
    evidence.add_argument("--evidence", type=Path, metavar="DIR",
                          help="write verify.json (verify-doctor.json for doctor, verify-live.json for live) "
                               "into DIR (relative to the repository root)")
    parser = argparse.ArgumentParser(prog="verify.py", description="Slop Doctor verification.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", parents=[common, evidence], help="check each component's verification prerequisites")
    sub.add_parser("ci", parents=[common, evidence], help="run each component's verification")
    live = sub.add_parser("live", parents=[common, evidence], help="run agent pipeline cases against live models")
    live.add_argument("--set", dest="case_set", choices=["committed", "local"], default="committed",
                      help="which case set to run (default: committed)")
    live.add_argument("--runs", type=int, metavar="N", help="runs per case (default: verify.live_runs)")
    meas = sub.add_parser("measure", parents=[common],
                          help="measure stability (and, for an agent pipeline, replay agreement) of one component")
    meas.add_argument("--runs", type=int, metavar="N",
                      help="runs: live runs per case for an agent pipeline (default: 5), ci runs for any other "
                           "kind (default: 3); minimum: 2")
    sab = sub.add_parser("record-sabotage", parents=[common],
                         help="record whether the suite caught a deliberate breakage")
    sab.add_argument("--mutation", required=True, metavar="TEXT", help="what was broken")
    outcome = sab.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--caught", dest="caught", action="store_true", help="the suite caught it")
    outcome.add_argument("--missed", dest="caught", action="store_false", help="the suite missed it")
    args = parser.parse_args(argv)
    if args.command == "live" and args.runs is not None and args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.command == "measure" and args.runs is not None and args.runs < 2:
        parser.error("--runs must be at least 2")
    try:
        if args.command == "measure":
            return measure(_one_component(args.repo, args.component), args.repo, args.runs)
        if args.command == "record-sabotage":
            record_sabotage(_one_component(args.repo, args.component), args.repo, args.mutation, args.caught)
            return 0
        if args.command == "live":
            def steps(component, repo):
                return _live_steps(component, repo, args.case_set, args.runs)
        else:
            steps = {"doctor": _doctor_steps, "ci": _ci_steps}[args.command]
            if args.command == "ci" and args.evidence is not None:
                def steps(component, repo):
                    return _ci_steps(component, repo, repo / args.evidence)
        results = []
        for component in _selected(args.repo, args.component):
            results += steps(component, args.repo)
        if args.evidence is not None:
            # Each subcommand has its own file, so a doctor or live run never overwrites the ci results.
            write_evidence(args.repo / args.evidence, results,
                           {"doctor": "verify-doctor.json", "live": "verify-live.json"}.get(args.command, "verify.json"))
        return _report(results)
    except ToolFailure as e:
        print(f"slop-dr: tool failure: {e}", file=sys.stderr)
    except (OSError, ValueError) as e:  # unreadable config, unknown component, unwritable output
        print(f"slop-dr: error: {e}", file=sys.stderr)
    return 2

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
