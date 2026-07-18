from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pubnl_extract.pipeline import PipelineConfig, run_pipeline


def _selected_sources(manifest: Path | None) -> set[str] | None:
    if manifest is None:
        return None
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        return set(payload)
    return {row["source_file"] for row in payload}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract canonical PubNL report JSONL datasets."
    )
    parser.add_argument("--source", type=Path, default=Path("data/pdfs"))
    parser.add_argument(
        "--inventory",
        type=Path,
        default=Path("data/pdf_structure_inventory.csv"),
    )
    parser.add_argument("--output", type=Path, default=Path("output/json"))
    parser.add_argument(
        "--work", type=Path, default=Path("tmp/pubnl-extraction")
    )
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--generate-qa", action="store_true")
    args = parser.parse_args()
    summary = run_pipeline(
        PipelineConfig(
            source_dir=args.source,
            inventory_csv=args.inventory,
            output_dir=args.output,
            work_dir=args.work,
            selected_filenames=_selected_sources(args.manifest),
            workers=args.workers,
            generate_qa=args.generate_qa,
        )
    )
    print(json.dumps(asdict(summary), sort_keys=True))


if __name__ == "__main__":
    main()
