from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pubnl_extract.json_export import iter_jsonl
from pubnl_extract.pipeline import PipelineConfig, run_pipeline
from pubnl_extract.visual_qa import (
    render_pdf_page,
    select_audit_sources,
    write_review_log,
)


def _write_complete_review_log(
    reports: list[dict],
    selected: set[str],
    validations_by_sha256: dict[str, dict],
    source_dir: Path,
    output_dir: Path,
) -> None:
    manifest = []
    for report in sorted(
        (
            row
            for row in reports
            if row.get("source_filename") in selected
        ),
        key=lambda row: row.get("source_filename", ""),
    ):
        sha256 = str(report["document_sha256"])
        report_dir = output_dir / sha256
        original = report_dir / "original.png"
        overlay = report_dir / "overlay.png"
        validation = validations_by_sha256.get(sha256, {})
        if not original.is_file():
            render_pdf_page(
                source_dir / report["source_filename"], original, dpi=100
            )
        chart_rendered = overlay.is_file()
        manifest.append(
            {
                "source_file": report["source_filename"],
                "document_sha256": sha256,
                "family": report.get("template_family", ""),
                "original_png": str(original),
                "overlay_png": str(overlay) if chart_rendered else "",
                "visual_chart_check": (
                    "pending" if chart_rendered else "not_applicable"
                ),
                "review_notes": (
                    ""
                    if chart_rendered
                    else "chart extraction unavailable; original-only visual audit; "
                    + ";".join(validation.get("issues") or [])
                ),
            }
        )
    write_review_log(manifest, output_dir / "review.csv")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a deterministic visual audit from canonical JSON."
    )
    parser.add_argument("--source", type=Path, default=Path("data/pdfs"))
    parser.add_argument(
        "--inventory",
        type=Path,
        default=Path("data/pdf_structure_inventory.csv"),
    )
    parser.add_argument("--json", type=Path, default=Path("output/json"))
    parser.add_argument(
        "--output", type=Path, default=Path("output/qa/full_audit")
    )
    parser.add_argument("--per-family", type=int, default=10)
    parser.add_argument("--seed", type=int, default=20260716)
    parser.add_argument(
        "--max-sources",
        type=int,
        default=None,
        help="Optional hard cap; all errors and passing family controls remain mandatory.",
    )
    args = parser.parse_args()

    reports = list(iter_jsonl(args.json / "reports.jsonl"))
    validations = list(
        iter_jsonl(args.json / "extraction_validation.jsonl")
    )
    selected = set(
        select_audit_sources(
            reports,
            validations,
            args.per_family,
            args.seed,
            max_sources=args.max_sources,
        )
    )
    run_pipeline(
        PipelineConfig(
            source_dir=args.source,
            inventory_csv=args.inventory,
            output_dir=args.output / "json",
            work_dir=Path("tmp/pubnl-extraction/full-audit"),
            selected_filenames=selected,
            workers=8,
            generate_qa=True,
        )
    )
    _write_complete_review_log(
        reports,
        selected,
        {
            str(row["document_sha256"]): row for row in validations
        },
        args.source,
        args.output,
    )


if __name__ == "__main__":
    main()
