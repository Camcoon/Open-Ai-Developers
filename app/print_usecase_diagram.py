"""Generate the print-ready TA Allocation System use-case diagram."""

from __future__ import annotations

import html
import os
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PNG = REPO_ROOT / "docs" / "diagrams" / "use-case.png"
DEFAULT_SVG = REPO_ROOT / "docs" / "diagrams" / "use-case.svg"
LEGACY_SVG = REPO_ROOT / "docs" / "TA-Allocations.drawio.svg"

CANVAS_WIDTH = 6.2
CANVAS_HEIGHT = 7.4
DPI = 300
NAVY = "#1B365D"
SYSTEM_FILL = "#F7F9FC"
WHITE = "#FFFFFF"
SVG_SCALE = 100


@dataclass(frozen=True)
class UseCase:
    key: str
    lines: tuple[str, ...]
    center_x: float
    center_y: float


@dataclass(frozen=True)
class Actor:
    key: str
    lines: tuple[str, ...]
    center_x: float
    center_y: float
    side: str


USE_CASES = (
    UseCase("dashboard", ("View personal dashboard",), 3.10, 1.12),
    UseCase("register", ("Register / Sign in",), 3.10, 1.67),
    UseCase("review", ("View allocation review",), 3.10, 2.22),
    UseCase("courses", ("Manage courses",), 3.10, 2.77),
    UseCase("semester", ("Manage semesters", "& budget"), 3.10, 3.32),
    UseCase("availability", ("Manage TA availability", "& workload"), 3.10, 3.87),
    UseCase("allocations", ("Manage TA allocations",), 3.10, 4.42),
    UseCase("edit", ("Edit / end / cancel", "allocation"), 3.10, 4.97),
    UseCase("export", ("Export assignments",), 3.10, 5.52),
    UseCase("audit", ("View audit history",), 3.10, 6.07),
    UseCase("accounts", ("Manage accounts / system",), 3.10, 6.62),
)

ACTORS = (
    Actor("user", ("User", "(regular_user)"), 0.62, 1.12, "left"),
    Actor("ta", ("TA",), 0.62, 1.82, "left"),
    Actor("deputy", ("Deputy",), 0.62, 2.45, "left"),
    Actor("hod", ("Head of", "Department"), 0.62, 4.42, "left"),
    Actor("admin", ("Administrator",), 5.60, 3.87, "right"),
)

ASSOCIATIONS = {
    "user": ("register", "dashboard"),
    "ta": ("register", "dashboard"),
    "deputy": ("register", "review"),
    "hod": (
        "register",
        "review",
        "courses",
        "semester",
        "availability",
        "allocations",
        "edit",
        "export",
        "audit",
    ),
    "admin": tuple(case.key for case in USE_CASES if case.key != "dashboard"),
}

BOX = (1.55, 0.55, 3.10, 6.55)
OVAL_WIDTH = 2.60
OVAL_HEIGHT = 0.42


def render_usecase_png(output: Path | None = None) -> Path:
    """Write SVG and 300-DPI PNG outputs, returning the PNG path."""
    png = output or DEFAULT_PNG
    svg = png.with_suffix(".svg")
    png.parent.mkdir(parents=True, exist_ok=True)

    fonts = _load_fonts()
    image = Image.new("RGB", (round(CANVAS_WIDTH * DPI), round(CANVAS_HEIGHT * DPI)), WHITE)
    draw = ImageDraw.Draw(image)
    svg_parts = [_svg_start()]

    _draw_rect(draw, svg_parts, 0.0, 0.0, CANVAS_WIDTH, CANVAS_HEIGHT, WHITE)
    _draw_text(draw, svg_parts, "TA Allocation System", 3.10, 0.29, fonts["title"], 13, bold=True)
    _draw_rect(draw, svg_parts, *BOX, SYSTEM_FILL, stroke=NAVY, stroke_pt=1.2, radius=0.10)
    _draw_text(draw, svg_parts, "TA Allocation System", 3.10, 0.77, fonts["header"], 10.5, bold=True)

    cases_by_key = {case.key: case for case in USE_CASES}
    for actor in ACTORS:
        for case_key in ASSOCIATIONS[actor.key]:
            _draw_association(draw, svg_parts, actor, cases_by_key[case_key])

    for case in USE_CASES:
        _draw_use_case(draw, svg_parts, case, fonts["case"])
    for actor in ACTORS:
        _draw_actor(draw, svg_parts, actor, fonts["actor"])

    svg_parts.append("</svg>\n")
    svg_contents = "\n".join(svg_parts)
    svg.write_text(svg_contents, encoding="utf-8")
    image.save(png, format="PNG", dpi=(DPI, DPI), optimize=True)
    if svg.resolve() != LEGACY_SVG.resolve():
        LEGACY_SVG.write_text(svg_contents, encoding="utf-8")
    return png


def _load_fonts() -> dict[str, ImageFont.FreeTypeFont]:
    font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    regular = font_dir / "georgia.ttf"
    bold = font_dir / "georgiab.ttf"
    if not regular.is_file() or not bold.is_file():
        raise SystemExit("Georgia fonts are required to render the use-case diagram.")
    return {
        "title": ImageFont.truetype(str(bold), round(13 * DPI / 72)),
        "header": ImageFont.truetype(str(bold), round(10.5 * DPI / 72)),
        "case": ImageFont.truetype(str(regular), round(9 * DPI / 72)),
        "actor": ImageFont.truetype(str(regular), round(8.8 * DPI / 72)),
    }


def _svg_start() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="6.2in" height="7.4in" '
        'viewBox="0 0 620 740">'
    )


def _draw_rect(
    draw: ImageDraw.ImageDraw,
    svg: list[str],
    x: float,
    y: float,
    width: float,
    height: float,
    fill: str,
    *,
    stroke: str | None = None,
    stroke_pt: float = 0.0,
    radius: float = 0.0,
) -> None:
    x1, y1 = _pixel(x, y)
    x2, y2 = _pixel(x + width, y + height)
    draw.rounded_rectangle(
        (x1, y1, x2, y2),
        radius=round(radius * DPI),
        fill=fill,
        outline=stroke,
        width=max(1, round(stroke_pt * DPI / 72)) if stroke else 1,
    )
    stroke_attr = f' stroke="{stroke}" stroke-width="{stroke_pt * 4 / 3:.3f}"' if stroke else ""
    radius_attr = f' rx="{radius * SVG_SCALE:.2f}"' if radius else ""
    svg.append(
        f'<rect x="{x * SVG_SCALE:.2f}" y="{y * SVG_SCALE:.2f}" '
        f'width="{width * SVG_SCALE:.2f}" height="{height * SVG_SCALE:.2f}" '
        f'fill="{fill}"{stroke_attr}{radius_attr}/>'
    )


def _draw_text(
    draw: ImageDraw.ImageDraw,
    svg: list[str],
    text: str,
    center_x: float,
    center_y: float,
    font: ImageFont.FreeTypeFont,
    font_pt: float,
    *,
    bold: bool = False,
) -> None:
    lines = text.split("\n")
    spacing = round(0.025 * DPI)
    draw.multiline_text(
        _pixel(center_x, center_y),
        text,
        font=font,
        fill=NAVY,
        anchor="mm",
        align="center",
        spacing=spacing,
    )
    line_height = font_pt * 4 / 3 * 1.12
    first_y = center_y * SVG_SCALE - (len(lines) - 1) * line_height / 2
    weight = ' font-weight="bold"' if bold else ""
    tspan_markup = "".join(
        f'<tspan x="{center_x * SVG_SCALE:.2f}" y="{first_y + index * line_height:.2f}">{html.escape(line)}</tspan>'
        for index, line in enumerate(lines)
    )
    svg.append(
        f'<text text-anchor="middle" dominant-baseline="middle" fill="{NAVY}" '
        f'font-family="Georgia, DejaVu Serif, serif" font-size="{font_pt * SVG_SCALE / 72:.3f}"{weight}>'
        f'{tspan_markup}</text>'
    )


def _draw_association(
    draw: ImageDraw.ImageDraw,
    svg: list[str],
    actor: Actor,
    case: UseCase,
) -> None:
    source_x = actor.center_x + (0.18 if actor.side == "left" else -0.18)
    source_y = actor.center_y - 0.02
    end_x = case.center_x - OVAL_WIDTH / 2 if actor.side == "left" else case.center_x + OVAL_WIDTH / 2
    _draw_line(draw, svg, source_x, source_y, end_x, case.center_y, 0.95)


def _draw_line(
    draw: ImageDraw.ImageDraw,
    svg: list[str],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    stroke_pt: float,
) -> None:
    draw.line((*_pixel(x1, y1), *_pixel(x2, y2)), fill=NAVY, width=max(1, round(stroke_pt * DPI / 72)))
    svg.append(
        f'<line x1="{x1 * SVG_SCALE:.2f}" y1="{y1 * SVG_SCALE:.2f}" '
        f'x2="{x2 * SVG_SCALE:.2f}" y2="{y2 * SVG_SCALE:.2f}" '
        f'stroke="{NAVY}" stroke-width="{stroke_pt * 4 / 3:.3f}"/>'
    )


def _draw_use_case(
    draw: ImageDraw.ImageDraw,
    svg: list[str],
    case: UseCase,
    font: ImageFont.FreeTypeFont,
) -> None:
    left = case.center_x - OVAL_WIDTH / 2
    top = case.center_y - OVAL_HEIGHT / 2
    bounds = (*_pixel(left, top), *_pixel(left + OVAL_WIDTH, top + OVAL_HEIGHT))
    draw.ellipse(bounds, fill=WHITE, outline=NAVY, width=round(1.0 * DPI / 72))
    svg.append(
        f'<ellipse cx="{case.center_x * SVG_SCALE:.2f}" cy="{case.center_y * SVG_SCALE:.2f}" '
        f'rx="{OVAL_WIDTH * SVG_SCALE / 2:.2f}" ry="{OVAL_HEIGHT * SVG_SCALE / 2:.2f}" '
        f'fill="{WHITE}" stroke="{NAVY}" stroke-width="1.333"/>'
    )
    _draw_text(draw, svg, "\n".join(case.lines), case.center_x, case.center_y, font, 9.0)


def _draw_actor(
    draw: ImageDraw.ImageDraw,
    svg: list[str],
    actor: Actor,
    font: ImageFont.FreeTypeFont,
) -> None:
    center_x = actor.center_x
    center_y = actor.center_y
    head_y = center_y - 0.15
    radius = 0.065
    draw.ellipse(
        (*_pixel(center_x - radius, head_y - radius), *_pixel(center_x + radius, head_y + radius)),
        fill=WHITE,
        outline=NAVY,
        width=round(1.0 * DPI / 72),
    )
    svg.append(
        f'<circle cx="{center_x * SVG_SCALE:.2f}" cy="{head_y * SVG_SCALE:.2f}" '
        f'r="{radius * SVG_SCALE:.2f}" fill="{WHITE}" stroke="{NAVY}" stroke-width="1.333"/>'
    )
    figure_lines = (
        (center_x, head_y + radius, center_x, center_y + 0.105),
        (center_x - 0.155, center_y - 0.005, center_x + 0.155, center_y - 0.005),
        (center_x, center_y + 0.105, center_x - 0.135, center_y + 0.285),
        (center_x, center_y + 0.105, center_x + 0.135, center_y + 0.285),
    )
    for start_x, start_y, end_x, end_y in figure_lines:
        _draw_line(draw, svg, start_x, start_y, end_x, end_y, 1.0)

    label_center_y = center_y + 0.38 + (len(actor.lines) - 1) * 0.055
    label = "\n".join(actor.lines)
    label_bounds = draw.multiline_textbbox(
        _pixel(center_x, label_center_y),
        label,
        font=font,
        anchor="mm",
        align="center",
        spacing=round(0.02 * DPI),
    )
    draw.rectangle(label_bounds, fill=WHITE)
    svg.append(
        f'<rect x="{label_bounds[0] / 3:.2f}" y="{label_bounds[1] / 3:.2f}" '
        f'width="{(label_bounds[2] - label_bounds[0]) / 3:.2f}" '
        f'height="{(label_bounds[3] - label_bounds[1]) / 3:.2f}" fill="{WHITE}"/>'
    )
    _draw_text(draw, svg, label, center_x, label_center_y, font, 8.8)


def _pixel(x: float, y: float) -> tuple[int, int]:
    return round(x * DPI), round(y * DPI)