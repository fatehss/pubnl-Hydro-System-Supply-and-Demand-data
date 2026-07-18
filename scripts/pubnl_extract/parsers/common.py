from __future__ import annotations

from dataclasses import dataclass

from ..pdf_layout import PageLayout, WordBox
from ..scalars import normalize_text


@dataclass(frozen=True)
class SpatialRow:
    top: float
    words: tuple[WordBox, ...]

    @property
    def text(self) -> str:
        return " ".join(
            word.text for word in sorted(self.words, key=lambda item: item.x0)
        )


def spatial_rows(page: PageLayout, tolerance: float = 3.0) -> list[SpatialRow]:
    clusters: list[list[WordBox]] = []
    for word in sorted(page.words, key=lambda item: (item.top, item.x0)):
        if (
            not clusters
            or abs(
                word.top
                - sum(item.top for item in clusters[-1]) / len(clusters[-1])
            )
            > tolerance
        ):
            clusters.append([word])
        else:
            clusters[-1].append(word)
    return [
        SpatialRow(
            sum(word.top for word in row) / len(row),
            tuple(sorted(row, key=lambda item: item.x0)),
        )
        for row in clusters
    ]


def find_row(rows: list[SpatialRow], needle: str) -> int:
    normalized_needle = normalize_text(needle).casefold()
    return next(
        index
        for index, row in enumerate(rows)
        if normalized_needle in normalize_text(row.text).casefold()
    )


def region_between(
    rows: list[SpatialRow], start_text: str, end_text: str
) -> list[SpatialRow]:
    start = find_row(rows, start_text) + 1
    end = find_row(rows[start:], end_text) + start
    return rows[start:end]


def value_after_label(rows: list[SpatialRow], label: str) -> str:
    normalized_label = normalize_text(label).casefold()
    row = next(
        row
        for row in rows
        if normalized_label in normalize_text(row.text).casefold()
    )
    normalized_row = normalize_text(row.text)
    start = normalized_row.casefold().index(normalized_label) + len(normalized_label)
    return normalized_row[start:].lstrip(" :").split()[0]


def assign_words_to_columns(
    row: SpatialRow, centers: dict[str, float]
) -> dict[str, str]:
    assigned = {name: [] for name in centers}
    for word in sorted(row.words, key=lambda item: item.x0):
        center = (word.nx0 + word.nx1) / 2
        name = min(centers, key=lambda key: abs(center - centers[key]))
        assigned[name].append(word.text)
    return {name: " ".join(tokens).strip() for name, tokens in assigned.items()}
