import json
import tempfile
import unittest
from pathlib import Path

import _path  # noqa: F401
import estate_check as ec


class EstateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "proj/.claude/rules").mkdir(parents=True)
        (self.root / "proj/AGENTS.md").write_text("Run tests.\n")
        self.manifest = {"version": 1, "scan": [["/proj", 1]], "allowed": {
            "/proj/AGENTS.md": {"role": "reviewed", "sha256": ec.sha(self.root / "proj/AGENTS.md"), "reason": "t"}}}

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self):
        return ec.check(self.manifest, str(self.root), self.root)

    def test_clean_estate(self):
        result = self.run_check()
        self.assertEqual(result["failures"], [])
        self.assertEqual(result["checkedInstructions"], 1)

    def test_rule_file_in_instruction_root_must_be_reviewed(self):
        (self.root / "proj/.claude/rules/style.md").write_text("Use tabs.\n")
        self.assertIn("unreviewed instruction", "; ".join(self.run_check()["failures"]))

    def test_symlink_and_vcs_directory_fail_instead_of_being_skipped(self):
        (self.root / "elsewhere").mkdir()
        (self.root / "proj/.claude/rules/linked").symlink_to(self.root / "elsewhere")
        (self.root / "proj/.claude/rules/.git").mkdir()
        joined = "; ".join(self.run_check()["failures"])
        self.assertIn("symlink instruction tree entry", joined)
        self.assertIn("instruction scan refused directory", joined)

    def test_forbidden_and_missing(self):
        self.manifest["forbidden"] = ["/proj/AGENTS.md"]
        self.manifest["allowed"]["/proj/CLAUDE.md"] = {"role": "managed", "reason": "t"}
        joined = "; ".join(self.run_check()["failures"])
        self.assertIn("forbidden instruction surface /proj/AGENTS.md", joined)
        self.assertIn("missing reviewed instruction /proj/CLAUDE.md", joined)

    def test_generated_role_verifies_stamp(self):
        (self.root / "proj/CLAUDE.md").write_text("not generated\n")
        self.manifest["allowed"]["/proj/CLAUDE.md"] = {"role": "generated", "reason": "t"}
        self.assertIn("edited or unstamped generated instruction", "; ".join(self.run_check()["failures"]))

    def test_required_environment_export(self):
        (self.root / "profile.sh").write_text("export TOOL_NO_UPDATE=1\n")
        self.manifest["requiredEnvironment"] = [{"file": "/profile.sh", "name": "TOOL_NO_UPDATE", "value": "true"}]
        self.assertIn("environment export differs", "; ".join(self.run_check()["failures"]))

    def test_required_environment_positive(self):
        (self.root / "profile.sh").write_text("# shell profile\nexport TOOL_NO_UPDATE=true\n")
        self.manifest["requiredEnvironment"] = [{"file": "/profile.sh", "name": "TOOL_NO_UPDATE", "value": "true"}]
        self.assertEqual(self.run_check()["failures"], [])

    def test_unreadable_files_are_named_not_raised(self):
        (self.root / "proj/AGENTS.md").write_bytes(b"Run tests \xff\xfe\n")
        self.manifest["allowed"]["/proj/AGENTS.md"]["sha256"] = ec.sha(self.root / "proj/AGENTS.md")
        self.manifest["citationSources"] = ["/proj/AGENTS.md"]
        (self.root / "proj/.claude/projects/demo/memory").mkdir(parents=True)
        (self.root / "proj/.claude/projects/demo/memory/MEMORY.md").write_bytes(b"\xff")
        self.manifest["memoryRoots"] = ["/proj/.claude/projects"]
        joined = "; ".join(self.run_check()["failures"])
        self.assertIn("reviewed instruction is not UTF-8 /proj/AGENTS.md", joined)
        self.assertIn("citation source is not UTF-8", joined)
        self.assertIn("memory index is not UTF-8", joined)
        self.assertNotIn("Traceback", joined)

    def test_missing_scan_or_direct_directory_is_a_finding(self):
        self.manifest["scan"] = [["/projz", 1]]
        self.manifest["direct"] = ["/proj", "/home-that-is-not-there"]
        (self.root / "afile").write_text("x\n")
        self.manifest["direct"].append("/afile")
        joined = "; ".join(self.run_check()["failures"])
        self.assertIn("scan directory missing /projz", joined)
        self.assertIn("direct directory missing /home-that-is-not-there", joined)
        self.assertIn("direct directory is not a directory /afile", joined)
        self.assertNotIn("missing /proj;", joined + ";")

    def test_skip_directories_from_manifest(self):
        (self.root / "proj/build").mkdir()
        (self.root / "proj/build/AGENTS.md").write_text("built\n")
        self.assertEqual(self.run_check()["failures"], [])  # default list skips build/
        self.manifest["skipDirectories"] = [".git"]
        self.assertIn("unreviewed instruction", "; ".join(self.run_check()["failures"]))

    def test_inert_patterns_apply_without_root(self):
        self.manifest["inertPatterns"] = ["*/vendor/*"]
        self.manifest["scan"] = [[str(self.root / "proj"), 1]]
        self.manifest["allowed"] = {str(self.root / "proj/AGENTS.md"): self.manifest["allowed"]["/proj/AGENTS.md"]}
        (self.root / "proj/vendor").mkdir()
        (self.root / "proj/vendor/CLAUDE.md").write_text("vendored\n")
        outside = ec.check(self.manifest, "", self.root / "proj")
        self.assertEqual(outside["inertSurfaces"], [str(self.root / "proj/vendor/CLAUDE.md")])
        inside = ec.check(self.manifest, "", self.root / "proj/vendor")
        self.assertIn("inert instruction is active in the current directory", "; ".join(inside["failures"]))

    def test_manifest_validation(self):
        path = self.root / "m.json"
        path.write_text(json.dumps({"version": 1, "allowed": {"/x/AGENTS.md": {"role": "reviewed"}}}))
        with self.assertRaisesRegex(ec.ManifestError, "needs its sha256"):
            ec.load_manifest(path)
        path.write_text("{")
        with self.assertRaisesRegex(ec.ManifestError, "not JSON"):
            ec.load_manifest(path)
        for bad, reason in (({"version": 1, "allowed": {"/x": "bad"}}, "must be an object"),
                            ({"version": 1, "allowed": {}, "scan": ["/x"]}, "directory, depth"),
                            ({"version": 1, "allowed": {}, "scan": [["/x", "2"]]}, "directory, depth"),
                            ({"version": 1, "allowed": {}, "direct": "/x"}, "list of strings"),
                            ({"version": 1, "allowed": {}, "requiredEnvironment": [{"file": "/p"}]}, "string file, name and value"),
                            ({"version": 1, "allowed": {}, "pathExceptions": []}, "must be an object")):
            path.write_text(json.dumps(bad))
            with self.assertRaisesRegex(ec.ManifestError, reason):
                ec.load_manifest(path)

    def test_register_records_hash_and_refuses_foreign_rules(self):
        path = self.root / "m.json"
        path.write_text(json.dumps(self.manifest))
        target = self.root / "proj/GEMINI.md"
        target.write_text("Project notes.\n")
        ec.register(path, json.loads(path.read_text()), str(target), "reviewed by hand")
        saved = json.loads(path.read_text())
        self.assertEqual(saved["allowed"][str(target)]["sha256"], ec.sha(target))
        target.write_text("# Team AI rules\n")
        with self.assertRaisesRegex(ec.ManifestError, "foreign rules marker"):
            ec.register(path, {"version": 1, "allowed": {}, "foreignMarkers": ["# Team AI rules"]}, str(target), "x")

    def test_register_accepts_what_discovery_finds_and_strips_root(self):
        path = self.root / "m.json"
        path.write_text(json.dumps(self.manifest))
        rule = self.root / "proj/.claude/rules/style.md"
        rule.write_text("Use tabs.\n")
        self.assertIn("unreviewed instruction", "; ".join(self.run_check()["failures"]))
        logical = ec.register(path, json.loads(path.read_text()), str(rule), "team style", root=str(self.root))
        self.assertEqual(logical, "/proj/.claude/rules/style.md")
        self.manifest = json.loads(path.read_text())
        self.assertEqual(self.run_check()["failures"], [])
        # A logical path is read through the root as well.
        self.assertEqual(ec.register(path, self.manifest, "/proj/.claude/rules/style.md", "again", root=str(self.root)), logical)
        (self.root / "proj/notes.md").write_text("not an instruction file\n")
        with self.assertRaisesRegex(ec.ManifestError, "discovery would find"):
            ec.register(path, self.manifest, str(self.root / "proj/notes.md"), "x")


if __name__ == "__main__":
    unittest.main()
