import io
import subprocess
import unittest
from unittest import mock

import patch_duplicates


REQUIRES_VERBATIM = unittest.skipUnless(
    patch_duplicates.git_supports_verbatim(),
    "requires Git 2.39+ (`git patch-id --verbatim`)",
)


PATCH_A = """diff --git a/src/value.rs b/src/value.rs
index 1111111..2222222 100644
--- a/src/value.rs
+++ b/src/value.rs
@@ -10,2 +10,2 @@
-old_value()
+new_value()
 keep()
"""

PATCH_A_MOVED = """diff --git a/src/value.rs b/src/value.rs
index aaaaaaa..bbbbbbb 100644
--- a/src/value.rs
+++ b/src/value.rs
@@ -90,2 +90,2 @@
-old_value()
+new_value()
 keep()
"""

PATCH_OTHER = """diff --git a/src/other.rs b/src/other.rs
index 1111111..2222222 100644
--- a/src/other.rs
+++ b/src/other.rs
@@ -10,2 +10,2 @@
-old_value()
+different_value()
 keep()
"""


@REQUIRES_VERBATIM
class PatchIdTests(unittest.TestCase):
    def test_empty_diff_has_no_patch_id(self):
        self.assertIsNone(patch_duplicates.verbatim_patch_id(""))

    def test_verbatim_patch_id_ignores_hunk_line_offsets(self):
        self.assertEqual(
            patch_duplicates.verbatim_patch_id(PATCH_A),
            patch_duplicates.verbatim_patch_id(PATCH_A_MOVED),
        )

    def test_whitespace_changes_are_not_collapsed(self):
        whitespace = PATCH_A.replace("-old_value()", "- old_value()").replace("+new_value()", "+ new_value()")
        self.assertNotEqual(patch_duplicates.verbatim_patch_id(PATCH_A), patch_duplicates.verbatim_patch_id(whitespace))

    def test_different_file_or_change_has_a_different_patch_id(self):
        self.assertNotEqual(
            patch_duplicates.verbatim_patch_id(PATCH_A),
            patch_duplicates.verbatim_patch_id(PATCH_OTHER),
        )

    def test_line_endings_match_git_verbatim_byte_for_byte(self):
        lf = PATCH_A
        crlf = PATCH_A.replace("+new_value()\n", "+new_value()\r\n")
        bare_cr = PATCH_A.replace("+new_value()\n", "+new_value()\r")
        patches = (
            lf,
            crlf,
            bare_cr,
            lf.encode("utf-8"),
            crlf.encode("utf-8"),
            bare_cr.encode("utf-8"),
        )
        expected_ids = {}
        cases = zip(
            ("LF", "CRLF", "bare CR", "LF bytes", "CRLF bytes", "bare CR bytes"),
            patches,
        )
        for name, patch in cases:
            raw = patch if isinstance(patch, bytes) else patch.encode("utf-8")
            direct = subprocess.run(
                ["git", "patch-id", "--verbatim"],
                input=raw,
                capture_output=True,
                check=True,
            )
            expected = direct.stdout.split()[0].decode("ascii")
            expected_ids[name] = expected
            self.assertEqual(patch_duplicates.verbatim_patch_id(patch), expected)

        self.assertNotEqual(expected_ids["LF"], expected_ids["CRLF"])
        self.assertNotEqual(expected_ids["LF"], expected_ids["bare CR"])


class DiffBytesTests(unittest.TestCase):
    def test_fetch_diff_returns_gh_output_without_text_normalization(self):
        expected = b"diff --git a/file b/file\r\n+value\r\n"
        completed = subprocess.CompletedProcess(
            args=["gh", "pr", "diff", "10"],
            returncode=0,
            stdout=expected,
            stderr=b"",
        )
        with mock.patch("patch_duplicates.subprocess.run", return_value=completed) as run:
            self.assertEqual(patch_duplicates.fetch_diff("owner/repo", 10), expected)
        self.assertNotIn("text", run.call_args.kwargs)


@REQUIRES_VERBATIM
class CompareTests(unittest.TestCase):
    def test_groups_matching_patch_id_candidates(self):
        result = patch_duplicates.compare_diffs({
            10: PATCH_A,
            11: PATCH_A_MOVED,
            12: PATCH_OTHER,
            13: "",
        })
        self.assertEqual(result["matches"], [[10, 11]])
        self.assertEqual(
            result["pull_requests"],
            [
                {"number": 10, "patch_id": patch_duplicates.verbatim_patch_id(PATCH_A)},
                {"number": 11, "patch_id": patch_duplicates.verbatim_patch_id(PATCH_A_MOVED)},
                {"number": 12, "patch_id": patch_duplicates.verbatim_patch_id(PATCH_OTHER)},
                {"number": 13, "patch_id": None},
            ],
        )

    def test_report_warns_that_patch_ids_are_not_semantic_proof(self):
        report = patch_duplicates.render_report(patch_duplicates.compare_diffs({10: PATCH_A, 11: PATCH_A_MOVED}))
        self.assertIn("do not prove semantic equivalence", report)
        self.assertIn("does not detect partial overlap", report)
        self.assertIn("#10, #11", report)


@REQUIRES_VERBATIM
class MainTests(unittest.TestCase):
    def test_main_returns_three_when_matching_prs_are_found(self):
        with mock.patch.object(patch_duplicates, "fetch_diff", side_effect=[PATCH_A, PATCH_A_MOVED]):
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(patch_duplicates.main(["--pr", "10", "11"]), 3)

    def test_main_returns_zero_when_no_matching_prs_are_found(self):
        with mock.patch.object(patch_duplicates, "fetch_diff", side_effect=[PATCH_A, PATCH_OTHER]):
            with mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(patch_duplicates.main(["--pr", "10", "11"]), 0)


class CompatibilityTests(unittest.TestCase):
    def test_main_reports_old_git_before_fetching_prs(self):
        stderr = io.StringIO()
        with mock.patch.object(patch_duplicates, "git_supports_verbatim", return_value=False):
            with mock.patch.object(patch_duplicates, "fetch_diff") as fetch_diff:
                with mock.patch("sys.stderr", stderr):
                    self.assertEqual(patch_duplicates.main(["--pr", "10", "11"]), 1)
        fetch_diff.assert_not_called()
        self.assertIn("Git 2.39 or newer", stderr.getvalue())

    def test_main_reports_missing_git_executable_without_calling_it_old_git(self):
        stderr = io.StringIO()
        with mock.patch("patch_duplicates.subprocess.run", side_effect=FileNotFoundError("git")):
            with mock.patch("sys.stderr", stderr):
                self.assertEqual(patch_duplicates.main(["--pr", "10", "11"]), 1)
        self.assertIn("git executable not found", stderr.getvalue())
        self.assertNotIn("Git 2.39 or newer is required", stderr.getvalue())

    def test_main_reports_missing_gh_executable_without_a_traceback(self):
        stderr = io.StringIO()
        with mock.patch.object(patch_duplicates, "git_supports_verbatim", return_value=True):
            with mock.patch("patch_duplicates.subprocess.run", side_effect=FileNotFoundError("gh")):
                with mock.patch("sys.stderr", stderr):
                    self.assertEqual(patch_duplicates.main(["--pr", "10", "11"]), 1)
        self.assertIn("GitHub CLI executable 'gh' not found", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
