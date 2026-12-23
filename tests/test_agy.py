import contextlib
import io
import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import _path  # noqa: F401
import agy_context
import agy_context_hook as hook
import rulebook as rb


def stamped(body: str) -> bytes:
    line = rb.stamp_line(rb.Stamp("0" * 12, rb.hash12(body.encode()), "none", "20260101T000000Z"), "/t.md")
    return (line + "\n" + body).encode()


BODY = "# Rules\n\n" + "".join(f"{i}. Rule {i} — ünïcödé text {'x' * 40}\n" for i in range(1, 41))


class PartitionTest(unittest.TestCase):
    def test_parts_reassemble_exactly_and_stay_bounded(self):
        source = stamped(BODY)
        steps = hook.steps(source, 300)
        self.assertGreater(len(steps), 5)
        parts = [s["systemMessage"]["systemMessage"].split("\n", 1) for s in steps]
        self.assertEqual(b"".join(p[1].encode() for p in parts), source)
        offset = 0
        for index, (header, part) in enumerate(parts, 1):
            size = len(part.encode())
            self.assertLessEqual(size, 300)
            self.assertIn(f"part:{index:02d}/{len(parts):02d}", header)
            self.assertIn(f"range:{offset}:{offset + size}", header)
            offset += size

    def test_parts_split_only_at_rule_or_paragraph_boundaries(self):
        for step in hook.steps(stamped(BODY), 300)[1:]:
            part = step["systemMessage"]["systemMessage"].split("\n", 1)[1]
            self.assertRegex(part, r"^[0-9]+\. ")

    def test_oversized_paragraph_is_an_error(self):
        with self.assertRaisesRegex(hook.HookError, "above the 100-byte part size"):
            hook.partition(stamped("1. " + "y" * 200 + "\n"), 100)


class HookMainTest(unittest.TestCase):
    def run_hook(self, source: Path, payload: str, *extra: str) -> tuple[dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                unittest.mock.patch("sys.stdin", io.StringIO(payload)):
            hook.main(["--source", str(source), *extra])
        return json.loads(out.getvalue()), err.getvalue()

    def test_valid_source_injected_and_invalid_sources_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.md"
            src.write_bytes(stamped(BODY))
            result, _ = self.run_hook(src, '{"conversationId": "c1"}', "--min-rules", "40")
            self.assertEqual(len(result["injectSteps"]), 1)
            for payload, extra, reason in (('{}', (), "conversationId"),
                                           ('{"conversationId": "c1"}', ("--min-rules", "41"), "GuardError")):
                result, err = self.run_hook(src, payload, *extra)
                self.assertIn("AI_CTX_RULES_UNAVAILABLE", result["injectSteps"][0]["systemMessage"]["systemMessage"])
                self.assertIn(reason, err)
            result, err = self.run_hook(Path(tmp) / "absent.md", '{"conversationId": "c1"}')
            self.assertIn("AI_CTX_RULES_UNAVAILABLE", json.dumps(result))


class GeneratorTest(unittest.TestCase):
    def run_agy(self, action: str, tmp: Path, *extra: str) -> tuple[int, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = agy_context.main([action, "--source", str(tmp / "AGENTS.md"),
                                     "--global-file", str(tmp / "agy/GEMINI.md"),
                                     "--source-file", str(tmp / "agy/config/source.md"),
                                     "--hooks-file", str(tmp / "agy/config/hooks.json"),
                                     "--hook-command", "python3 /usr/local/lib/ai-ctx/lib/agy_context_hook.py", *extra])
        return code, json.loads(out.getvalue())

    def test_plan_sync_check_and_preserve_other_hooks(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "AGENTS.md").write_bytes(stamped(BODY))
            (tmp / "agy/config").mkdir(parents=True)
            (tmp / "agy/config/hooks.json").write_text('{"other": {"SessionStart": [{"command": "x"}]}}')
            code, plan = self.run_agy("plan", tmp)
            self.assertEqual((code, plan["accepted"]), (0, True))
            self.assertFalse((tmp / "agy/GEMINI.md").exists())
            code, result = self.run_agy("check", tmp)
            self.assertEqual(code, 1)
            code, result = self.run_agy("sync", tmp)
            self.assertEqual((code, result["errors"]), (0, []))
            hooks = json.loads((tmp / "agy/config/hooks.json").read_text())
            self.assertIn("other", hooks)
            self.assertIn("--source " + str(tmp / "agy/config/source.md"), hooks["ai-ctx"]["SessionStart"][0]["command"])
            self.assertEqual((tmp / "agy/config/source.md").read_bytes(), stamped(BODY))
            self.assertNotIn(b"Rule 1 ", (tmp / "agy/GEMINI.md").read_bytes())
            self.assertEqual(self.run_agy("check", tmp)[0], 0)

    def test_duplicate_handler_and_symlink_refused(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "AGENTS.md").write_bytes(stamped(BODY))
            (tmp / "real").mkdir()
            (tmp / "agy").symlink_to(tmp / "real")
            (tmp / "real/config").mkdir()
            (tmp / "real/config/hooks.json").write_text(
                '{"old": {"SessionStart": [{"command": "python3 agy_context_hook.py"}]}}')
            code, result = self.run_agy("sync", tmp)
            self.assertEqual(code, 1)
            joined = "; ".join(result["errors"])
            self.assertIn("output path goes through a symlink", joined)
            self.assertIn("second SessionStart handler", joined)
            self.assertFalse((tmp / "real/GEMINI.md").exists())

    def test_hooks_file_with_comments_is_accepted(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "AGENTS.md").write_bytes(stamped(BODY))
            (tmp / "agy/config").mkdir(parents=True)
            (tmp / "agy/config/hooks.json").write_text('{\n  // kept by the editor\n  "other": {"SessionStart": [],},\n}\n')
            code, plan = self.run_agy("plan", tmp)
            self.assertEqual((code, plan["accepted"], plan["errors"]), (0, True, []))
            self.assertEqual(self.run_agy("sync", tmp)[0], 0)
            self.assertIn("other", json.loads((tmp / "agy/config/hooks.json").read_text()))

    def test_rules_dir_option_and_unavailable_token_shared(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            (tmp / "AGENTS.md").write_bytes(stamped(BODY))
            (tmp / "elsewhere/rules").mkdir(parents=True)
            (tmp / "elsewhere/rules/old.md").write_text("---\ntrigger: always_on\n---\n")
            self.assertEqual(self.run_agy("plan", tmp)[0], 0)
            code, plan = self.run_agy("plan", tmp, "--rules-dir", str(tmp / "elsewhere/rules"))
            self.assertEqual(code, 1)
            self.assertIn("always_on rule file competes", "; ".join(plan["errors"]))
        self.assertTrue(hook.UNAVAILABLE.startswith(rb.UNAVAILABLE_TOKEN + ":"))
        guard = agy_context.generate(stamped(BODY), Path("/g"), Path("/s"), rb.Guard())["files"][0]["data"]
        self.assertIn(rb.UNAVAILABLE_TOKEN.encode(), guard)

    def test_incomplete_source_rejected(self):
        with self.assertRaisesRegex(agy_context.AgyError, "at least 41 required"):
            agy_context.generate(stamped(BODY), Path("/g"), Path("/s"), rb.Guard(min_rules=41))


if __name__ == "__main__":
    unittest.main()
