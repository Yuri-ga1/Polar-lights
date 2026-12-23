"""Compact legend and render-time labels for the Aurora map."""

from dataclasses import dataclass
from itertools import batched
from math import hypot

from matplotlib import patheffects
from matplotlib.artist import Artist
from matplotlib.font_manager import FontProperties
from matplotlib.lines import Line2D
from matplotlib.offsetbox import (
    AnchoredOffsetbox,
    DrawingArea,
    HPacker,
    TextArea,
    VPacker,
)
from matplotlib.patches import Wedge
from matplotlib.text import Annotation
from matplotlib.transforms import IdentityTransform
from shapely import get_parts
from shapely.affinity import affine_transform
from shapely.geometry import LineString, box
from shapely.ops import nearest_points


@dataclass
class GeomagneticLine:
    latitude: float
    linestyle: str | tuple
    fragments: list[LineString]

    @property
    def label(self) -> str:
        return f"{self.latitude:+g}°" if self.latitude else "0°"

    def artist(self, x, y) -> Line2D:
        return Line2D(
            x, y, color="orange", linestyle=self.linestyle,
            linewidth=1.2 if self.latitude else 2.0,
        )


def add_aurora_legend(ax, lines, colors, fontsize):
    """Pack up to three line samples per row, with observations underneath."""
    textprops = {"fontsize": fontsize}
    rows = []
    if lines:
        groups = []
        for line in lines:
            swatch = DrawingArea(2.5 * fontsize, fontsize)
            swatch.add_artist(line.artist([0, swatch.width], [fontsize / 2] * 2))
            groups.append(HPacker(
                children=[swatch, TextArea(line.label, textprops=textprops)],
                align="center", pad=0, sep=4,
            ))
        geomagnetic_rows = [
            HPacker(children=list(group), align="center", pad=0, sep=9)
            for group in batched(groups, 3)
        ]
        rows.append(HPacker(
            children=[
                TextArea("Geomagnetic:", textprops=textprops),
                VPacker(children=geomagnetic_rows, align="left", pad=0, sep=4),
            ],
            align="top", pad=0, sep=6,
        ))
    if colors:
        marker = DrawingArea(fontsize, fontsize)
        for index, color in enumerate(colors):
            marker.add_artist(Wedge(
                (fontsize / 2, fontsize / 2), 0.4 * fontsize,
                360 * index / len(colors), 360 * (index + 1) / len(colors),
                facecolor=color, edgecolor="black", linewidth=0.5,
            ))
        rows.append(HPacker(
            children=[marker, TextArea("Aurora observations", textprops=textprops)],
            align="center", pad=0, sep=5,
        ))
    if not rows:
        return None

    legend = AnchoredOffsetbox(
        loc="lower left", child=VPacker(children=rows, align="left", pad=0, sep=5),
        frameon=True, prop=FontProperties(size=fontsize), pad=0.45, borderpad=0.5,
    )
    legend.patch.set_facecolor("white")
    legend.patch.set_edgecolor("0.8")
    legend.patch.set_alpha(0.9)
    ax.add_artist(legend)
    return legend


def _label_box(x, y, half_width, half_height):
    return box(x - half_width, y - half_height, x + half_width, y + half_height)


def _place_label(line, frame, half_width, half_height, occupied):
    """Return the anchor, label center and the label's occupied rectangle."""
    def overlap(bounds):
        return sum(bounds.intersection(other).area for other in occupied)

    clearance = hypot(half_width, half_height)
    for fraction in (0.50, 0.35, 0.65, 0.20, 0.80):
        distance = line.length * fraction
        if min(distance, line.length - distance) < clearance:
            continue
        point = line.interpolate(distance)
        bounds = _label_box(point.x, point.y, half_width, half_height)
        if frame.covers(bounds) and not overlap(bounds):
            return (point.x, point.y), (point.x, point.y), bounds

    point = line.interpolate(0.5, normalized=True)
    anchor = (point.x, point.y)
    interior = frame.representative_point()
    candidates = []
    for distance in (1.3, 2.0, 3.0):
        dx, dy = distance * half_width, distance * half_height
        candidates.extend([
            (point.x + dx, point.y), (point.x - dx, point.y),
            (point.x, point.y + dy), (point.x, point.y - dy),
            (point.x + dx, point.y + dy), (point.x - dx, point.y + dy),
            (point.x + dx, point.y - dy), (point.x - dx, point.y - dy),
        ])
    safe_centers = frame.buffer(-clearance)
    if not safe_centers.is_empty:
        closest, _ = nearest_points(safe_centers, point)
        candidates.append((closest.x, closest.y))
    candidates.append((interior.x, interior.y))
    boxes = [(center, _label_box(*center, half_width, half_height)) for center in candidates]
    center, bounds = min(
        boxes, key=lambda item: (
            item[1].difference(frame).area,
            overlap(item[1]),
            hypot(item[0][0] - point.x, item[0][1] - point.y),
        ),
    )
    return anchor, center, bounds


class GeomagneticLabels(Artist):
    """Place labels and cut line gaps at the renderer's actual scale and DPI."""

    def __init__(self, lines, visible_area, legend):
        super().__init__()
        self.lines = lines
        self.visible_area = visible_area
        self.legend = legend
        self.set_zorder(3)

    def draw(self, renderer):
        ax = self.axes
        a, b, c, d, x, y = ax.transData.get_affine().to_values()
        transform = [a, c, b, d, x, y]
        frame = affine_transform(self.visible_area, transform)
        occupied = []
        if self.legend is not None:
            occupied.append(box(*self.legend.get_window_extent(renderer).extents))

        font = FontProperties(size=10)
        padding = renderer.points_to_pixels(2.5)
        fragments = [
            (line, affine_transform(fragment, transform))
            for line in self.lines
            for fragment in line.fragments
        ]
        annotations = []
        for line, fragment in sorted(fragments, key=lambda item: item[1].length):
            width, height, descent = renderer.get_text_width_height_descent(line.label, font, False)
            anchor, center, bounds = _place_label(
                fragment, frame, width / 2 + padding, (height + descent) / 2 + padding, occupied,
            )
            occupied.append(bounds)
            if anchor == center:
                # Cut only this contour; the base map stays visible behind the label.
                fragment = fragment.difference(bounds)
            for part in get_parts(fragment):
                if isinstance(part, LineString) and not part.is_empty:
                    artist = line.artist(*part.xy)
                    artist.set_figure(ax.figure)
                    artist.set_transform(IdentityTransform())
                    artist.set_clip_path(ax.patch)
                    artist.draw(renderer)
            annotations.append((line.label, anchor, center))

        for label, anchor, center in annotations:
            arrow = {"arrowstyle": "-", "color": "#824000", "lw": 0.8, "shrinkB": 0}
            text = Annotation(
                label, xy=anchor, xytext=center,
                xycoords=IdentityTransform(), textcoords=IdentityTransform(),
                ha="center", va="center", color="#824000", fontproperties=font,
                annotation_clip=False, arrowprops=arrow if anchor != center else None,
                path_effects=[patheffects.withStroke(linewidth=2.5, foreground="white")],
            )
            text.axes = ax
            text.set_figure(ax.figure)
            text.draw(renderer)
