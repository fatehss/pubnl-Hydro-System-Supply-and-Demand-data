from __future__ import annotations

import gzip
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator, TextIO


@contextmanager
def _open(path: Path, mode: str) -> Iterator[TextIO]:
    compressed = path.name.endswith(".gz") or path.name.endswith(".gz.tmp")
    if not compressed:
        with path.open(mode, encoding="utf-8") as handle:
            yield handle
        return
    if mode == "w":
        with path.open("wb") as raw:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw,
                mtime=0,
            ) as compressed_stream:
                with io.TextIOWrapper(
                    compressed_stream, encoding="utf-8"
                ) as handle:
                    yield handle
        return
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        yield handle


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with _open(temporary, "w") as handle:
            for row in rows:
                handle.write(
                    json.dumps(
                        row,
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def iter_jsonl(path: Path) -> Iterator[dict]:
    with _open(Path(path), "r") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"{path}:{line_number}: invalid JSONL record"
                ) from exc
