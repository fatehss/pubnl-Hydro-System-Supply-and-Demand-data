import sys
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.pdf_layout import PdfLayoutError, read_pdf_layout


ROOT = Path(__file__).resolve().parents[1]


class PdfLayoutTests(unittest.TestCase):
    def test_tagged_and_untagged_reports_have_normalized_words_and_paths(self):
        for name in (
            "2014_02__2014-02-08.pdf",
            "2014_01__2014-01-20.pdf",
        ):
            layout = read_pdf_layout(ROOT / "data/pdfs" / name)
            self.assertEqual(len(layout.pages), 1)
            self.assertIn("Peak Demand", layout.text)
            self.assertTrue(layout.pages[0].paths)
            if name == "2014_02__2014-02-08.pdf":
                self.assertIn((0.525,), {path.stroke for path in layout.pages[0].paths})
            self.assertTrue(
                all(
                    0 <= word.nx0 <= word.nx1 <= 1
                    and 0 <= word.ntop <= word.nbottom <= 1
                    for word in layout.pages[0].words
                )
            )

    def test_fill_only_series_retain_their_rendered_colors(self):
        layout = read_pdf_layout(ROOT / "data/pdfs/2014_01__2014-01-20.pdf")
        long_paths = [path for path in layout.pages[0].paths if len(path.points) > 250]

        self.assertEqual(len(long_paths), 4)
        self.assertTrue(
            all(
                hasattr(path, "fill")
                and hasattr(path, "paints_stroke")
                and hasattr(path, "paints_fill")
                and hasattr(path, "rendered_color")
                for path in long_paths
            )
        )

        green = (0.199951, 0.399902, 0.0)
        blue = (0.0, 0.199951, 0.800781)
        self.assertEqual({path.fill for path in long_paths}, {green, blue})
        self.assertTrue(all(not path.paints_stroke for path in long_paths))
        self.assertTrue(all(path.paints_fill for path in long_paths))
        self.assertEqual({path.stroke for path in long_paths}, {(0.0, 0.0, 0.0)})
        self.assertEqual({path.rendered_color for path in long_paths}, {green, blue})

    def test_fill_only_series_retain_immutable_complete_path_commands(self):
        layout = read_pdf_layout(ROOT / "data/pdfs/2014_01__2014-01-20.pdf")
        long_paths = [path for path in layout.pages[0].paths if len(path.points) > 250]

        self.assertTrue(all(hasattr(path, "commands") for path in long_paths))
        self.assertTrue(all(isinstance(path.commands, tuple) for path in long_paths))
        self.assertTrue(
            all(
                path.points
                == tuple(command.points[-1] for command in path.commands)
                for path in long_paths
            )
        )

        commands = tuple(command for path in long_paths for command in path.commands)
        multi_point_operators = {
            command.operator for command in commands if len(command.points) > 1
        }
        self.assertTrue({"c", "v", "y"}.issubset(multi_point_operators))

        cubic = next(command for command in commands if command.operator == "c")
        self.assertEqual(len(cubic.points), 3)
        self.assertIsInstance(cubic.points, tuple)
        with self.assertRaises(FrozenInstanceError):
            cubic.operator = "l"
        with self.assertRaises(TypeError):
            cubic.points[0][0] = 0.0

    def test_untagged_chart_grid_rectangles_are_retained_as_paths(self):
        layout = read_pdf_layout(ROOT / "data/pdfs/2014_01__2014-01-20.pdf")
        page = layout.pages[0]
        chart_rectangles = []
        for path in page.paths:
            xs = [point[0] for point in path.points]
            ys = [point[1] for point in path.points]
            if (
                path.object_type == "rect"
                and (max(xs) - min(xs)) / page.width >= 0.55
                and (max(ys) - min(ys)) / page.height <= 0.002
                and 0.1 <= min(ys) / page.height <= 0.4
                and min(xs) / page.width >= 0.15
            ):
                chart_rectangles.append(path)

        self.assertEqual(len(chart_rectangles), 6)
        self.assertTrue(all(path.paints_fill for path in chart_rectangles))
        self.assertTrue(all(not path.paints_stroke for path in chart_rectangles))
        self.assertTrue(
            all(path.commands[-1].operator == "h" for path in chart_rectangles)
        )
        self.assertTrue(
            all(isinstance(path.commands, tuple) for path in chart_rectangles)
        )
        with self.assertRaises(FrozenInstanceError):
            chart_rectangles[0].object_type = "curve"

    def test_two_page_report_retains_both_pages(self):
        layout = read_pdf_layout(
            ROOT
            / "data/pdfs/2024_03__2024-03-31_NLH_Island Supply and Demand Report.pdf"
        )
        self.assertEqual(len(layout.pages), 2)

    def test_corrupt_source_raises_typed_error(self):
        path = (
            ROOT
            / "data/pdfs/2022_01__2022-01-07_NLH_Island Supply and Demand Report.pdf"
        )
        with self.assertRaises(PdfLayoutError):
            read_pdf_layout(path)


if __name__ == "__main__":
    unittest.main()
