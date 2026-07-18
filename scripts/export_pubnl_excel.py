from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pubnl_extract.excel_export import export_excel


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate PUB NL analytical Excel workbooks from canonical JSONL."
    )
    parser.add_argument("--json", type=Path, default=Path("output/json"))
    parser.add_argument("--output", type=Path, default=Path("output/excel"))
    args = parser.parse_args()
    for path in export_excel(args.json, args.output):
        print(path)


if __name__ == "__main__":
    main()
