#!/usr/bin/env python3
"""Check the wider AI instruction estate against a reviewed manifest (optional).

``ai-ctx check`` proves the generated client files are current. This checker
answers the next question: is anything *else* feeding instructions to an AI
client? It discovers every file the common clients load (``AGENTS.md``,
``CLAUDE.md``, ``GEMINI.md``, Copilot instruction files, ``.claude/rules``
and similar), and fails on any that the manifest has not reviewed, on a
reviewed file whose hash changed, on surfaces that must not exist, on cited
paths that no longer resolve, and on Claude Code memory indexes that point at
missing bodies.

Discovery inside an instruction root is complete or it fails: symlinks,
unreadable entries and the depth/entry limits are reported, never skipped. A
configured ``scan`` or ``direct`` directory that does not exist is reported
too, so a misspelt manifest entry cannot make the audit vacuous. Any file the
checker cannot read or decode is a named failure, never a crash.

Usage::

    estate_check.py --manifest estate.json [--root PREFIX] [--json]
    estate_check.py --manifest estate.json [--root PREFIX] register PATH --reason TEXT

Exit 0 when the estate matches, 1 on any finding, 2 on usage errors.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Callable, Optional

from rulebook import StampError, verify_generated

NAMES = {"AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "CLAUDE.local.md",
         "GEMINI.md", "copilot-instructions.md", ".cursorrules"}
SUFFIXES = (".instructions.md", ".prompt.md")
# Directory names not descended into by a `scan` walk; the manifest key
# `skipDirectories` replaces this default list.
DEFAULT_SKIP = (".git", "node_modules", "workspaceStorage", "session-state", "sessions",
                "conversations", "cache", "dist", "build", ".next")
INSTRUCTION_ROOTS = (".github/instructions", ".copilot/instructions", "instructions", ".claude/rules")
NESTED_FILES = (".claude/CLAUDE.md", ".github/copilot-instructions.md")
# Citation scanning is a heuristic over prose. PATH_RE takes an absolute path
# that starts a token (not preceded by a word character, `:`, `/`, `.` or `*`,
# so URLs, globs and `..`-relative text are not paths) and runs to the first
# character that cannot be part of one in Markdown prose. check_citations then
# deliberately ignores: glob characters inside the path; a path inside a
# `<placeholder>` within the 45 characters before it; a prefix of a real path
# that contains spaces (only recognisable from a code span); a `:line` suffix;
# paths named in `pathExceptions`; and paths that are also Markdown link
# targets, which the link pass checks instead. Everything else must resolve.
PATH_RE = re.compile(r"(?<![\w:/.*])/(?:[^\s`<>\"'|;,(){}])+")
LINK_RE = re.compile(r"\]\(([^)\n]+)\)")
# Inside an instruction root, reaching either limit is a failure, never evidence of absence.
INSTRUCTION_MAX_DEPTH = 32
INSTRUCTION_MAX_ENTRIES = 10000

Local = Callable[[str], Path]


class ManifestError(ValueError):
    """The manifest is missing, unreadable or malformed."""


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_text(path: Path, what: str, failures: list[str]) -> Optional[str]:
    """UTF-8 text of ``path``, or None after appending a named failure."""
    try:
        return path.read_bytes().decode("utf-8")
    except OSError as exc:
        failures.append(f"unreadable {what} {path}: {exc.strerror or exc}")
    except UnicodeDecodeError:
        failures.append(f"{what} is not UTF-8 {path}")
    return None


def named_instruction(name: str) -> bool:
    """A file name every common client loads from its start directory or home."""
    return name in NAMES or name.endswith(SUFFIXES)


def discoverable(path: Path) -> bool:
    """True when discovery in this file's tree would yield it (the predicate ``register`` accepts)."""
    if named_instruction(path.name):
        return True
    if path.suffix != ".md":
        return False
    for directory in path.parents:
        if any(str(directory).endswith("/" + root) for root in INSTRUCTION_ROOTS):
            return True
        if directory.name == "rules" and directory.parent.name == ".claude":
            return True
    return False


def instruction_tree(root: Path, boundary: Path, failures: list[str]):
    """Markdown files under ``root``: a no-follow traversal that covers everything or reports why not."""
    # Check every component from the boundary down: lstat(root) alone would
    # follow a symlinked .github or .claude on the way.
    try:
        relative = root.relative_to(boundary)
    except ValueError:
        failures.append(f"instruction root escapes its directory {root}")
        return
    chain = [boundary]
    for component in relative.parts:
        chain.append(chain[-1] / component)
    for directory in chain:
        try:
            mode = directory.lstat().st_mode
        except FileNotFoundError:
            return
        except OSError as error:
            failures.append(f"instruction directory unavailable {directory}: {error}")
            return
        if stat.S_ISLNK(mode):
            failures.append(f"symlink instruction directory {directory}")
            return
        if not stat.S_ISDIR(mode):
            failures.append(f"instruction directory is not a directory {directory}")
            return
    pending, entries = [(root, 0)], 0
    while pending:
        directory, depth = pending.pop()
        if depth >= INSTRUCTION_MAX_DEPTH:
            failures.append(f"instruction scan depth limit {directory} (limit {INSTRUCTION_MAX_DEPTH})")
            continue
        try:
            with os.scandir(directory) as children:
                for child in children:
                    entry = Path(child.path)
                    entries += 1
                    if entries > INSTRUCTION_MAX_ENTRIES:
                        failures.append(f"instruction scan entry limit {root} (limit {INSTRUCTION_MAX_ENTRIES})")
                        return
                    # Version-control metadata is never entered; its presence
                    # means completeness cannot be shown.
                    if entry.name == ".git":
                        failures.append(f"instruction scan refused directory {entry}")
                        continue
                    try:
                        mode = entry.lstat().st_mode
                    except OSError as error:
                        failures.append(f"instruction entry unavailable {entry}: {error}")
                        continue
                    if stat.S_ISLNK(mode):
                        failures.append(f"symlink instruction tree entry {entry}")
                    elif stat.S_ISDIR(mode):
                        pending.append((entry, depth + 1))
                    elif stat.S_ISREG(mode):
                        if entry.name.endswith(".md"):
                            yield entry
                    else:
                        failures.append(f"unsupported instruction tree entry {entry}")
        except OSError as error:
            failures.append(f"instruction directory unreadable {directory}: {error}")


def candidates(directory: Path, failures: list[str], scanned: set[str]):
    """Instruction files a client started in ``directory`` would load."""
    try:
        mode = directory.lstat().st_mode
        if stat.S_ISLNK(mode):
            failures.append(f"symlink discovery directory {directory}")
            return
        if not stat.S_ISDIR(mode):
            return
        for entry in directory.iterdir():
            if named_instruction(entry.name):
                yield entry
    except FileNotFoundError:
        return
    except OSError as error:
        failures.append(f"discovery directory unavailable {directory}: {error}")
        return
    for rel in NESTED_FILES:
        p = directory / rel
        if p.parent.is_symlink():
            failures.append(f"symlink instruction directory {p.parent}")
            continue
        if p.exists() or p.is_symlink():
            yield p
    roots = list(INSTRUCTION_ROOTS)
    if directory.name == ".claude":
        roots.append("rules")  # a user-level .claude directory is itself a client home
    for rel in roots:
        root = directory / rel
        if str(root) not in scanned:
            scanned.add(str(root))
            yield from instruction_tree(root, directory, failures)


def walk(root: Path, depth: int, skip: set[str], failures: list[str]):
    """Subdirectories of ``root`` down to ``depth`` levels, never through a symlink or a skipped name."""
    if not root.is_dir() or root.is_symlink():
        return
    try:
        children = list(root.iterdir())
    except OSError as error:
        failures.append(f"scan directory unreadable {root}: {error.strerror or error}")
        return
    for p in children:
        if p.name in skip:
            continue
        yield p
        if depth > 0 and p.is_dir() and not p.is_symlink():
            yield from walk(p, depth - 1, skip, failures)


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def _string_list(manifest: dict, key: str, path: Path) -> None:
    value = manifest.get(key, [])
    _expect(isinstance(value, list) and all(isinstance(x, str) for x in value),
            f"manifest {key} must be a list of strings: {path}")


def load_manifest(path: Path) -> dict:
    """Parse and validate the manifest; every shape error is a ManifestError, never a traceback."""
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ManifestError(f"manifest unreadable {path}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ManifestError(f"manifest is not UTF-8 {path}") from exc
    except json.JSONDecodeError as exc:
        raise ManifestError(f"manifest is not JSON {path}: {exc.msg} line {exc.lineno}") from exc
    _expect(isinstance(manifest, dict) and manifest.get("version") == 1 and isinstance(manifest.get("allowed", {}), dict),
            f"manifest needs version 1 and an 'allowed' object: {path}")
    for logical, spec in manifest.get("allowed", {}).items():
        _expect(isinstance(spec, dict), f"allowed {logical}: entry must be an object with a role")
        _expect(spec.get("role") in ("reviewed", "generated", "managed"),
                f"allowed {logical}: role must be reviewed, generated or managed")
        if spec["role"] == "reviewed":
            _expect(bool(re.fullmatch(r"[0-9a-f]{64}", str(spec.get("sha256", "")))),
                    f"allowed {logical}: a reviewed file needs its sha256")
    scan = manifest.get("scan", [])
    _expect(isinstance(scan, list) and all(
        isinstance(e, list) and len(e) == 2 and isinstance(e[0], str) and isinstance(e[1], int) and not isinstance(e[1], bool)
        for e in scan), f"manifest scan must be a list of [directory, depth] pairs: {path}")
    for key in ("direct", "forbidden", "citationSources", "inertPatterns", "foreignMarkers", "memoryRoots", "skipDirectories"):
        _string_list(manifest, key, path)
    for key in ("pathExceptions", "inertCitationSources"):
        _expect(isinstance(manifest.get(key, {}), dict), f"manifest {key} must be an object: {path}")
    env = manifest.get("requiredEnvironment", [])
    _expect(isinstance(env, list) and all(
        isinstance(e, dict) and all(isinstance(e.get(k), str) for k in ("file", "name", "value")) for e in env),
        f"manifest requiredEnvironment entries need string file, name and value: {path}")
    return manifest


def check_citations(m: dict, local: Local, failures: list[str]) -> int:
    """Every absolute path or Markdown link in a citation source must resolve (see PATH_RE)."""
    count = 0
    exceptions = m.get("pathExceptions", {})
    for logical in m.get("citationSources", []):
        if logical in m.get("inertCitationSources", {}):
            continue
        p = local(logical)
        if not p.is_file():
            failures.append(f"citation source missing {logical}")
            continue
        text = read_text(p, "citation source", failures)
        if text is None:
            continue
        if "<!-- ai-ctx:begin -->" in text:
            text = text.split("<!-- ai-ctx:begin -->", 1)[1].split("<!-- ai-ctx:end -->", 1)[0]
        links = [t.split(" ", 1)[0] for t in LINK_RE.findall(text)]
        code_paths = [x for x in re.findall(r"`(/[^`\n]+)`", text) if " " in x and local(x).exists()]
        for match in PATH_RE.finditer(text):
            path = match.group().rstrip(".:/") or "/"
            before = text[max(0, match.start() - 45):match.start()]
            if any(c in path for c in "*?[]") or ("<" in before and ">" in before):
                continue  # a pattern or a <placeholder> example, not a path
            if any(x.startswith(path + " ") for x in code_paths):
                continue  # the start of a real path that contains spaces
            path = re.sub(r":\d+$", "", path)
            count += 1
            if path in exceptions or path in links:
                continue
            if not local(path).exists():
                failures.append(f"unresolved cited path {path} in {logical}")
        for target in LINK_RE.findall(text):
            target = re.sub(r":\d+$", "", target.split("#", 1)[0])
            if not target or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target) or "<" in target or target in exceptions:
                continue
            dest = local(target) if target.startswith("/") else p.parent / target
            count += 1
            if not dest.exists():
                failures.append(f"unresolved linked path {target} in {logical}")
    return count


def check_memory(m: dict, local: Local, failures: list[str]) -> int:
    """Claude Code memory: every body indexed in MEMORY.md, every pointer and wiki-link resolves."""
    count, seen = 0, set()
    for logical in m.get("memoryRoots", []):
        root = local(logical)
        if not root.is_dir():
            failures.append(f"memory root unavailable {logical}")
            continue
        try:
            buckets = sorted(root.iterdir())
        except OSError as error:
            failures.append(f"memory root unreadable {logical}: {error.strerror or error}")
            continue
        for bucket in buckets:
            directory = bucket / "memory"
            if not directory.is_dir() or str(directory.resolve()) in seen:
                continue
            seen.add(str(directory.resolve()))
            try:
                bodies = {p.name for p in directory.iterdir() if p.suffix == ".md" and p.name != "MEMORY.md" and p.is_file()}
            except OSError as error:
                failures.append(f"memory directory unreadable {directory}: {error.strerror or error}")
                continue
            index = directory / "MEMORY.md"
            if not bodies and not index.exists():
                continue
            count += 1
            if not index.is_file():
                failures.append(f"missing memory index {index}")
                continue
            index_text = read_text(index, "memory index", failures)
            if index_text is None:
                continue
            linked = set()
            for target in LINK_RE.findall(index_text):
                if re.match(r"[a-zA-Z]+:", target) or target.startswith("/"):
                    continue
                target = target.split("#", 1)[0]
                if target.endswith(".md"):
                    linked.add(target)
                    if not (directory / target).is_file():
                        failures.append(f"dangling memory pointer {index}: {target}")
            for name in sorted(bodies - linked):
                failures.append(f"unindexed memory body {directory / name}")
            for name in sorted(bodies):
                body_text = read_text(directory / name, "memory body", failures)
                if body_text is None:
                    continue
                for wiki in re.findall(r"\[\[([^]|]+)(?:\|[^]]+)?\]\]", body_text):
                    if not any((base / (wiki + ".md")).is_file() for base in (directory, directory / "arc")):
                        failures.append(f"dangling memory wiki-link {directory / name}: {wiki}")
    return count


def check_environment(m: dict, local: Local, failures: list[str]) -> None:
    """Each required ``export NAME=value`` appears exactly once in its shell file."""
    for spec in m.get("requiredEnvironment", []):
        text = read_text(local(spec["file"]), "environment source", failures)
        if text is None:
            continue
        exports = re.findall(r"^\s*export\s+" + re.escape(spec["name"]) + r"\s*=\s*([^\r\n#]+)", text, re.M)
        if [value.strip() for value in exports] != [spec["value"]]:
            failures.append(f"environment export differs {spec['file']}: {spec['name']} (want exactly one, = {spec['value']})")


def check_forbidden(m: dict, local: Local, failures: list[str]) -> None:
    for logical in m.get("forbidden", []):
        p = local(logical)
        if p.exists() or p.is_symlink():
            failures.append(f"forbidden instruction surface {logical}")


def discover(m: dict, root: str, cwd: Path, local: Local, failures: list[str]) -> set[Path]:
    """Every instruction file a client would load from the configured directories."""
    discovered: set[Path] = set()
    scanned: set[str] = set()
    skip = set(m.get("skipDirectories", DEFAULT_SKIP))

    def configured(logical: str, kind: str) -> Optional[Path]:
        base = local(logical)
        if not base.exists() and not base.is_symlink():
            failures.append(f"{kind} directory missing {logical}")
            return None
        if not base.is_dir():
            failures.append(f"{kind} directory is not a directory {logical}")
            return None
        return base

    for logical, depth in m.get("scan", []):
        base = configured(logical, "scan")
        if base is None:
            continue
        discovered.update(candidates(base, failures, scanned))
        for directory in walk(base, depth, skip, failures):
            if directory.is_dir() and not directory.is_symlink():
                discovered.update(candidates(directory, failures, scanned))
    for logical in m.get("direct", []):
        base = configured(logical, "direct")
        if base is not None:
            discovered.update(candidates(base, failures, scanned))
    if not root:
        # Clients also load instructions from every ancestor of their start directory.
        for d in (cwd, *cwd.parents):
            discovered.update(candidates(d, failures, scanned))
    return discovered


def check_discovery(m: dict, root: str, cwd: Path, local: Local, discovered: set[Path], failures: list[str]) -> list[str]:
    """Every discovered file is allowed, or inert and not active; returns the inert ones."""
    known = {str(local(k)) for k in m.get("allowed", {})}
    inert = []
    for p in sorted(discovered):
        if str(p) in known:
            continue
        if not root and any(fnmatch.fnmatch(str(p), pat) for pat in m.get("inertPatterns", [])):
            # Vendored reference copies are inert while inspecting, but not when
            # a client is started inside them.
            if cwd == p.parent or p.parent in cwd.parents:
                failures.append(f"inert instruction is active in the current directory {p}")
            else:
                inert.append(str(p))
            continue
        failures.append(f"unreviewed instruction {p}")
    return sorted(set(inert))


def check_allowed(m: dict, local: Local, failures: list[str]) -> int:
    """Each allowed file exists as a regular file and matches its role; returns how many were checked."""
    markers = m.get("foreignMarkers", [])
    checked = 0
    for logical, spec in m.get("allowed", {}).items():
        p = local(logical)
        if p.is_symlink():
            failures.append(f"symlink instruction {logical}")
            continue
        if not p.is_file():
            failures.append(f"missing reviewed instruction {logical}")
            continue
        checked += 1
        if spec["role"] == "managed":
            continue
        try:
            data = p.read_bytes()
        except OSError as exc:
            failures.append(f"unreadable instruction {logical}: {exc.strerror or exc}")
            continue
        if spec["role"] == "generated":
            try:
                _, body = verify_generated(data)
            except StampError as exc:
                failures.append(f"edited or unstamped generated instruction {logical}: {exc}")
                continue
            numbers = [int(x) for x in re.findall(rb"(?m)^(\d+)\. ", body)]
            if not numbers or numbers != list(range(1, len(numbers) + 1)):
                failures.append(f"generated instruction has missing or repeated rules {logical}")
            continue
        if hashlib.sha256(data).hexdigest() != spec["sha256"]:
            failures.append(f"reviewed instruction changed {logical}")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            failures.append(f"reviewed instruction is not UTF-8 {logical}")
            continue
        for marker in markers:
            if marker in text:
                failures.append(f"foreign rules marker {marker!r} in {logical}")
        if m.get("claudeImportsAgents") and p.name == "CLAUDE.md":
            if text != "@AGENTS.md\n":
                failures.append(f"CLAUDE.md is not the single line @AGENTS.md {logical}")
            elif not (p.parent / "AGENTS.md").is_file():
                failures.append(f"CLAUDE.md imports a missing AGENTS.md {logical}")
    return checked


def check(m: dict, root: str, cwd: Path) -> dict:
    """Run every check and return the result document; a failure is a named string, never an exception."""
    def local(logical: str) -> Path:
        return Path(root) / logical.lstrip("/") if root else Path(logical)

    failures: list[str] = []
    check_environment(m, local, failures)
    check_forbidden(m, local, failures)
    discovered = discover(m, root, cwd, local, failures)
    inert = check_discovery(m, root, cwd, local, discovered, failures)
    checked = check_allowed(m, local, failures)
    citations = check_citations(m, local, failures)
    memory = check_memory(m, local, failures)
    return {"ok": not failures, "checkedInstructions": checked, "checkedCitations": citations,
            "checkedMemoryIndexes": memory, "inertSurfaces": inert, "failures": sorted(set(failures))}


def register(manifest_path: Path, m: dict, path: str, reason: str, root: str = "") -> str:
    """Record ``path`` as a reviewed file with its current hash; returns the logical path stored.

    Any file discovery would yield is accepted. With ``root``, a physical path
    under the prefix is stored without it, and a logical path is read through it.
    """
    physical = Path(path).absolute()
    logical = str(physical)
    if root:
        prefix = Path(root).absolute()
        try:
            logical = "/" + str(physical.relative_to(prefix))
        except ValueError:
            physical = prefix / logical.lstrip("/")
    if not discoverable(physical) or physical.is_symlink() or not physical.is_file():
        raise ManifestError(f"only a regular file that discovery would find ({', '.join(sorted(NAMES))}, "
                            f"*{', *'.join(SUFFIXES)}, Markdown under {', '.join(INSTRUCTION_ROOTS)}) can be registered: {physical}")
    try:
        text = physical.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"cannot read {physical}: {exc}") from exc
    for marker in m.get("foreignMarkers", []):
        if marker in text:
            raise ManifestError(f"{physical} carries foreign rules marker {marker!r}; generated rules belong in ai-ctx shims")
    m.setdefault("allowed", {})[logical] = {"role": "reviewed", "sha256": sha(physical), "reason": reason}
    sources = m.setdefault("citationSources", [])
    if logical not in sources:
        sources.append(logical)
    manifest_path.write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return logical


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="estate_check.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--manifest", required=True, type=Path)
    ap.add_argument("--root", default="", help="fixture prefix for every manifest path")
    ap.add_argument("--cwd", type=Path, default=Path.cwd())
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--reason", help="why the file is accepted (register)")
    ap.add_argument("command", nargs="?", choices=("register",))
    ap.add_argument("path", nargs="?")
    args = ap.parse_args(argv)
    try:
        m = load_manifest(args.manifest)
        if args.command == "register":
            if not args.path or not args.reason:
                ap.error("register needs PATH and --reason")
            print(f"Registered reviewed instruction {register(args.manifest, m, args.path, args.reason, args.root)}")
            return 0
        result = check(m, args.root, args.cwd.absolute())
    except ManifestError as exc:
        print(f"AI estate ERROR: {exc}")
        return 1
    except (OSError, UnicodeDecodeError) as exc:
        print(f"AI estate ERROR: {type(exc).__name__}: {exc}")
        return 1
    if args.json:
        print(json.dumps(result, indent=2))
    elif result["failures"]:
        print("AI estate DRIFT: " + "; ".join(result["failures"]))
    else:
        print(f"AI estate OK: {result['checkedInstructions']} reviewed instructions | "
              f"{result['checkedCitations']} citations | {result['checkedMemoryIndexes']} memory indexes")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
