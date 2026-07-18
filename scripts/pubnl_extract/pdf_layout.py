from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdfplumber


class PdfLayoutError(RuntimeError):
    pass


@dataclass(frozen=True)
class WordBox:
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    nx0: float
    ntop: float
    nx1: float
    nbottom: float


@dataclass(frozen=True)
class PathCommand:
    operator: str
    points: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class VectorPath:
    points: tuple[tuple[float, float], ...]
    stroke: tuple[float, ...] | None
    linewidth: float
    fill: tuple[float, ...] | None = None
    paints_stroke: bool = True
    paints_fill: bool = False
    commands: tuple[PathCommand, ...] = ()
    object_type: str = "curve"

    @property
    def rendered_colors(self) -> tuple[tuple[float, ...], ...]:
        colors = []
        if self.paints_fill and self.fill is not None:
            colors.append(self.fill)
        if self.paints_stroke and self.stroke is not None and self.stroke not in colors:
            colors.append(self.stroke)
        return tuple(colors)

    @property
    def rendered_color(self) -> tuple[float, ...] | None:
        colors = self.rendered_colors
        return colors[0] if len(colors) == 1 else None


@dataclass(frozen=True)
class PageLayout:
    page_number: int
    width: float
    height: float
    words: tuple[WordBox, ...]
    paths: tuple[VectorPath, ...]


@dataclass(frozen=True)
class PdfLayout:
    path: Path
    pages: tuple[PageLayout, ...]

    @property
    def text(self) -> str:
        return "\n".join(
            " ".join(word.text for word in page.words) for page in self.pages
        )


def _points(item: dict[str, Any]) -> tuple[tuple[float, float], ...]:
    raw = item.get("pts") or []
    return tuple((float(point[0]), float(point[1])) for point in raw)


def _commands(item: dict[str, Any]) -> tuple[PathCommand, ...]:
    raw = item.get("path") or []
    return tuple(
        PathCommand(
            operator=str(command[0]),
            points=tuple(
                (float(point[0]), float(point[1])) for point in command[1:]
            ),
        )
        for command in raw
    )


def _color(raw: Any) -> tuple[float, ...] | None:
    if isinstance(raw, (int, float)):
        return (float(raw),)
    if isinstance(raw, (list, tuple)):
        return tuple(float(component) for component in raw)
    return None


def read_pdf_layout(path: Path) -> PdfLayout:
    try:
        pages = []
        with pdfplumber.open(path) as pdf:
            for index, page in enumerate(pdf.pages, 1):
                words = tuple(
                    WordBox(
                        text=item["text"],
                        x0=float(item["x0"]),
                        top=float(item["top"]),
                        x1=float(item["x1"]),
                        bottom=float(item["bottom"]),
                        nx0=float(item["x0"]) / page.width,
                        ntop=float(item["top"]) / page.height,
                        nx1=float(item["x1"]) / page.width,
                        nbottom=float(item["bottom"]) / page.height,
                    )
                    for item in page.extract_words(
                        x_tolerance=2,
                        y_tolerance=2,
                        keep_blank_chars=False,
                    )
                )
                drawing_items = list(page.curves) + list(page.lines) + list(page.rects)
                paths = tuple(
                    VectorPath(
                        points=_points(item),
                        stroke=_color(item.get("stroking_color")),
                        linewidth=float(item.get("linewidth") or 0),
                        fill=_color(item.get("non_stroking_color")),
                        paints_stroke=bool(item.get("stroke")),
                        paints_fill=bool(item.get("fill")),
                        commands=_commands(item),
                        object_type=str(item.get("object_type") or "curve"),
                    )
                    for item in drawing_items
                    if _points(item)
                )
                pages.append(
                    PageLayout(
                        index,
                        float(page.width),
                        float(page.height),
                        words,
                        paths,
                    )
                )
        return PdfLayout(path=path, pages=tuple(pages))
    except Exception as exc:
        raise PdfLayoutError(f"{path.name}: {type(exc).__name__}") from exc
