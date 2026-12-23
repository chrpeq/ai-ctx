# ai-ctx

One hand-edited rules file for every AI coding client on a machine — Claude Code, Codex, GitHub Copilot and Antigravity — and a check that proves each client's instruction file is still exactly what that file generates.

Repository: `https://github.com/chrpeq/ai-ctx`. Licence: MIT. The companion page `https://rpeq.com.au/ai-system/rulebook` carries the downloadable archive of this repository and the author's notes on it.

## The problem

Each AI coding client reads its standing instructions from its own file: `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, `~/.copilot/copilot-instructions.md`, `~/.gemini/GEMINI.md`. If you want the same rules everywhere, you keep several copies, and copies drift: someone edits one by hand, a tool rewrites another, a settings change makes a client load two of them, or a client quietly truncates the file. Nothing tells you. You find out when an agent does something one of its rules forbids.

ai-ctx was built to run the AI tools on the author's own Linux workstation from one rules file. It does three things:

1. **sync** renders the rules template, refuses to write anything if the result is incomplete, and writes one identical stamped copy to every configured client file.
2. **check** proves every copy is current: unedited, identical to the others, generated from the template and include files as they are now, with the client settings that affect delivery still in effect. It prints one line and exits 0 or 1, so it fits a shell prompt, a timer or a CI job.
3. For **Antigravity**, which truncates large rule files, it delivers the rules through a SessionStart hook in hash-bound parts and fails closed when they cannot be validated.

## How it differs from common alternatives

- **`@AGENTS.md` import or symlinks.** Claude Code can import `AGENTS.md`, and a symlink makes two paths one file. Both keep the copies equal but prove nothing about what the client loads. Neither notices a client that also loads a second file, a settings change, or truncation, and some agent tools refuse or replace symlinked files.
- **Rule-copying tools** (for example `ruler`) copy one rules file into several tool locations. ai-ctx does that too, and adds:
  - content-addressed stamps: separate template, body and include hashes, so `check` can say *which* input moved;
  - a completeness guard that refuses to sync a half-edited template (a gap in the rule numbers, a missing principle or heading, an unresolved placeholder);
  - client settings checks as part of "in sync";
  - a delivery route for a client whose rules budget is smaller than the rules.
- **What it does not do.** It does not translate rules between tool dialects, manage per-project rules (the optional estate check only *audits* them), or prove what a model actually received. A file check cannot prove that; see Limitations.

## How it works

```
rules.md  ──render──►  body  ──guard──►  stamp + body  ──►  ~/.claude/CLAUDE.md
(template)  {{NAME}}            refuses               ├──►  ~/.codex/AGENTS.md
notes.md  ──include──┘          incomplete            ├──►  ~/.copilot/copilot-instructions.md
                                                      └──►  Antigravity: guard file, inert source,
                                                             SessionStart hook registration
```

- **Template.** Only the text between the `<!-- ai-ctx:begin -->` and `<!-- ai-ctx:end -->` lines is delivered. Everything outside them (notes for maintainers, a change log) stays in the file. `{{NAME}}` inside a line is replaced by a configured value. A line that is only `{{NAME}}` is replaced by an include file's contents. Substitution is a single pass, so values are delivered literally.
- **Stamp.** Every generated file starts with one line:

  ```
  <!-- ai-ctx tpl:d563529948a0 body:3e1ddc836adc inc:4de55aa15022 gen:20261113T035734Z generated from ... -->
  ```

  `tpl` hashes the template region before substitution, `body` hashes the rest of the file, and `inc` hashes the include files. Each is the first 12 hex digits of a SHA-256. `gen` is the UTC generation time; it honours `SOURCE_DATE_EPOCH`, so output can be made reproducible.
- **Guard.** Before writing, sync checks the rendered body. The numbered rules (`1. `, `2. `, …) must run from 1 with no gap, and there must be at least `min-rules` of them. An optional principles block (`P-01` … `P-nn`) must be complete, each principle once. Required heading lines must be present, and no `{{NAME}}` may be left unresolved. Any failure prints every reason, writes nothing and exits 4.
- **Check.** For each client file, check reports: missing, no stamp, body edited since sync, stamp or body differing from the first client file, and body differing from what the current template renders. It also names a template or include file changed since sync, a configured path that must be absent or present, a settings key not in effect, and Antigravity or estate drift.
- **Design decisions.**
  - Generated content never contains machine-specific test prefixes. With `AI_CTX_ROOT`, the same bytes are produced under a scratch directory as in a real home, which is what makes the test suite meaningful.
  - The configuration is declarative Bash because the tool is a shell tool and `$HOME` should just work. The trade-off: the file is executed, so treat it like a shell script you own.
  - Settings checks are `jq` expressions run over JSONC files, so any key shape can be tested without new code.
  - The text model (region, rendering, guard, stamp) lives in one Python module, `lib/rulebook.py`. The generator, the Antigravity generator and its hook all use it, so the format has one definition.

### Why Antigravity gets a hook

This finding came from tests on the author's machine in October 2026 with the Antigravity CLI 1.4.x, made by inspecting the client's own conversation records:

1. **Global rules file.** A 61,855-byte `GEMINI.md` was cut to 23,344 characters. The CLI's own log said `Global rule truncated from 61855 characters to 23344 characters`, and the model's input ended partway through the rule list.
2. **Rule files.** The vendor documentation describes a per-file cap and a separate aggregate rule budget. Splitting the rules into `always_on` rule files, each under the per-file cap, did not help: the aggregate budget demoted one whole part to a file pointer the model never opened.
3. **One SessionStart message.** The documented SessionStart hook can inject persistent system messages. A single message holding the whole file was cut short by the message renderer, partway through a late rule.
4. **Bounded parts.** Splitting the source at rule and paragraph boundaries into messages below 20,000 bytes worked. Each message carries the source SHA-256, its ordinal and its byte range. The parts reassembled the source byte for byte with every rule present once, in fresh, project and resumed conversations.

So `ai-ctx` writes Antigravity's global file as a short guard. The guard tells the model to stop and report `AI_CTX_RULES_UNAVAILABLE` if the full rules are absent. The full stamped rules go to an inert source file. One SessionStart handler (`lib/agy_context_hook.py`) re-validates that source on every new conversation and injects it in parts. If the source is missing, edited or incomplete, the hook injects the stop diagnostic instead. SessionStart has no documented way to cancel a session, so this persistent instruction is the only fail-closed signal Antigravity offers. `check` also fails on leftover `always_on` rule files, which would compete for the same budget.

To see whether your client truncates, give it a rules file well above the limits and ask for the last line:

```sh
for i in $(seq 1 400); do printf '%d. Sentinel rule %d: %s\n' "$i" "$i" "$(printf 'x%.0s' $(seq 1 120))"; done > big-rules.md
wc -c big-rules.md   # about 60 KB
```

Install it as the client's global rules file, start a new conversation, and ask the model to quote the highest-numbered sentinel rule it can see. Also look for a truncation line in the client's log. Restore your real rules afterwards.

## Install

Requirements:

- Bash 4.4 or later;
- GNU coreutils (`sha256sum`; `date -d @N` for `SOURCE_DATE_EPOCH`);
- Python 3, standard library only (written for 3.9 or later; tested with 3.13.5);
- `jq` for settings checks (tested with 1.7);
- `make` for the install target.

Linux is the tested platform.

```sh
make install                      # PREFIX=/usr/local: /usr/local/lib/ai-ctx and /usr/local/bin/ai-ctx
make install PREFIX="$HOME/.local"  # per-user alternative
```

If you install under another prefix, change the hook command on the `antigravity` line of your configuration to match.

### Try it without touching your real files

`AI_CTX_ROOT` prefixes every configured path, so a scratch directory stands in for your home:

```sh
demo="$(mktemp -d)"
mkdir -p "$demo$HOME/.config/ai-ctx"
cp examples/ai-ctx.conf examples/rules.md examples/notes.md "$demo$HOME/.config/ai-ctx/"
AI_CTX_ROOT="$demo" ./ai-ctx.sh render | head
AI_CTX_ROOT="$demo" ./ai-ctx.sh sync
AI_CTX_ROOT="$demo" ./ai-ctx.sh check     # reports the sample's settings files as missing
find "$demo" -type f
```

### Use it for real

`sync` overwrites every configured client file. Back up the ones you have first.

```sh
mkdir -p ~/.config/ai-ctx
cp examples/ai-ctx.conf examples/rules.md examples/notes.md ~/.config/ai-ctx/
$EDITOR ~/.config/ai-ctx/rules.md ~/.config/ai-ctx/ai-ctx.conf
ai-ctx render | less
ai-ctx sync && ai-ctx check
```

Run `ai-ctx check` wherever you want drift to surface: a shell prompt hook, a systemd timer, or a CI job over a dotfiles repository.

## Configuration reference

The configuration is a Bash file that `ai-ctx.sh` sources. It is looked up in this order: `--config FILE` (or `--config=FILE`), `$AI_CTX_CONFIG`, then `${XDG_CONFIG_HOME:-$HOME/.config}/ai-ctx/ai-ctx.conf`. Every path must be absolute. If a declaration is misspelt, repeated where it may appear once, or any command in the file fails, ai-ctx stops with exit 3 and names the line. `ai-ctx --help` prints the usage line and exits 0.

| Declaration | Meaning |
|---|---|
| `template PATH` | The rules template (required, once). |
| `shim PATH` | A client file that receives the stamped rules (required, one or more). The first one is the reference for "differs from" messages and the Antigravity source. |
| `value NAME TEXT` | `{{NAME}}` inside a line becomes `TEXT`. |
| `include NAME PATH` | A line that is exactly `{{NAME}}` becomes the file's contents; the file's hash goes into the stamp's `inc` field. |
| `guard min-rules N` | At least N numbered rules (default 1). |
| `guard principles PREFIX COUNT` | Lines `PREFIX01 ` … `PREFIXnn ` must each appear exactly once. |
| `guard heading LINE` | The rendered body must contain this exact line (repeatable). |
| `setting FILE 'JQ' 'LABEL'` | `jq -e JQ` must be true for FILE. JSONC comments and trailing commas are accepted. LABEL names it in drift output. None of the three fields may contain a tab. |
| `absent PATH` / `present PATH` | The path must not exist (for example a stray `~/AGENTS.md` a client would also load) / must exist. |
| `antigravity GLOBAL SOURCE HOOKS 'COMMAND'` | Antigravity delivery: GLOBAL becomes the guard, SOURCE the inert full copy, HOOKS gets one SessionStart handler running COMMAND (written as given, plus `--source` and the guard options). HOOKS is read as JSONC and written back as plain JSON with other registrations kept. Competing rule files are looked for in `rules/` beside SOURCE (`lib/agy_context.py --rules-dir` changes that when the module is run directly). |
| `estate PATH` | Run the estate check with this manifest (optional). |

| Environment variable | Default | Effect |
|---|---|---|
| `AI_CTX_ROOT` | empty | Prefix for every configured path and for the default configuration path; generated content is unaffected. |
| `AI_CTX_CONFIG` | see above | Configuration file. |
| `AI_CTX_PYTHON` | `python3` | Interpreter for the `lib/` modules. |
| `AI_CTX_LIB` | `lib/` beside the resolved `ai-ctx.sh` | Module directory. |
| `SOURCE_DATE_EPOCH` | now | Fixed generation time for reproducible output. |

| Exit status | Meaning |
|---|---|
| 0 | In sync (check) or written and read back (sync) |
| 1 | Drift found (check) |
| 2 | Usage error |
| 3 | Configuration or template error (unreadable file, markers missing or repeated) |
| 4 | Sync refused by the guard; nothing written |
| 5 | A write failed, the read-back differed, or the Antigravity delivery was refused (checked before any client file is written) |

## Example

The `examples/` directory holds a complete sample: a neutral eight-rule template with a three-line principles block, an include file and a configuration for three clients plus Antigravity. Output from the test suite's simulated home (`HOME=/u/tester`, recorded on 13 November 2026; paths shortened). The body's title line renders `{{RULES_FILE}}`, whose sample value is under `$HOME`, so a different home gives a different `body` value with the same `tpl` and `inc`:

```
$ ai-ctx sync
ai-ctx SYNC: 3 client files written | tpl:d563529948a0 body:3e1ddc836adc inc:4de55aa15022 gen:20261113T035734Z | antigravity guard, source and hook written
$ ai-ctx check
ai-ctx OK: 3 client files in sync | tpl d563529948a0 | inc 4de55aa15022 | settings 4/4 | antigravity ok | estate ok
$ echo 'x' >> ~/.codex/AGENTS.md; sed -i 's/^8\. Refer/8. Cite/' ~/.config/ai-ctx/rules.md; ai-ctx check
ai-ctx DRIFT: body differs from the current rendering: .../.claude/CLAUDE.md; body edited since sync: .../.codex/AGENTS.md; body differs from the first client file: .../.codex/AGENTS.md; ...; template changed since sync (tpl a82412837f8d, stamp d563529948a0); AI estate DRIFT: ... | settings 4/4
$ sed -i '/^7\. /d' ~/.config/ai-ctx/rules.md; ai-ctx sync; echo $?
ai-ctx: GUARD: sync refused: numbered rules are not contiguous from 1 (1,2,3,4,5,6,8); 7 numbered rules, at least 8 required
4
```

## Estate check (optional)

`lib/estate_check.py` audits the wider instruction estate against a JSON manifest. It discovers every file the common clients load in the configured directories (`AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md`, `CLAUDE.local.md`, `GEMINI.md`, `copilot-instructions.md`, `.cursorrules`, `*.instructions.md`, `*.prompt.md`, and Markdown under `.claude/rules`, `.github/instructions` and similar roots). Without `--root` it also checks every ancestor of the current directory. It then reports:

- any discovered file the manifest has not reviewed;
- a reviewed file whose SHA-256 changed;
- a generated file whose stamp no longer matches;
- forbidden surfaces that exist;
- a configured `scan` or `direct` directory that does not exist, so a misspelt manifest entry cannot make the audit pass on nothing;
- cited paths and Markdown links that no longer resolve;
- Claude Code memory folders whose `MEMORY.md` index misses a body or points at a missing one;
- any file it cannot read or decode as UTF-8, named in the drift line rather than raised.

Inside an instruction root, discovery is complete or it fails: a symlink, an unreadable entry, a `.git` directory or the depth and entry limits are reported, never skipped. A malformed manifest (wrong shape for any key) is reported as `AI estate ERROR` with the key named.

| Manifest key | Meaning |
|---|---|
| `version` | `1` |
| `allowed` | `{path: {"role": "reviewed", "sha256": …, "reason": …}}`; role `generated` verifies an ai-ctx stamp, role `managed` only requires a regular file |
| `scan` | `[[directory, depth], …]` walked for instruction files |
| `skipDirectories` | Directory names a `scan` walk does not enter; default `.git`, `node_modules`, `workspaceStorage`, `session-state`, `sessions`, `conversations`, `cache`, `dist`, `build`, `.next` |
| `direct` | Directories checked without descending (client homes) |
| `forbidden` | Paths that must not exist |
| `citationSources` | Files whose absolute paths and Markdown links must resolve; `inertCitationSources` and `pathExceptions` (`{path: reason}`) exempt entries |
| `inertPatterns` | Globs for vendored reference copies: tolerated, unless a client is started inside one |
| `foreignMarkers` | Strings that must not appear in a reviewed file (for example your generated rules' title line) |
| `claudeImportsAgents` | When true, a reviewed `CLAUDE.md` must be exactly `@AGENTS.md` beside an existing `AGENTS.md` |
| `memoryRoots` | Directories holding Claude Code project buckets (`<bucket>/memory/MEMORY.md`) |
| `requiredEnvironment` | `[{"file", "name", "value"}]`: exactly one `export NAME=value` in that shell file |

`estate_check.py --manifest FILE [--root PREFIX] register PATH --reason TEXT` records a reviewed file with its current hash. Any file discovery would find can be registered, including Markdown under an instruction root; with `--root`, the stored path is the logical one without the prefix. `tests/fixtures/estate.json` is a working example.

## Tests

```sh
make test        # or: tests/run-tests.sh
make lint        # shellcheck and a Python byte-compile pass
```

`tests/run-tests.sh` first runs the Python unit tests (`tests/test_*.py`):

- JSONC parsing, including comment markers inside strings, escaped quotes, nested trailing commas, an unterminated comment and error positions after a multi-line comment;
- rendering, the guard, stamps, the order-independent include hash, the CRLF hint and the usage exit code;
- Antigravity partitioning, byte-exact reassembly, fail-closed paths, a commented `hooks.json` and `--rules-dir`;
- estate discovery, manifest shape validation, missing and unreadable inputs, `skipDirectories`, `inertPatterns`, `requiredEnvironment` and `register`.

It then runs end-to-end cases against a simulated home. Each case gets a fresh `AI_CTX_ROOT` inside one `mktemp` work directory (left in place for inspection) with `HOME=/u/tester`, so nothing outside the work directory is touched:

- sync writes byte-identical stamped files and check passes;
- editing a client file, a stamp, the template or an include makes check exit 1 and name the drift;
- an edit outside the markers is not drift;
- reverted, missing and unparseable settings are each named;
- Antigravity guard, registration and rule-budget drift are each named, the hook parts reassemble the source byte for byte, and an edited source triggers the stop diagnostic;
- a competing rule file makes sync refuse with exit 5 before any client file is written, and a `hooks.json` with comments is accepted with other registrations kept;
- seven kinds of incomplete template make sync refuse with exit 4 and leave the client files untouched;
- configuration and usage errors exit 3 and 2, `--help` exits 0, `--config=FILE`, `present`, a trailing slash on `AI_CTX_ROOT`, and `AI_CTX_PYTHON`/`AI_CTX_LIB` each behave as documented;
- the estate check catches unreviewed, changed, broken-link, unindexed-memory, non-UTF-8, misspelt-directory, foreign-marker and environment cases, registers a discovered rule file through the CLI, and is optional;
- the `make install` layout runs.

Recorded result for this release candidate (14 November 2026, Debian 13, Bash 5.2.37, Python 3.13.5, jq 1.7, run from a fresh copy of the package): `tests/run-tests.sh`, 50 unit tests and 77 end-to-end checks, 127 passed, 0 failed, exit 0; `make lint`, exit 0.

## Limitations

- `check` proves files and settings, not what a model received. The Antigravity results above were established by inspecting the client's own conversation records on the author's machine. That procedure is not part of this package.
- The Antigravity details are observations of CLI 1.4.x on Linux, not a documented contract: the hook payload, the `injectSteps` output, `~/.gemini/config/hooks.json` and the 20,000-byte message bound. A client update can change them. The stop diagnostic is an instruction to the model, not enforcement.
- `agy_context.py` refuses output paths that pass through a symlink. If `~/.gemini` is a symlink, configure the real directory.
- The configuration file is executed as Bash with your privileges.
- `sync` checks every refusal it can know in advance (the guard, and the Antigravity locations and hooks file) before the first write, and each client file is written beside its target and renamed into place. It still writes the files one after another: if a write fails partway, earlier files are already replaced; `check` reports the mismatch.
- The guard requires numbering contiguous from 1 across the whole region, so the delivered text cannot contain a second numbered list.
- Without `jq`, every configured settings check is reported as drift rather than silently skipped.
- Only Linux with GNU coreutils is tested. The original setup also had a separate Windows (PowerShell) twin, which is not included.
- Under `AI_CTX_ROOT` the estate check does not scan the ancestors of the current directory, because they are real paths.

## Maintenance status

The original tool generates the instruction files read by every AI session on the author's workstation and is in daily use there. This package is a standalone extraction of it made in November 2026, with the machine-specific paths moved into configuration, a neutral sample rules file and a new test suite. It is maintained as the author uses it: issues are read, and no release cadence or support commitment is promised.

## Authorship and AI role

Specified, designed and directed by Craig Harris, who also sets and amends the rules it delivers. The code was written by AI coding agents working under his direction and review, with recorded task files, owner decisions and gated tests:

- the original generator and checker by Claude Fable 5.1;
- the Antigravity generator, its SessionStart hook and the estate checker by Codex (October 2026), including the delivery experiments summarised above;
- later revisions by Claude Opus 5.5 and Codex.

This public extraction, with its configuration layer, shared `rulebook` and `jsonc` modules, test suite and README, was produced by Claude Opus 5.5 under the same direction and checked by the test run recorded above.

## Licence

MIT; see `LICENSE`. There are no third-party components: the package uses the Python standard library, Bash, GNU coreutils and `jq` as an external tool, and vendors nothing.
