import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from inventory_pdf_structure import (  # noqa: E402
    classify_template,
    normalize_text,
    parse_revision,
)
from pubnl_extract.scalars import parse_revision as shared_parse_revision  # noqa: E402


class StructureInventoryTests(unittest.TestCase):
    def test_normalizes_unicode_hyphens_before_classification(self):
        text = normalize_text("Section 1\nSeven‐Day Forecast")
        self.assertEqual(classify_template(text), "island_seven_day_v1")

    def test_classifies_each_report_family(self):
        cases = {
            "NLH System Supply and Demand": "early_pre_section",
            "Section 1\nFive-Day Forecast": "nlh_five_day_sectioned",
            "Section 1\nSeven-Day Forecast": "island_seven_day_v1",
            "Section 1\nSupply, Demand & Exports": "exports_aware_v2",
            (
                "Section 1\nSupply, Demand & Exports\n"
                "Exports at Peak\nLIL Net Imports to Island"
            ): "modern_exports_v3",
        }
        for text, expected in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(classify_template(text), expected)

    def test_parses_revision_variants(self):
        self.assertEqual(parse_revision("2014-06-06-rev2.pdf"), 2)
        self.assertEqual(parse_revision("2015-06-16-Rev-1.pdf"), 1)
        self.assertEqual(parse_revision("2019-07-29_Report_Rev.1.pdf"), 1)
        self.assertEqual(parse_revision("report (Revised).pdf"), 1)
        self.assertEqual(parse_revision("report.pdf"), 0)

    def test_inventory_uses_shared_revision_parser(self):
        self.assertIs(parse_revision, shared_parse_revision)


if __name__ == "__main__":
    unittest.main()
