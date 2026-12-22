"""Rule 6 (CLAUDE.md): no ignore entries in the ruff, mypy or pytest configuration.

Prints a JSON list of {rule, path, line, message} for the slop-dr ratchet. Standard library only.
Messages name the key, never the value.
"""

import configparser
import json
import os
import tomllib

RULE = "no-config-ignores"
FIX = "fix the underlying issue instead of ignoring it (CLAUDE.md rule 6: no suppressions)"
RUFF_KEYS = {"ignore", "extend-ignore", "per-file-ignores", "extend-per-file-ignores",
             "exclude", "extend-exclude"}
MYPY_KEYS = {"ignore_errors", "ignore_missing_imports", "disable_error_code", "exclude",
             "follow_imports"}
PYTEST_ADDOPTS = ("--ignore", "--deselect", "-p no:", "--continue-on-collection-errors")
TOML_FILES = {"pyproject.toml", "ruff.toml", ".ruff.toml"}
INI_FILES = {"setup.cfg", "mypy.ini", ".mypy.ini", "pytest.ini", "tox.ini"}
SKIP_DIRS = {".git", ".slop-dr", ".venv", "venv", "node_modules", "build", "dist"}

found = []


def line_of(text, key):
    for n, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith((key, f'"{key}"')) or (stripped.startswith("[") and f".{key}]" in line):
            return n
    return 1


def report(path, text, tool, key):
    found.append({"rule": RULE, "path": path, "line": line_of(text, key),
                  "message": f"{tool} config sets '{key}': {FIX}"})


def walk_ruff(node, path, text):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in RUFF_KEYS and value:
                report(path, text, "ruff", key)
            walk_ruff(value, path, text)


def check_mypy(section, path, text):
    for key, value in section.items():
        if key == "follow_imports" and str(value).lower() not in ("skip", "silent"):
            continue
        if key in MYPY_KEYS and value not in (False, "False", "false", "", []):
            report(path, text, "mypy", key)


def check_pytest(section, path, text):
    warnings = section.get("filterwarnings", [])
    if isinstance(warnings, str):
        warnings = warnings.splitlines()
    if any(str(w).strip().startswith("ignore") for w in warnings):
        report(path, text, "pytest", "filterwarnings")
    addopts = section.get("addopts", "")
    addopts = " ".join(addopts) if isinstance(addopts, list) else str(addopts)
    if any(opt in addopts for opt in PYTEST_ADDOPTS):
        report(path, text, "pytest", "addopts")
    if section.get("norecursedirs"):
        report(path, text, "pytest", "norecursedirs")


for root, dirs, files in os.walk("."):
    dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
    for name in sorted(files):
        full = os.path.join(root, name)
        path = os.path.relpath(full, ".")
        if name in TOML_FILES:
            with open(full, "rb") as fh:
                raw = fh.read()
            text = raw.decode("utf-8", "replace")
            data = tomllib.loads(text)
            if name == "pyproject.toml":
                tool = data.get("tool", {})
                walk_ruff(tool.get("ruff", {}), path, text)
                mypy = tool.get("mypy", {})
                check_mypy(mypy, path, text)
                for override in mypy.get("overrides", []):
                    check_mypy(override, path, text)
                check_pytest(tool.get("pytest", {}).get("ini_options", {}), path, text)
            else:
                walk_ruff(data, path, text)
        elif name in INI_FILES:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(text)
            for section in parser.sections():
                if section == "mypy" or section.startswith("mypy-"):
                    check_mypy(dict(parser[section]), path, text)
                elif section in ("pytest", "tool:pytest"):
                    check_pytest(dict(parser[section]), path, text)

print(json.dumps(found))
