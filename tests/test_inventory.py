import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.inventory import group_occurrences_by_document, load_occurrences


ROOT = Path(__file__).resolve().parents[1]


class InventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load_occurrences(ROOT / "data/pdfs", ROOT / "data/pdf_structure_inventory.csv")

    def test_every_source_occurrence_is_retained(self):
        self.assertEqual(len(self.rows), 4493)

    def test_identical_october_2023_links_share_one_document(self):
        names = {
            "2023_10__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "2023_11__2023-10-01_NLH_Island Supply and Demand Report.pdf",
            "2023_12__2023-10-01_NLH_Island Supply and Demand Report.pdf",
        }
        selected = [row for row in self.rows if row.local_filename in names]
        self.assertEqual(len(selected), 3)
        self.assertEqual(len({row.document_sha256 for row in selected}), 1)

    def test_document_groups_match_verified_inventory(self):
        self.assertEqual(len(group_occurrences_by_document(self.rows)), 4409)


if __name__ == "__main__":
    unittest.main()
