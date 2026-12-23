#!/usr/bin/env python3
"""Rules template model: region, rendering, completeness guard and stamps.

A rules template is a Markdown file whose delivered text sits between two
marker lines::

    <!-- ai-ctx:begin -->
    ...rules delivered to every AI client...
    <!-- ai-ctx:end -->

Everything outside the markers is for the people who edit the file. The
region is rendered by substituting ``{{NAME}}`` placeholders (inline values)
and whole-line ``{{NAME}}`` includes (the contents of another file). A
generated client file is one stamp line followed by the rendered body::

    <!-- ai-ctx tpl:<12 hex> body:<12 hex> inc:<12 hex|none> gen:<UTC time> ... -->

``tpl`` hashes the region before substitution, ``body`` the rendered text
after the stamp, ``inc`` the included files. Each lets ``ai-ctx check`` name
which input moved since the last sync.

This module is the single definition of that format; ``ai-ctx.sh``, the
Antigravity generator and its SessionStart hook all use it.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

BEGIN = "<!-- ai-ctx:begin -->"
END = "<!-- ai-ctx:end -->"
PLACEHOLDER = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}")
STAMP = re.compile(
    r"^<!-- ai-ctx tpl:(?P<tpl>[0-9a-f]{12}) body:(?P<body>[0-9a-f]{12}) "
    r"inc:(?P<inc>[0-9a-f]{12}|none) gen:(?P<gen>[0-9]{8}T[0-9]{6}Z) .* -->$"
)
RULE_LINE = re.compile(r"^([0-9]+)\. ", re.M)

EXIT_USAGE = 2
EXIT_TEMPLATE = 3
EXIT_GUARD = 4
EXIT_STAMP = 5

# The token a client is told to report when the complete rules cannot be validated.
# The Antigravity guard file and its SessionStart hook both use this one definition.
UNAVAILABLE_TOKEN = "AI_CTX_RULES_UNAVAILABLE"


class UsageError(ValueError):
    """A command-line argument is malformed."""


class TemplateError(ValueError):
    """The template or an include file cannot be read or has no single region."""


class GuardError(ValueError):
    """The rendered body is incomplete; ``reasons`` lists every failed check."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class StampError(ValueError):
    """A generated file has no valid stamp line or its body does not match it."""


def hash12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def read_text(path: str | Path, what: str) -> str:
    try:
        return Path(path).read_bytes().decode("utf-8")
    except OSError as exc:
        raise TemplateError(f"{what} unreadable: {path}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise TemplateError(f"{what} is not UTF-8: {path}") from exc


def region(template_text: str) -> str:
    """Lines strictly between the markers, each ending in a newline."""
    lines = template_text.split("\n")
    begins = [i for i, line in enumerate(lines) if line == BEGIN]
    ends = [i for i, line in enumerate(lines) if line == END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        hint = "; the file has CRLF line endings, which never match" if "\r\n" in template_text else ""
        raise TemplateError(
            f"template needs exactly one '{BEGIN}' line followed by one '{END}' line "
            f"(found {len(begins)} begin, {len(ends)} end{hint})")
    return "".join(line + "\n" for line in lines[begins[0] + 1:ends[0]])


def render(region_text: str, values: dict[str, str], includes: dict[str, str]) -> str:
    """Rendered body: includes replace whole lines, values replace inline tokens.

    Substitution is a single pass, so a value that itself contains ``{{X}}`` is
    delivered literally rather than expanded again.
    """
    out = []
    for line in region_text.split("\n"):
        whole = PLACEHOLDER.fullmatch(line)
        if whole and whole[1] in includes:
            out.append(includes[whole[1]].rstrip("\n"))
            continue
        out.append(PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), line))
    return "\n".join(out).rstrip("\n") + "\n"


def include_hash(includes: dict[str, str]) -> str:
    """Content hash of the include files; the order they were declared in does not matter."""
    if not includes:
        return "none"
    data = b"".join(name.encode() + b"\0" + text.encode() + b"\0" for name, text in sorted(includes.items()))
    return hash12(data)


@dataclass
class Guard:
    """Completeness rules a body must meet before it is written anywhere."""

    min_rules: int = 1
    principle_prefix: str = ""
    principle_count: int = 0
    headings: list[str] = field(default_factory=list)

    def reasons(self, body: str) -> list[str]:
        found = []
        unresolved = sorted(set(PLACEHOLDER.findall(body)))
        if unresolved:
            found.append("unresolved placeholder " + ", ".join("{{%s}}" % n for n in unresolved))
        lines = set(body.split("\n"))
        for heading in self.headings:
            if heading not in lines:
                found.append(f"required line missing: {heading!r}")
        numbers = [int(n) for n in RULE_LINE.findall(body)]
        if numbers != list(range(1, len(numbers) + 1)):
            found.append("numbered rules are not contiguous from 1 (" + ",".join(map(str, numbers[:40])) + ")")
        if len(numbers) < self.min_rules:
            found.append(f"{len(numbers)} numbered rules, at least {self.min_rules} required")
        if self.principle_prefix:
            pattern = re.compile("^" + re.escape(self.principle_prefix) + r"([0-9]{2}) ", re.M)
            ids = pattern.findall(body)
            expected = [f"{i:02d}" for i in range(1, self.principle_count + 1)]
            if sorted(ids) != expected:
                missing = [p for p in expected if ids.count(p) == 0]
                repeated = sorted({p for p in ids if ids.count(p) > 1})
                extra = sorted({p for p in ids if p not in expected})
                detail = []
                if missing:
                    detail.append("missing " + ",".join(self.principle_prefix + p for p in missing))
                if repeated:
                    detail.append("repeated " + ",".join(self.principle_prefix + p for p in repeated))
                if extra:
                    detail.append("unexpected " + ",".join(self.principle_prefix + p for p in extra))
                found.append(f"principles block incomplete: {len(ids)} of {self.principle_count} "
                             f"({'; '.join(detail)})")
        return found

    def check(self, body: str) -> None:
        reasons = self.reasons(body)
        if reasons:
            raise GuardError(reasons)

    def as_args(self) -> list[str]:
        """The same guard as command-line options (for the SessionStart hook)."""
        args = ["--min-rules", str(self.min_rules)]
        if self.principle_prefix:
            args += ["--principle-prefix", self.principle_prefix, "--principle-count", str(self.principle_count)]
        for heading in self.headings:
            args += ["--heading", heading]
        return args


def add_guard_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--min-rules", type=int, default=1, help="minimum numbered rules (default 1)")
    parser.add_argument("--principle-prefix", default="", help="prefix of the principles block, e.g. P-")
    parser.add_argument("--principle-count", type=int, default=0, help="principles PREFIX01..PREFIXnn required once each")
    parser.add_argument("--heading", action="append", default=[], help="exact line the body must contain (repeatable)")


def guard_from_args(args: argparse.Namespace) -> Guard:
    if args.principle_prefix and args.principle_count < 1:
        raise UsageError("--principle-prefix needs --principle-count >= 1")
    return Guard(args.min_rules, args.principle_prefix, args.principle_count, list(args.heading))


@dataclass
class Stamp:
    tpl: str
    body: str
    inc: str
    gen: str


def stamp_line(stamp: Stamp, template_label: str) -> str:
    return (f"<!-- ai-ctx tpl:{stamp.tpl} body:{stamp.body} inc:{stamp.inc} gen:{stamp.gen} "
            f"generated from {template_label}; edit that file and run ai-ctx sync, never this one -->")


def parse_stamp(line: str) -> Stamp | None:
    match = STAMP.match(line)
    return Stamp(match["tpl"], match["body"], match["inc"], match["gen"]) if match else None


def split_generated(data: bytes) -> tuple[Stamp, bytes]:
    """Stamp and body of a generated file; StampError when either is unusable."""
    first, sep, body = data.partition(b"\n")
    stamp = parse_stamp(first.decode("utf-8", "replace"))
    if stamp is None or not sep:
        raise StampError("no ai-ctx stamp on the first line")
    return stamp, body


def verify_generated(data: bytes) -> tuple[Stamp, bytes]:
    stamp, body = split_generated(data)
    if hash12(body) != stamp.body:
        raise StampError(f"body hash {hash12(body)} does not match stamp body:{stamp.body}")
    return stamp, body


def _pairs(items: list[str], option: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            raise UsageError(f"{option} expects NAME=VALUE with NAME in [A-Z][A-Z0-9_]*: {item!r}")
        out[name] = value
    return out


def _inputs(args: argparse.Namespace) -> tuple[str, dict[str, str], dict[str, str]]:
    """Template region, values and include texts named on the command line."""
    values = _pairs(args.set, "--set")
    includes = {name: read_text(path, f"include {name}")
                for name, path in _pairs(args.include, "--include").items()}
    return region(read_text(args.template, "template")), values, includes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rulebook.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("region", "render", "hashes", "build"):
        p = sub.add_parser(name)
        p.add_argument("template")
        p.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
        p.add_argument("--include", action="append", default=[], metavar="NAME=FILE")
        if name == "build":
            add_guard_args(p)
            p.add_argument("--gen", required=True, help="UTC generation time, YYYYMMDDTHHMMSSZ")
            p.add_argument("--label", required=True, help="template path written into the stamp")
    p = sub.add_parser("inspect", help="print tpl, body, inc, gen and the actual body hash of a generated file")
    p.add_argument("file")
    p = sub.add_parser("guard", help="check a body read from stdin")
    add_guard_args(p)
    args = parser.parse_args(argv)

    try:
        if args.action == "inspect":
            stamp, body = split_generated(Path(args.file).read_bytes())
            print("\t".join((stamp.tpl, stamp.body, stamp.inc, stamp.gen, hash12(body))))
            return 0
        if args.action == "guard":
            guard_from_args(args).check(sys.stdin.buffer.read().decode("utf-8"))
            return 0
        region_text, values, includes = _inputs(args)
        if args.action == "region":
            sys.stdout.write(region_text)
            return 0
        body = render(region_text, values, includes)
        if args.action == "render":
            sys.stdout.write(body)
            return 0
        tpl, inc = hash12(region_text.encode()), include_hash(includes)
        if args.action == "hashes":
            print("\t".join((tpl, hash12(body.encode()), inc)))
            return 0
        if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", args.gen):
            raise UsageError(f"--gen must be YYYYMMDDTHHMMSSZ: {args.gen!r}")
        guard_from_args(args).check(body)
        sys.stdout.write(stamp_line(Stamp(tpl, hash12(body.encode()), inc, args.gen), args.label) + "\n" + body)
        return 0
    except UsageError as exc:
        print(f"ai-ctx: USAGE: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except TemplateError as exc:
        print(f"ai-ctx: TEMPLATE: {exc}", file=sys.stderr)
        return EXIT_TEMPLATE
    except GuardError as exc:
        print("ai-ctx: GUARD: sync refused: " + "; ".join(exc.reasons), file=sys.stderr)
        return EXIT_GUARD
    except (StampError, OSError) as exc:
        where = f" {args.file}" if args.action == "inspect" else ""
        print(f"ai-ctx: STAMP:{where}: {exc}", file=sys.stderr)
        return EXIT_STAMP


if __name__ == "__main__":
    sys.exit(main())
