import os
import re
from collections.abc import Mapping
from datetime import timedelta

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.dates import DateFormatter

from app.logging_config import get_logger, logged_stage
from app.pipeline.datetime_range import (
    filter_dataframe_by_datetime_range,
    validate_datetime_range,
)
from app.visualization.geo_utils import format_geo_coord
from app.visualization.plot_utils import (
    align_ylabels,
    auto_ylim_and_ticks,
    panel_labels,
    style_axes,
)


def format_ionosonde_title(df: pd.DataFrame, value_label: str | None = None) -> str:
    station_code = df.attrs.get("station_code")
    station_name = df.attrs.get("station_name")
    station_lat = df.attrs.get("station_lat")
    station_lon = df.attrs.get("station_lon")

    title = f"Ionosonde {station_code}" if station_code else "Ionosonde"

    if station_name:
        title += f" {station_name}"

    if station_lat is not None and station_lon is not None:
        lat_text = format_geo_coord(float(station_lat), "lat")
        lon_text = format_geo_coord(float(station_lon), "lon")
        title += f" ({lat_text}, {lon_text})"

    if value_label:
        title += f": {value_label}"

    return title


@logged_stage("plot", entry=True)
def plot_ionosonde_series_on_ax(
    ax: plt.Axes,
    df: pd.DataFrame,
    *,
    time_col: str,
    value_col: str,
    value_label: str | None = None,
    x_as_hours: bool = False,
    color: str = "black",
    linewidth: float = 1.5,
    ylabel: str | None = None,
    show_min: bool = True,
    show_max: bool = True,
    show_extrema: bool | None = None,
) -> None:
    if df is None or df.empty:
        raise ValueError("Ionosonde DataFrame is empty")

    if time_col not in df.columns or value_col not in df.columns:
        raise ValueError(
            f"Ionosonde DataFrame must contain '{time_col}' and '{value_col}'"
        )

    if show_extrema is not None:
        show_min = show_extrema
        show_max = show_extrema

    data = df.copy()
    data[time_col] = pd.to_datetime(data[time_col], errors="coerce")
    data[value_col] = pd.to_numeric(data[value_col], errors="coerce")
    data = data.dropna(subset=[time_col, value_col]).reset_index(drop=True)

    if data.empty:
        raise ValueError(f"Ionosonde column '{value_col}' has no valid values")

    if x_as_hours:
        x = data[time_col].dt.hour + data[time_col].dt.minute / 60.0
    else:
        x = data[time_col]

    y = data[value_col]

    label = value_label or value_col

    ax.plot(
        x,
        y,
        color=color,
        linewidth=linewidth,
    )

    if show_min:
        min_idx = y.idxmin()
        ax.scatter(
            x.iloc[min_idx],
            y.iloc[min_idx],
            color="blue",
            marker="v",
            s=90,
            zorder=5,
            label=f"min = {y.iloc[min_idx]:.2f}",
        )

    if show_max:
        max_idx = y.idxmax()
        ax.scatter(
            x.iloc[max_idx],
            y.iloc[max_idx],
            color="red",
            marker="^",
            s=90,
            zorder=5,
            label=f"max = {y.iloc[max_idx]:.2f}",
        )

    y_nonan = y.dropna()
    if not y_nonan.empty:
        (yl0, yl1), yticks = auto_ylim_and_ticks(y_nonan)
        ax.set_ylim(yl0, yl1)
        ax.set_yticks(yticks)

    ax.set_ylabel(ylabel or label, fontweight="bold")
    style_axes(ax)

    if show_min or show_max:
        ax.legend(loc='upper right')


def _plot_comparison_panel(ax, station_frames, value_col, ylabel, show_extrema):
    colors = plt.get_cmap("tab10").colors
    line_styles = ("-", "--", "-.", ":")
    lines = {}
    panel_values = []
    for index, (station, frame) in enumerate(station_frames.items()):
        data = frame.dropna(subset=["datetime"]).drop_duplicates("datetime", keep="last")
        values = pd.to_numeric(data.set_index("datetime")[value_col], errors="coerce")
        values = values.replace([float("inf"), -float("inf")], float("nan")).sort_index()
        observed = values.dropna()
        if observed.empty:
            continue

        # A missing stretch must not connect the measurements on either side.
        steps = values.index.to_series().diff()
        gap_ends = steps.index[steps > timedelta(minutes=30)]
        breaks = gap_ends - timedelta(seconds=1)
        values = values.reindex(values.index.union(breaks))

        color = colors[index % len(colors)]
        line, = ax.plot(
            values.index, values, label=station, color=color,
            linestyle=line_styles[(index // len(colors)) % len(line_styles)],
            marker=".", markersize=3,
        )
        lines[station] = line
        panel_values.append(observed)

        if show_extrema:
            ax.scatter(observed.idxmin(), observed.min(), marker="v", color=color, zorder=5)
            ax.scatter(observed.idxmax(), observed.max(), marker="^", color=color, zorder=5)

    if panel_values:
        limits, ticks = auto_ylim_and_ticks(pd.concat(panel_values))
        ax.set_yticks(ticks)
        ax.set_ylim(limits)
    else:
        ax.text(0.5, 0.5, "No data", transform=ax.transAxes, ha="center", va="center")

    ax.set_ylabel(ylabel, fontweight="bold")
    style_axes(ax)
    return lines


@logged_stage("plot", entry=True)
def plot_ionosonde(
    df: pd.DataFrame | Mapping[str, pd.DataFrame],
    save_dir: str = os.path.join("files", "graphs"),
    *,
    show_min: bool = True,
    show_max: bool = True,
    show_extrema: bool | None = None,
    start_datetime: str | None = None,
    end_datetime: str | None = None,
) -> plt.Figure:
    """Plot ΔfoF2 and ΔhmF2 for one station or compare a mapping of station codes to frames."""
    comparison = isinstance(df, Mapping)
    use_exact_range = start_datetime is not None or end_datetime is not None
    if use_exact_range:
        if start_datetime is None or end_datetime is None:
            raise ValueError("Pass both start_datetime and end_datetime.")
        start_dt, end_dt = validate_datetime_range(start_datetime, end_datetime)

    if comparison:
        station_frames = {}
        for station, frame in df.items():
            if frame.empty:
                continue
            if use_exact_range:
                frame = filter_dataframe_by_datetime_range(frame, start_dt, end_dt)
            else:
                frame = frame.assign(datetime=pd.to_datetime(frame["datetime"], errors="coerce"))
            if not frame.empty:
                station_frames[station] = frame
        if not station_frames:
            raise ValueError("Ionosonde comparison has no points in the selected datetime range.")
    elif use_exact_range:
        df = filter_dataframe_by_datetime_range(df, start_dt, end_dt)
        if df is None or df.empty:
            raise ValueError("Ionosonde data has no points in the selected datetime range.")

    fig, axes = plt.subplots(
        nrows=3,
        ncols=1,
        figsize=(18, 12),
        sharex=True,
        layout="constrained" if comparison else None,
    )

    series = [
        ("dfoF2", "ΔfoF2, MHz"),
        ("dfoF2p", "ΔfoF2, %"),
        ("dhmF2", "ΔhmF2, km"),
    ]

    panel_letters = panel_labels(len(axes))
    station_lines = {}

    for i, (ax, (col, ylabel)) in enumerate(zip(axes, series)):
        if comparison:
            station_lines.update(
                _plot_comparison_panel(ax, station_frames, col, ylabel, show_extrema)
            )
        else:
            plot_ionosonde_series_on_ax(
                ax,
                df,
                time_col="datetime",
                value_col=col,
                value_label=ylabel,
                x_as_hours=not use_exact_range,
                color="black",
                ylabel=ylabel,
                show_min=show_min,
                show_max=show_max,
                show_extrema=show_extrema,
            )

        ax.axhline(0, color="0.35", linewidth=1.0, zorder=1.8)
        ax.set_title(panel_letters[i], loc="left", x=0.0125, y=0.8, weight="bold")
        ax.tick_params(axis="x", labelbottom=ax is axes[-1], pad=20)

    if use_exact_range or comparison:
        locator = mdates.AutoDateLocator(minticks=4, maxticks=9)
        formatter = DateFormatter("%H:%M\n%d %b", tz="UTC")
        for ax in axes:
            if use_exact_range:
                ax.set_xlim(pd.Timestamp(start_dt), pd.Timestamp(end_dt))
            ax.xaxis.set_major_locator(locator)
            ax.xaxis.set_major_formatter(formatter)
        axes[-1].set_xlabel("Date and time, UT", fontweight="bold")
    else:
        day_start = pd.to_datetime(df["datetime"]).min().normalize()
        hours = list(range(0, 25, 3))
        for ax in axes:
            ax.set_xlim(0, 24)
            ax.set_xticks(
                hours,
                [(day_start + pd.Timedelta(hours=h)).strftime("%H:%M\n%d %b") for h in hours],
            )
        axes[-1].set_xlabel("Time, UT", fontweight="bold")

    if comparison:
        if not station_lines:
            plt.close(fig)
            raise ValueError("Ionosonde comparison has no valid values to plot.")
        plotted_stations = [station for station in station_frames if station in station_lines]
        fig.suptitle("Ionosonde comparison", fontweight="bold")
        fig.legend(
            handles=[station_lines[station] for station in plotted_stations],
            loc="outside lower center",
            ncols=min(5, len(plotted_stations)),
            borderaxespad=0.15,
        )
        fig.align_ylabels(axes)
        station_suffix = re.sub(r"[^A-Za-z0-9_-]", "_", "_".join(plotted_stations))
        filename = f"ionosonde_{station_suffix}.png"
    else:
        fig.suptitle(format_ionosonde_title(df), fontweight="bold")
        align_ylabels(axes, left_x=-0.055, right_x=1.055)
        fig.subplots_adjust(hspace=0.5, top=0.92, bottom=0.1, left=0.12, right=0.96)
        filename = "ionosonde.png"

    os.makedirs(save_dir, exist_ok=True)
    save_path = os.path.join(save_dir, filename)

    fig.savefig(save_path, bbox_inches="tight", pad_inches=0.12)
    get_logger(__name__).info("Plot saved", extra={"event": "plot_saved", "context": {"path": save_path}})

    return fig
