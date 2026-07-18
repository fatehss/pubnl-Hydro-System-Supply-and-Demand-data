import copy
import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.models import DemandScope, ReportRecord, TemplateFamily
from pubnl_extract.parsers.family_ab import parse_family_ab
from pubnl_extract.parsers.family_de import parse_family_de
from pubnl_extract.pdf_layout import read_pdf_layout
from pubnl_extract.versions import mark_latest_versions, report_key


ROOT = Path(__file__).resolve().parents[1]
PDF_ROOT = ROOT / "data/pdfs"


def dict_report(
    document_sha256,
    *,
    performance_date="2014-06-06",
    outlook_date="2014-06-07",
    demand_scope="nlh_system",
    filename_revision=0,
    internal_revision_date=None,
):
    return {
        "dates": {
            "performance_date": performance_date,
            "outlook_date": outlook_date,
        },
        "demand_scope": demand_scope,
        "revision": {
            "filename_revision": filename_revision,
            "internal_revision_date": internal_revision_date,
            "is_latest_version": False,
        },
        "document_sha256": document_sha256,
    }


def report_record(document_sha256, filename_revision):
    return ReportRecord(
        schema_version="1.0",
        document_sha256=document_sha256,
        source_filename=f"{document_sha256}.pdf",
        template_family=TemplateFamily.MODERN_EXPORTS_V3,
        demand_scope=DemandScope.ISLAND_INTERCONNECTED,
        revision={
            "filename_revision": filename_revision,
            "internal_revision_date": None,
            "is_latest_version": False,
        },
        dates={
            "performance_date": "2025-12-31",
            "filed_date": "2026-01-05",
            "outlook_date": "2026-01-01",
        },
        actual_peak=None,
    )


def parse_fixture(filename):
    path = PDF_ROOT / filename
    document_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    parser = parse_family_ab if filename.startswith("2014_") else parse_family_de
    return parser(read_pdf_layout(path), document_sha256, filename)


class VersionsTests(unittest.TestCase):
    def test_highest_filename_revision_is_latest_without_dropping_or_reordering(self):
        base = dict_report("base")
        rev1 = dict_report("rev1", filename_revision=1)
        rev2 = dict_report("rev2", filename_revision=2)
        reports = [rev1, base, rev2]

        marked = mark_latest_versions(reports)

        self.assertIs(marked, reports)
        self.assertEqual(
            [row["document_sha256"] for row in marked],
            ["rev1", "base", "rev2"],
        )
        self.assertEqual(
            [
                row["document_sha256"]
                for row in marked
                if row["revision"]["is_latest_version"]
            ],
            ["rev2"],
        )
        self.assertEqual(len(marked), 3)

    def test_report_key_uses_internal_dates_and_scope_for_dicts_and_records(self):
        report = dict_report(
            "dict",
            performance_date="2025-12-31",
            outlook_date="2026-01-01",
            demand_scope="island_interconnected",
        )
        record = report_record("record", 0)
        expected = ("2025-12-31", "2026-01-01", "island_interconnected")

        self.assertEqual(report_key(report), expected)
        self.assertEqual(report_key(record), expected)

    def test_report_records_are_marked_in_place(self):
        base = report_record("base", 0)
        revision = report_record("revision", 1)
        reports = [base, revision]

        marked = mark_latest_versions(reports)

        self.assertIs(marked, reports)
        self.assertIs(marked[0], base)
        self.assertIs(marked[1], revision)
        self.assertFalse(base.revision["is_latest_version"])
        self.assertTrue(revision.revision["is_latest_version"])

    def test_internal_revision_date_breaks_equal_filename_revision_ties(self):
        older = dict_report(
            "older",
            filename_revision=1,
            internal_revision_date="2025-05-07",
        )
        newer = dict_report(
            "newer",
            filename_revision=1,
            internal_revision_date="2025-05-08",
        )

        mark_latest_versions([newer, older])

        self.assertTrue(newer["revision"]["is_latest_version"])
        self.assertFalse(older["revision"]["is_latest_version"])

    def test_sha_tie_break_is_deterministic_regardless_of_input_order(self):
        for order in (("aaa", "zzz"), ("zzz", "aaa")):
            with self.subTest(order=order):
                reports = [
                    dict_report(
                        sha,
                        filename_revision=1,
                        internal_revision_date="2025-05-08",
                    )
                    for sha in order
                ]

                mark_latest_versions(reports)

                self.assertEqual(
                    [
                        row["document_sha256"]
                        for row in reports
                        if row["revision"]["is_latest_version"]
                    ],
                    ["zzz"],
                )

    def test_distinct_internal_dates_and_scopes_form_distinct_groups(self):
        reports = [
            dict_report("nlh"),
            dict_report("island", demand_scope="island_interconnected"),
            dict_report("other-outlook", outlook_date="2014-06-08"),
            dict_report(
                "other-performance",
                performance_date="2014-06-05",
            ),
        ]

        mark_latest_versions(reports)

        self.assertEqual(len({report_key(row) for row in reports}), 4)
        self.assertTrue(
            all(row["revision"]["is_latest_version"] for row in reports)
        )

    def test_marking_is_idempotent_and_only_changes_latest_flags(self):
        shared_dates = {
            "performance_date": "2014-06-06",
            "outlook_date": "2014-06-07",
        }
        shared_payload = {"audit": {"source": "fixture"}}
        base = dict_report("base")
        revision = dict_report("revision", filename_revision=1)
        base["dates"] = shared_dates
        revision["dates"] = shared_dates
        base["payload"] = shared_payload
        revision["payload"] = shared_payload
        reports = [base, revision]
        before = copy.deepcopy(reports)

        first = mark_latest_versions(reports)
        after_first = copy.deepcopy(reports)
        second = mark_latest_versions(reports)

        expected = before
        expected[1]["revision"]["is_latest_version"] = True
        self.assertEqual(reports, expected)
        self.assertEqual(reports, after_first)
        self.assertIs(first, reports)
        self.assertIs(second, reports)
        self.assertIs(base["dates"], shared_dates)
        self.assertIs(revision["dates"], shared_dates)
        self.assertIs(base["payload"], shared_payload)
        self.assertIs(revision["payload"], shared_payload)

    def test_real_revision_groups_and_misnamed_body_dates_are_resolved(self):
        filenames = (
            "2014_06__2014-06-06.pdf",
            "2014_06__2014-06-06-rev1.pdf",
            "2014_06__2014-06-06-rev2.pdf",
            "2025_02__2025-02-23_NLH_Island Supply and Demand Report.pdf",
            "2025_02__2025-02-23_NLH_Island Supply and Demand Report_Rev 1.pdf",
            "2026_01__2025-01-01 - NLH - Island Supply and Demand Report.pdf",
        )
        reports = [parse_fixture(filename) for filename in filenames]

        marked = mark_latest_versions(reports)

        self.assertEqual([row.source_filename for row in marked], list(filenames))
        self.assertEqual(len(marked), len(filenames))
        self.assertEqual(
            [
                row.source_filename
                for row in marked
                if row.revision["is_latest_version"]
            ],
            [filenames[2], filenames[4], filenames[5]],
        )
        misnamed = marked[-1]
        self.assertIn("2025-01-01", misnamed.source_filename)
        self.assertEqual(
            report_key(misnamed),
            ("2025-12-31", "2026-01-01", "island_interconnected"),
        )


if __name__ == "__main__":
    unittest.main()
