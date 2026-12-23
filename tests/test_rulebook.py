import unittest

import _path  # noqa: F401
import rulebook as rb

TEMPLATE = """preamble {{NOT_DELIVERED}}
<!-- ai-ctx:begin -->
# Rules for {{TEAM}}
P-01 One.
P-02 Two.
1. First {{TEAM}} rule.
2. Second rule.
{{NOTES}}
<!-- ai-ctx:end -->
after
"""


class RegionTest(unittest.TestCase):
    def test_region_is_text_between_markers(self):
        self.assertEqual(rb.region(TEMPLATE).splitlines()[0], "# Rules for {{TEAM}}")
        self.assertTrue(rb.region(TEMPLATE).endswith("{{NOTES}}\n"))

    def test_markers_must_be_single_and_ordered(self):
        for bad in ("no markers", TEMPLATE + "<!-- ai-ctx:begin -->\n",
                    "<!-- ai-ctx:end -->\n<!-- ai-ctx:begin -->\n"):
            with self.assertRaises(rb.TemplateError):
                rb.region(bad)

    def test_crlf_template_names_the_cause(self):
        with self.assertRaisesRegex(rb.TemplateError, "CRLF line endings"):
            rb.region(TEMPLATE.replace("\n", "\r\n"))


class RenderTest(unittest.TestCase):
    def test_values_and_includes(self):
        body = rb.render(rb.region(TEMPLATE), {"TEAM": "Ops"}, {"NOTES": "## Notes\nnote\n\n"})
        self.assertIn("# Rules for Ops\n", body)
        self.assertIn("1. First Ops rule.\n", body)
        self.assertTrue(body.endswith("## Notes\nnote\n"))

    def test_single_pass_substitution(self):
        body = rb.render("{{A}} {{B}}\n", {"A": "{{B}}", "B": "b"}, {})
        self.assertEqual(body, "{{B}} b\n")

    def test_backslashes_delivered_literally(self):
        self.assertEqual(rb.render("{{P}}\n", {"P": r"C:\new\table"}, {}), "C:\\new\\table\n")

    def test_include_hash(self):
        self.assertEqual(rb.include_hash({}), "none")
        self.assertNotEqual(rb.include_hash({"A": "x"}), rb.include_hash({"A": "y"}))

    def test_include_hash_ignores_declaration_order(self):
        self.assertEqual(rb.include_hash({"A": "x", "B": "y"}), rb.include_hash({"B": "y", "A": "x"}))


class GuardTest(unittest.TestCase):
    guard = rb.Guard(min_rules=2, principle_prefix="P-", principle_count=2, headings=["# Rules for Ops"])
    good = "# Rules for Ops\nP-01 a\nP-02 b\n1. x\n2. y\n"

    def test_complete_body_passes(self):
        self.assertEqual(self.guard.reasons(self.good), [])

    def test_every_failure_is_reported(self):
        reasons = rb.Guard(3, "P-", 3, ["# Missing"]).reasons("P-01 a\n1. x\n3. y\n{{GONE}}\n")
        text = "; ".join(reasons)
        for expected in ("unresolved placeholder {{GONE}}", "required line missing", "not contiguous",
                         "2 numbered rules, at least 3", "principles block incomplete: 1 of 3"):
            self.assertIn(expected, text)

    def test_unexpected_principle(self):
        self.assertIn("unexpected P-03", "; ".join(self.guard.reasons(self.good + "P-03 c\n")))

    def test_as_args_round_trip(self):
        import argparse
        parser = argparse.ArgumentParser()
        rb.add_guard_args(parser)
        self.assertEqual(rb.guard_from_args(parser.parse_args(self.guard.as_args())), self.guard)


class StampTest(unittest.TestCase):
    def test_round_trip_and_verification(self):
        body = "1. rule\n"
        line = rb.stamp_line(rb.Stamp("a" * 12, rb.hash12(body.encode()), "none", "20260101T000000Z"), "/t.md")
        stamp, got = rb.verify_generated((line + "\n" + body).encode())
        self.assertEqual((stamp.inc, got), ("none", body.encode()))
        with self.assertRaisesRegex(rb.StampError, "does not match"):
            rb.verify_generated((line + "\n" + body + "x\n").encode())
        with self.assertRaisesRegex(rb.StampError, "no ai-ctx stamp"):
            rb.verify_generated(body.encode())


class CliTest(unittest.TestCase):
    def test_build_refusal_exit_code(self):
        import contextlib
        import io
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as handle:
            handle.write(TEMPLATE)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = rb.main(["build", handle.name, "--set", "TEAM=Ops", "--min-rules", "5",
                            "--gen", "20260101T000000Z", "--label", "/t.md"])
        self.assertEqual(code, rb.EXIT_GUARD)
        self.assertIn("GUARD: sync refused", err.getvalue())
        self.assertIn("unresolved placeholder {{NOTES}}", err.getvalue())

    def test_malformed_arguments_exit_with_the_usage_code(self):
        import contextlib
        import io
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as handle:
            handle.write(TEMPLATE)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = rb.main(["render", handle.name, "--set", "lower=case"])
        self.assertEqual(code, rb.EXIT_USAGE)
        self.assertIn("USAGE: --set expects NAME=VALUE", err.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = rb.main(["inspect", handle.name + ".absent"])
        self.assertEqual(code, rb.EXIT_STAMP)
        self.assertRegex(err.getvalue(), r"^ai-ctx: STAMP: \S+\.absent: ")


if __name__ == "__main__":
    unittest.main()
