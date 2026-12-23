import unittest

import _path  # noqa: F401
import jsonc


class JsoncTest(unittest.TestCase):
    def test_plain_json_unchanged(self):
        self.assertEqual(jsonc.loads('{"a": [1, 2], "b": null}'), {"a": [1, 2], "b": None})

    def test_line_and_block_comments(self):
        text = '{\n  // line\n  "a": 1, /* block\n spanning */ "b": 2\n}'
        self.assertEqual(jsonc.loads(text), {"a": 1, "b": 2})

    def test_comment_markers_inside_strings_are_kept(self):
        text = '{"url": "https://example.com/a", "glob": "/* not a comment */", "x": "a // b"}'
        self.assertEqual(jsonc.loads(text)["glob"], "/* not a comment */")
        self.assertEqual(jsonc.loads(text)["x"], "a // b")

    def test_escaped_quote_does_not_end_string(self):
        self.assertEqual(jsonc.loads(r'{"a": "say \"// hi\"", "b": 1}'), {"a": 'say "// hi"', "b": 1})

    def test_trailing_commas_removed_at_every_depth(self):
        self.assertEqual(jsonc.loads('{"a": [1, 2,], "b": {"c": 3,},}'), {"a": [1, 2], "b": {"c": 3}})

    def test_trailing_comma_hidden_behind_comment(self):
        self.assertEqual(jsonc.loads('{"a": 1, // last\n}'), {"a": 1})

    def test_comma_inside_string_kept(self):
        self.assertEqual(jsonc.loads('{"a": "x,}"}'), {"a": "x,}"})

    def test_block_comment_does_not_fuse_tokens(self):
        with self.assertRaises(jsonc.JsoncError):
            jsonc.loads('[1/* */2]')

    def test_unterminated_block_comment_is_an_error(self):
        with self.assertRaisesRegex(jsonc.JsoncError, "unterminated block comment"):
            jsonc.loads('{"a": 1} /* open')

    def test_invalid_json_reports_position(self):
        with self.assertRaisesRegex(jsonc.JsoncError, "line 1 column"):
            jsonc.loads('{"a": }')

    def test_position_stays_true_after_a_multiline_comment(self):
        with self.assertRaisesRegex(jsonc.JsoncError, "line 5 column 8"):
            jsonc.loads('{\n  /* one\n     two\n     three */\n  "a": }')

    def test_missing_file(self):
        with self.assertRaisesRegex(jsonc.JsoncError, "cannot read"):
            jsonc.load_path("/nonexistent/settings.json")


if __name__ == "__main__":
    unittest.main()
