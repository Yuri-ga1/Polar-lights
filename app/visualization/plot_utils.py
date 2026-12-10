from __future__ import annotations

from typing import Iterable

import cartopy.crs as ccrs
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.ticker as mticker
from cartopy import feature
from cartopy.mpl.gridliner import LATITUDE_FORMATTER, LONGITUDE_FORMATTER
from matplotlib.cm import ScalarMappable
from matplotlib.colorbar import Colorbar

from app.visualization.geomagnetic_continents import plot_geomagnetic_continents

import math

import pandas as pd
import numpy as np


def panel_labels(n: int) -> list[str]:
    """Returns a list of panel labels: a, b, c, ... (n items)."""
    if n < 0:
        raise ValueError("n must be non-negative")

    alphabet = "abcdefghijklmnopqrstuvwxyz"
    if n > len(alphabet):
        raise ValueError(f"n must be <= {len(alphabet)}")

    return list(alphabet[:n])


def _nice_step(y_range: float) -> float:
    """Pick a 'nice' tick step based on data range."""
    if y_range <= 0 or math.isnan(y_range):
        return 1.0
    raw = y_range / 5.0
    magnitude = 10 ** math.floor(math.log10(raw))
    norm = raw / magnitude
    if norm <= 1:
        step = 1
    elif norm <= 2:
        step = 2
    elif norm <= 2.5:
        step = 2.5
    elif norm <= 5:
        step = 5
    else:
        step = 10
    return step * magnitude


def auto_ylim_and_ticks(y: pd.Series, target_ticks: int = 5) -> tuple[tuple[float, float], list[float]]:
    """Automatic limits and ticks (publication-ish) without per-file tweaking."""
    y = y.dropna()
    if y.empty:
        return (-1, 1), [-1, 0, 1]

    ymin = float(y.min())
    ymax = float(y.max())

    if math.isclose(ymin, ymax):
        pad = 1.0 if ymin == 0 else abs(ymin) * 0.2
        lo, hi = ymin - pad, ymax + pad
        step = _nice_step(hi - lo)
    else:
        pad = 0.08 * (ymax - ymin)
        lo, hi = ymin - pad, ymax + pad
        step = _nice_step(hi - lo)

    lo_snapped = math.floor(lo / step) * step
    hi_snapped = math.ceil(hi / step) * step

    ticks = _build_ticks(lo_snapped, hi_snapped, step)

    while len(ticks) > max(target_ticks + 3, 8):
        step *= 2
        lo_snapped = math.floor(lo / step) * step
        hi_snapped = math.ceil(hi / step) * step
        ticks = _build_ticks(lo_snapped, hi_snapped, step)

    return (lo_snapped, hi_snapped), ticks


def _build_ticks(lo: float, hi: float, step: float) -> list[float]:
    ticks: list[float] = []
    t = lo
    for _ in range(500):
        if t > hi + 1e-12:
            break
        ticks.append(t)
        t += step
    return ticks

def style_axes(ax):
    for spine in ax.spines.values():
        spine.set_color("gray")
    ax.grid(True)


def set_time_ticks_with_end(ax, xlim, ticks) -> None:
    """Include the exact right boundary without crowding the preceding tick."""
    left, right = mdates.date2num(xlim)
    if isinstance(ticks, mdates.DateLocator):
        values = ticks.tick_values(*xlim)
    else:
        values = mdates.date2num(ticks)
    values = np.unique(values)
    spacing = np.median(np.diff(values)) if len(values) > 1 else right - left
    values = values[(values >= left) & (values < right)]
    if len(values) and right - values[-1] < spacing / 2:
        values = values[:-1]
    ax.set_xticks(np.append(values, right))
    ax.set_xlim(*xlim)

def kp_colors(kp_values: pd.Series) -> list[str]:
    colors: list[str] = []
    for val in kp_values:
        v = float(val)
        if v < 3.5:
            colors.append("green")
        elif 3.5 <= v <= 4.5:
            colors.append("yellow")
        else:
            colors.append("red")
    return colors


def _format_cardinal_latitude(value: float, _pos: int | None = None) -> str:
    if value == 0:
        return "0"

    suffix = "N" if value > 0 else "S"
    return f"{abs(value):g}{suffix}"


def _format_cardinal_longitude(value: float, _pos: int | None = None) -> str:
    if value == 0:
        return "0"

    suffix = "E" if value > 0 else "W"
    return f"{abs(value):g}{suffix}"


def normalize_map_projection(map_projection: str | None = None) -> str:
    """Normalize supported map projection names."""
    if map_projection is None:
        return "global"

    normalized = str(map_projection).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "platecarree": "global",
        "plate_carree": "global",
        "world": "global",
        "global": "global",
        "default": "global",
        "north": "north_pole",
        "north_pole": "north_pole",
        "northern": "north_pole",
        "arctic": "north_pole",
        "south": "south_pole",
        "south_pole": "south_pole",
        "southern": "south_pole",
        "antarctic": "south_pole",
    }

    if normalized not in aliases:
        supported = ", ".join(["global", "north_pole", "south_pole"])
        raise ValueError(
            f"Unsupported map projection '{map_projection}'. Use one of: {supported}."
        )

    return aliases[normalized]


def resolve_map_projection(map_projection: str | None = None) -> ccrs.Projection:
    """Return a Cartopy projection for map axes."""
    normalized = normalize_map_projection(map_projection)

    if normalized == "north_pole":
        return ccrs.NorthPolarStereo()
    if normalized == "south_pole":
        return ccrs.SouthPolarStereo()

    return ccrs.PlateCarree()


def apply_map_extent(ax: plt.Axes, map_projection: str | None = None) -> None:
    """Apply visible map extent for global and polar projections."""
    normalized = normalize_map_projection(map_projection)

    if normalized == "north_pole":
        ax.set_extent([-180, 180, 0, 90], crs=ccrs.PlateCarree())
        return

    if normalized == "south_pole":
        ax.set_extent([-180, 180, -90, 0], crs=ccrs.PlateCarree())
        return

    ax.set_global()


def prepare_layout(
    ax: plt.Axes,
    lon_locator: Iterable[float] | None,
    lat_locator: Iterable[float] | None,
    map_projection: str | None = None,
    magnetic_coordinates: bool = False,
) -> None:
    """add coastline/borders/gridlines and format map axes."""
    normalized_projection = normalize_map_projection(map_projection)
    is_polar_projection = normalized_projection in {"north_pole", "south_pole"}
    gl = ax.gridlines(
        linewidth=2,
        color="gray",
        alpha=0.5,
        draw_labels=True,
        linestyle="--",
    )

    gl.top_labels = False
    gl.right_labels = False
    if is_polar_projection:
        gl.xformatter = mticker.FuncFormatter(_format_cardinal_longitude)
        gl.yformatter = mticker.FuncFormatter(_format_cardinal_latitude)
    else:
        gl.xformatter = LONGITUDE_FORMATTER
        gl.yformatter = LATITUDE_FORMATTER
    gl.rotate_labels = is_polar_projection
    if is_polar_projection:
        gl.x_inline = False
        gl.y_inline = False

    label_style = {"zorder": 20}
    if is_polar_projection:
        label_style["rotation"] = 0
        label_style["ha"] = "center"
        label_style["va"] = "center"
        label_style["bbox"] = {
            "facecolor": "white",
            "edgecolor": "none",
            "alpha": 0.8,
            "pad": 1.5,
        }
    gl.xlabel_style = label_style
    gl.ylabel_style = label_style

    if lon_locator:
        gl.xlocator = mticker.FixedLocator(list(lon_locator))
    if lat_locator:
        gl.ylocator = mticker.FixedLocator(list(lat_locator))

    apply_map_extent(ax, normalized_projection)

    if magnetic_coordinates:
        plot_geomagnetic_continents(ax)
    else:
        ax.add_feature(feature.COASTLINE, linewidth=2.5)
        ax.add_feature(feature.BORDERS, linestyle=":", linewidth=2)
        ax.add_feature(feature.LAKES, alpha=0.5)
        ax.add_feature(feature.RIVERS)


def add_panel_label(ax: plt.Axes, label: str) -> None:
    """add subplot panel mark like 'a', 'b', ..."""
    ax.text(
        0.025,
        0.87,
        label,
        weight="bold",
        transform=ax.transAxes,
        bbox=dict(
            facecolor="white",
            edgecolor="none",
            alpha=0.8,
            boxstyle="round,pad=0.2",
        ),
    )


def add_colorbar(
    fig: plt.Figure,
    mappable: ScalarMappable,
    *,
    ax: plt.Axes | None = None,
    cax: plt.Axes | None = None,
    label: str | None = None,
    ticks: Iterable[float] | None = None,
    label_kwargs: dict | None = None,
    **colorbar_kwargs,
) -> Colorbar:
    """Draw a colorbar with five equally spaced ticks by default."""
    cbar = fig.colorbar(mappable, ax=ax, cax=cax, **colorbar_kwargs)
    if ticks is None:
        ticks = np.linspace(cbar.vmin, cbar.vmax, num=5)
    cbar.set_ticks(list(ticks))
    if label is not None:
        cbar.set_label(label, **(label_kwargs or {}))
    return cbar


def add_colorbar_right(
    fig: plt.Figure,
    ax: plt.Axes,
    mappable: ScalarMappable,
    label: str,
    ticks: Iterable[float] | None = None,
    height_fraction: float = 1.0,
    y_offset_fraction: float = 0.0,
) -> None:
    """place a colorbar to the right of the axes."""
    ax_position = ax.get_position()
    colorbar_height = ax_position.height * height_fraction
    cax = fig.add_axes(
        [
            ax_position.x1 + 0.01,
            ax_position.y0 + ax_position.height * y_offset_fraction,
            0.02,
            colorbar_height,
        ]
    )
    add_colorbar(
        fig,
        mappable,
        cax=cax,
        label=label,
        ticks=ticks,
        label_kwargs={"rotation": -90, "va": "bottom"},
    )


def plot_kp_bars(
    ax: plt.Axes,
    kp_df: pd.DataFrame,
    *,
    x_col: str = "datetime",
    y_col: str = "kp",
    width: float = 0.115,
    set_xlabel: bool = False,
    label_kwargs: dict | None = None,
) -> None:
    """Draw Kp bars with standard Polar Lights styling."""
    if kp_df is None or kp_df.empty:
        raise ValueError("kp_df is empty")
    if x_col not in kp_df.columns or y_col not in kp_df.columns:
        raise ValueError(f"kp_df must contain '{x_col}' and '{y_col}' columns")

    data = kp_df.copy()
    data[x_col] = pd.to_datetime(data[x_col], errors="coerce")
    data = data.dropna(subset=[x_col, y_col])
    if data.empty:
        raise ValueError("kp_df has no valid rows after datetime/value coercion")

    colors = kp_colors(data[y_col])
    ax.bar(data[x_col], data[y_col], color=colors, width=width)
    ax.set_ylim(0, 9)
    ax.set_yticks([0, 3, 6, 9])
    resolved_label_kwargs = {"fontweight": "bold"} if label_kwargs is None else label_kwargs
    ax.set_ylabel("Kp", **resolved_label_kwargs)
    if set_xlabel:
        ax.set_xlabel("Day", **resolved_label_kwargs)


def plot_timeseries_on_ax(
    ax: plt.Axes,
    df: pd.DataFrame,
    *,
    time_col: str,
    value_col: str,
    color: str = "tab:blue",
    linewidth: float = 1.5,
    title: str | None = None,
    ylabel: str | None = None,
    isolated_markers_only: bool = False,
) -> None:
    """Plot a standard time series on an existing axis."""
    if df is None or df.empty:
        raise ValueError("DataFrame is empty")
    if time_col not in df.columns or value_col not in df.columns:
        raise ValueError(f"DataFrame must contain '{time_col}' and '{value_col}'")

    x = pd.to_datetime(df[time_col], errors="coerce")
    y = pd.to_numeric(df[value_col], errors="coerce")

    line_options = {}
    if "frequency_policies" in df.attrs:
        policy = df.attrs["frequency_policies"].get(value_col)
        if policy is not None and x.notna().any():
            values = pd.Series(y.to_numpy(), index=x)[x.notna().to_numpy()]
            expected = policy.expected(values.index.min(), values.index.max())
            values = values.reindex(expected.union(values.dropna().index))
            x, y = values.index, values
        elif policy is None:
            line_options["linestyle"] = "none"
        line_options.update(marker=".", markersize=3)

    if isolated_markers_only and line_options.get("linestyle") != "none":
        valid = np.isfinite(y.to_numpy(dtype=float, na_value=np.nan))
        previous = np.r_[False, valid[:-1]]
        following = np.r_[valid[1:], False]
        isolated = np.flatnonzero(valid & ~previous & ~following)
        line_options.update(marker=".", markersize=5, markevery=isolated.tolist())

    ax.plot(x, y, color=color, linewidth=linewidth, **line_options)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M\n%d %b"))
    ax.grid(True, alpha=0.3)
    if title:
        ax.set_title(title)
    ax.set_ylabel(ylabel or value_col)

def should_fill_below_zero(name: str | None) -> bool:
    if not name:
        return False

    normalized = str(name).lower().replace("_", "-").replace(" ", "-")

    return normalized in {"dst", "sym-h", "symh"}


def fill_negative_values(
    ax: plt.Axes,
    x: pd.Series,
    y: pd.Series,
    *,
    label: str | None = None,
    color: str = "lightskyblue",
    alpha: float = 0.45,
) -> None:
    if not should_fill_below_zero(label):
        return

    x = pd.to_datetime(x, errors="coerce")
    y = pd.to_numeric(y, errors="coerce")

    valid = x.notna() & y.notna()
    x = x[valid]
    y = y[valid]

    if x.empty or y.empty:
        return

    ax.fill_between(
        x,
        y,
        0,
        where=y < 0,
        color=color,
        alpha=alpha,
        interpolate=True,
        zorder=0,
    )


def plot_histogram_on_ax(
    ax: plt.Axes,
    values: pd.Series | np.ndarray,
    *,
    bins: int = 9,
    color: str = "tab:green",
    title: str | None = None,
    ylabel: str = "Count",
) -> None:
    """Plot histogram on existing axis."""
    series = pd.Series(values).dropna()
    if series.empty:
        raise ValueError("No values to plot histogram")
    ax.hist(series, bins=bins, color=color)
    if title:
        ax.set_title(title)
    ax.set_ylabel(ylabel)

def align_ylabels(
    axes,
    *,
    left_x: float = -0.055,
    right_x: float = 1.055,
) -> None:
    """
    Align y-axis labels across stacked plots.

    left_x and right_x are in axes coordinates.
    """
    if not isinstance(axes, (list, tuple, np.ndarray)):
        axes = [axes]

    for ax in axes:
        ax.yaxis.set_label_coords(left_x, 0.5)

    for ax in axes:
        if hasattr(ax, "_right_axis_for_label_alignment"):
            ax_right = ax._right_axis_for_label_alignment
            ax_right.yaxis.set_label_coords(right_x, 0.5)
