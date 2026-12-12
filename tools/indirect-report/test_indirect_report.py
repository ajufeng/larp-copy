from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from indirect_report import collect_records, decode_one, parse_bytes_file


SAME_CAPTURE = """draw bytes (LARP_DUMP_DRAW_BYTES): draws and views recorded
op 121 stage f22a76fcb967ee59
  indirect arguments 0x1234 12 bytes (kind 2, 1 record(s) of 12 bytes, as the execution reads them) host upload: same
    both 00000002 00000003 00000004
"""


DIFF_CAPTURE = """op 121 stage f22a76fcb967ee59
  indirect arguments 0x1234 12 bytes (kind 2, 1 record(s) of 12 bytes, as the execution reads them) host upload: DIFFERS (4 of 12 bytes)
    title 00000002 00000003 00000004
    host 00000002 00000009 00000004
"""


UNREAD_CAPTURE = """op 121 stage f22a76fcb967ee59
  indirect arguments 0x1234 12 bytes (kind 2, 1 record(s) of 12 bytes, as the execution reads them) host not read: clamped into the scratch buffer in parts: not read; title read
    title 00000002 00000003 00000004
"""


TRUNCATED_CAPTURE = """op 123 stage f22a76fcb967ee59
  indirect arguments 0x9abc 12 bytes (kind 2, 1 record(s) of 12 bytes, as the execution reads them) host upload: same (host cut at the end of what it holds)
    both 00000002 00000003 00000004
"""


MULTI_CAPTURE = """op 122 stage f22a76fcb967ee59
  indirect arguments 0x5678 24 bytes (kind 2, 2 record(s) of 12 bytes, as the execution reads them) host upload: same
    both 00000001 00000002 00000003 00000004 00000005 00000006
"""


MESH_CAPTURE = """op 124 stage f22a76fcb967ee59
  indirect arguments 0x9abc 12 bytes (kind 10, 1 record(s) of 12 bytes, as the execution reads them) host upload: same
    both 00000005 00000006 00000007
"""

EMPTY_WORDS_CAPTURE = (
    "op 125 stage f22a76fcb967ee59\n"
    "  indirect arguments 0x1234 12 bytes (kind 2, 1 record(s) of 12 bytes, as the execution reads them) host upload: DIFFERS (0 of 0 bytes)\n"
    "    title \n"
    "    host \n"
)

class IndirectReportTests(unittest.TestCase):
    def write_capture(self, folder: Path, text: str, frame: int = 17) -> Path:
        path = folder / f"frame-{frame}-bytes.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def test_decodes_dispatch_arguments_from_matching_host_copy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.write_capture(folder, SAME_CAPTURE)
            records = collect_records(folder, frame=17, op=121, shader="F22A76")
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.address, 0x1234)
        self.assertEqual(record.host_status, "same")
        self.assertEqual(
            record.as_report()["title_records"],
            [{"group_count_x": 2, "group_count_y": 3, "group_count_z": 4}],
        )
        self.assertEqual(record.as_report()["host_records"], record.as_report()["title_records"])

    def test_reports_different_title_and_host_values(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame-17-bytes.txt"
            path.write_text(DIFF_CAPTURE, encoding="utf-8")
            record = parse_bytes_file(path)[0]
        self.assertEqual(record.host_status, "differs")
        self.assertEqual(record.title_words, [2, 3, 4])
        self.assertEqual(record.host_words, [2, 9, 4])
        self.assertEqual(
            record.as_report()["host_records"],
            [{"group_count_x": 2, "group_count_y": 9, "group_count_z": 4}],
        )

    def test_keeps_title_values_when_host_copy_was_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame-17-bytes.txt"
            path.write_text(UNREAD_CAPTURE, encoding="utf-8")
            record = parse_bytes_file(path)[0]
        self.assertEqual(record.host_status, "not-read")
        self.assertIn("scratch buffer", record.host_reason or "")
        self.assertEqual(record.title_words, [2, 3, 4])
        self.assertIsNone(record.host_words)

    def test_marks_a_short_host_copy_as_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame-17-bytes.txt"
            path.write_text(TRUNCATED_CAPTURE, encoding="utf-8")
            record = parse_bytes_file(path)[0]
        self.assertEqual(record.host_status, "same-truncated")
        self.assertIn("shorter than title", record.host_reason or "")
        self.assertIsNone(record.as_report()["host_records"])

    def test_decodes_multiple_records_using_the_reported_stride(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame-17-bytes.txt"
            path.write_text(MULTI_CAPTURE, encoding="utf-8")
            record = parse_bytes_file(path)[0]
        self.assertEqual(record.count, 2)
        self.assertEqual(
            record.as_report()["title_records"],
            [
                {"group_count_x": 1, "group_count_y": 2, "group_count_z": 3},
                {"group_count_x": 4, "group_count_y": 5, "group_count_z": 6},
            ],
        )

    def test_decodes_signed_base_vertex(self) -> None:
        decoded = decode_one(1, [12, 2, 5, 0xFFFFFFFF, 7])
        self.assertEqual(decoded["base_vertex"], -1)

    def test_filters_out_non_matching_operations(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.write_capture(folder, SAME_CAPTURE)
            self.assertEqual(collect_records(folder, op=120), [])
            self.assertEqual(collect_records(folder, shader="different"), [])


    def test_decodes_mesh_dispatch_arguments_from_kind_10(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.write_capture(folder, MESH_CAPTURE)
            records = collect_records(folder, frame=17, op=124, shader="F22A76")
        self.assertEqual(len(records), 1)
        report = records[0].as_report()
        self.assertEqual(report["kind"], 10)
        self.assertEqual(report["kind_name"], "mesh-dispatch")
        self.assertEqual(
            report["title_records"],
            [{"group_count_x": 5, "group_count_y": 6, "group_count_z": 7}],
        )

    def test_kind_three_is_not_mislabeled_as_mesh_dispatch(self) -> None:
        self.assertEqual(decode_one(3, [2, 3, 4]), {"raw_words": [2, 3, 4]})

    def test_capture_without_indirect_arguments_returns_no_records(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame-17-bytes.txt"
            path.write_text("draw bytes (LARP_DUMP_DRAW_BYTES)\nop 124 stage f22a76fcb967ee59\n", encoding="utf-8")
            self.assertEqual(parse_bytes_file(path), [])


    def test_accepts_empty_title_and_host_word_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frame-17-bytes.txt"
            path.write_text(EMPTY_WORDS_CAPTURE, encoding="utf-8")
            record = parse_bytes_file(path)[0]
        self.assertEqual(record.host_status, "differs")
        self.assertEqual(record.title_words, [])
        self.assertEqual(record.host_words, [])


if __name__ == "__main__":
    unittest.main()
