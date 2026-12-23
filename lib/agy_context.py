#!/usr/bin/env python3
"""Generate or check Antigravity's rules delivery: global guard, inert source, SessionStart hook.

Antigravity truncates a large global rules file and demotes rule files once an
aggregate rule budget is spent (see README, "Why Antigravity gets a hook").
So the complete rules are not written to its global ``GEMINI.md``. Instead:

* the global file becomes a short guard that tells the model to stop and
  report ``AI_CTX_RULES_UNAVAILABLE`` if the full rules are absent;
* the complete stamped rendering is copied byte for byte to an inert source
  file that no client loads by itself;
* one SessionStart handler is registered in ``hooks.json``; it runs
  ``agy_context_hook.py``, which re-validates the source and injects it in
  bounded parts.

``plan`` reports what would be written, ``sync`` writes it, ``check`` verifies
the exact bytes and the registration. Output is one JSON document; exit 0
means accepted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import sys
from pathlib import Path

import jsonc
from rulebook import (UNAVAILABLE_TOKEN, Guard, GuardError, StampError, UsageError, add_guard_args,
                      guard_from_args, verify_generated)

HOOK_ID = "ai-ctx"
HOOK_SCRIPT = "agy_context_hook.py"


class AgyError(ValueError):
    """The source or an output location cannot be used."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hook_command(base: str, logical_source: str, guard: Guard) -> str:
    """Handler command: the configured interpreter and script, plus the source and guard it must enforce."""
    return " ".join([base, "--source", shlex.quote(logical_source), *map(shlex.quote, guard.as_args())])


def generate(source: bytes, global_file: Path, source_file: Path, guard: Guard) -> dict:
    try:
        stamp, body = verify_generated(source)
        guard.check(body.decode("utf-8"))
    except StampError as exc:
        raise AgyError(f"source rejected: {exc}") from exc
    except GuardError as exc:
        raise AgyError("source rejected: " + "; ".join(exc.reasons)) from exc
    if not source.endswith(b"\n"):
        raise AgyError("source rejected: no final newline")
    first = source.split(b"\n", 1)[0]
    source_hash = digest(source)
    stub = first + (
        "\n<!-- Antigravity receives these rules once per conversation from its registered "
        f"SessionStart hook; source-sha256 {source_hash}. This file carries no rule text. -->\n"
        "If the complete rules (every numbered rule) are absent from this conversation, stop and "
        f"report {UNAVAILABLE_TOKEN}. Do not start task work and do not read a rules file as a fallback.\n"
    ).encode()
    numbers = [int(n) for n in re.findall(rb"(?m)^([0-9]+)\. ", body)]
    return {"schema": 1, "sourceSha256": source_hash, "sourceBytes": len(source), "tpl": stamp.tpl,
            "rules": len(numbers), "delivery": "SessionStart.injectSteps",
            "files": [{"path": str(global_file), "role": "global-guard", "data": stub},
                      {"path": str(source_file), "role": "hook-source", "data": source}]}


def location_errors(paths: list[Path], rules_dir: Path, hooks: dict) -> list[str]:
    errors = []
    # A rule file left from an earlier per-file experiment would deliver part of
    # the rules twice and spend the aggregate budget; removal is the owner's call.
    for path in sorted(rules_dir.glob("ai-ctx-*.md")):
        errors.append(f"obsolete managed rule file needs manual removal: {path}")
    for path in sorted(rules_dir.glob("*.md")):
        if re.search(rb"(?m)^trigger:\s*always_on\s*$", path.read_bytes()):
            errors.append(f"always_on rule file competes for the rule budget: {path}")
    for path in paths:
        for candidate in (path, *path.parents):
            if candidate.is_symlink():
                errors.append(f"output path goes through a symlink: {candidate}")
                break
    for name, config in hooks.items():
        if name == HOOK_ID or not isinstance(config, dict):
            continue
        for handler in config.get("SessionStart", []):
            if isinstance(handler, dict) and HOOK_SCRIPT in str(handler.get("command", "")):
                errors.append(f"second SessionStart handler runs {HOOK_SCRIPT}: {name}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agy_context.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("plan", "sync", "check"))
    parser.add_argument("--source", required=True, help="complete stamped rendering, or - for stdin")
    parser.add_argument("--global-file", required=True, type=Path)
    parser.add_argument("--source-file", required=True, type=Path)
    parser.add_argument("--hooks-file", required=True, type=Path)
    parser.add_argument("--hook-command", required=True, help="interpreter and hook script, e.g. 'python3 /usr/local/lib/ai-ctx/lib/agy_context_hook.py'")
    parser.add_argument("--logical-source", help="source path written into the hook command (default: --source-file)")
    parser.add_argument("--rules-dir", type=Path, help="Antigravity rule files directory checked for competing rules (default: rules/ beside --source-file)")
    add_guard_args(parser)
    args = parser.parse_args(argv)
    outputs = [args.global_file, args.source_file, args.hooks_file]
    if any(not p.is_absolute() for p in outputs):
        parser.error("output paths must be absolute")
    if len(set(outputs)) != len(outputs):
        parser.error("output paths must be distinct")
    rules_dir = args.rules_dir or args.source_file.parent / "rules"
    guard = guard_from_args(args)

    source = sys.stdin.buffer.read() if args.source == "-" else Path(args.source).read_bytes()
    result = generate(source, args.global_file, args.source_file, guard)
    handler = {"type": "command", "timeout": 10,
               "command": hook_command(args.hook_command, args.logical_source or str(args.source_file), guard)}
    registration = {"SessionStart": [handler]}
    result["hookRegistration"] = {"file": str(args.hooks_file), "id": HOOK_ID, "handler": handler}
    # Read with the same JSONC tolerance as the settings checks; written back as plain JSON.
    hooks = jsonc.load_path(str(args.hooks_file)) if args.hooks_file.exists() else {}
    if not isinstance(hooks, dict):
        raise AgyError(f"hooks file is not a JSON object: {args.hooks_file}")
    errors = location_errors(outputs, rules_dir, hooks)

    if args.action == "sync" and not errors:
        for f in result["files"]:
            path = Path(f["path"])
            before = path.read_bytes() if path.exists() else None
            f["changed"] = before != f["data"]
            if f["changed"]:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(f["data"])
        hooks[HOOK_ID] = registration
        args.hooks_file.parent.mkdir(parents=True, exist_ok=True)
        args.hooks_file.write_text(json.dumps(hooks, indent=2) + "\n", encoding="utf-8")
    if args.action in ("sync", "check") and not errors:
        if hooks.get(HOOK_ID) != registration:
            errors.append(f"SessionStart registration missing or different: {args.hooks_file} [{HOOK_ID}]")
        for f in result["files"]:
            path = Path(f["path"])
            if not path.is_file() or path.read_bytes() != f["data"]:
                errors.append(f"{f['role']} differs from the current source: {path}")
    for f in result["files"]:
        data = f.pop("data")
        f.update(sha256=digest(data), bytes=len(data))
    result.update(action=args.action, accepted=not errors, errors=errors)
    print(json.dumps(result, indent=2))
    return int(bool(errors))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (AgyError, UsageError, jsonc.JsoncError, OSError, UnicodeError) as exc:
        print(json.dumps({"accepted": False, "errors": [f"{type(exc).__name__}: {exc}"]}))
        sys.exit(1)
