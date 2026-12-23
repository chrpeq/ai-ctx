#!/usr/bin/env python3
"""Antigravity SessionStart hook: inject the complete rules in bounded parts.

Antigravity runs this once per conversation with a JSON payload on stdin and
reads ``{"injectSteps": [{"systemMessage": {"systemMessage": ...}}, ...]}``
from stdout. Those steps persist across later turns and resume.

A single message holding the whole rules file was cut by the client's message
renderer, so the source is split at numbered-rule and paragraph boundaries
into parts below ``--part-bytes`` UTF-8 bytes. Each part opens with a comment
binding the source hash, its ordinal and its byte range; joining the parts
reproduces every source byte exactly once.

If the source is missing, edited since generation or incomplete, the hook
injects one stop diagnostic instead. SessionStart has no documented way to
cancel a session, so this persistent instruction (repeated by the global
guard file) is the strongest fail-closed signal available.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from rulebook import (UNAVAILABLE_TOKEN, GuardError, StampError, UsageError, add_guard_args, guard_from_args,
                      verify_generated)

# In the recorded tests every part below 20,000 bytes arrived whole while one
# 62 KB message was cut; the default part size leaves room for the header.
MESSAGE_LIMIT = 20000
DEFAULT_PART_BYTES = 19000
UNAVAILABLE = (f"{UNAVAILABLE_TOKEN}: the complete rules could not be validated. "
               "Stop; do not start task work and do not read a rules file as a fallback. "
               "Report this diagnostic.")


class HookError(ValueError):
    """The payload or the source cannot be delivered."""


def partition(source: bytes, part_bytes: int) -> list[bytes]:
    blocks = [b for b in re.split(rb"(?m)(?=^[0-9]+\. )|(?<=\n\n)", source) if b]
    groups, current = [], b""
    for block in blocks:
        if len(block) > part_bytes:
            raise HookError(f"one rule or paragraph is {len(block)} bytes, above the {part_bytes}-byte part size")
        if current and len(current) + len(block) > part_bytes:
            groups.append(current)
            current = b""
        current += block
    if current:
        groups.append(current)
    if b"".join(groups) != source:
        raise HookError("partition does not reproduce the source")
    return groups


def steps(source: bytes, part_bytes: int) -> list[dict]:
    groups = partition(source, part_bytes)
    source_hash = hashlib.sha256(source).hexdigest()
    out, offset = [], 0
    for index, part in enumerate(groups, 1):
        header = (f"<!-- ai-ctx part:{index:02d}/{len(groups):02d} source-sha256:{source_hash} "
                  f"range:{offset}:{offset + len(part)} -->\n")
        message = header + part.decode("utf-8")
        if len(message.encode("utf-8")) >= MESSAGE_LIMIT:
            raise HookError(f"part {index} is {len(message.encode('utf-8'))} bytes, not below {MESSAGE_LIMIT}")
        out.append({"systemMessage": {"systemMessage": message}})
        offset += len(part)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agy_context_hook.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", type=Path, default=Path.home() / ".gemini/config/ai-ctx-source.md")
    parser.add_argument("--part-bytes", type=int, default=DEFAULT_PART_BYTES)
    add_guard_args(parser)
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or not payload.get("conversationId"):
            raise HookError("SessionStart payload has no conversationId")
        source = args.source.read_bytes()
        _, body = verify_generated(source)
        guard_from_args(args).check(body.decode("utf-8"))
        result = steps(source, args.part_bytes)
    except (HookError, StampError, GuardError, UsageError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"ai-ctx hook: {type(exc).__name__}: {exc}", file=sys.stderr)
        result = [{"systemMessage": {"systemMessage": UNAVAILABLE}}]
    print(json.dumps({"injectSteps": result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
