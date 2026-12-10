from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from app.logging_config import get_logger, logged_stage
from app.simurg.gec_cache import GEC_FREQUENCIES, GEC_NORMALIZATIONS
from app.storage.timeseries import utc
from app.visualization.plot_settings import DPI
from app.visualization.plot_utils import (
    auto_ylim_and_ticks,
    panel_labels,
    plot_timeseries_on_ax,
    set_time_ticks_with_end,
    style_axes,
)


@logged_stage("plot", entry=True)
def plot_gec_timeseries(
    data: pd.DataFrame,
    sources: Sequence[str],
    save_dir: str | Path = Path("files/graphs"),
    *,
    normalization: str | None = None,
    start_datetime: str | datetime | None = None,
    end_datetime: str | datetime | None = None,
) -> plt.Figure:
    """Draw one GEC panel per source on shared time and value scales."""
    if not sources:
        raise ValueError("Select at least one GEC source.")
    if data is None or data.empty:
        raise ValueError("GEC data is empty.")
    if missing := [name for name in ("datetime", *sources) if name not in data]:
        raise ValueError(f"GEC data is missing columns: {', '.join(missing)}")
    labels = panel_labels(len(sources))
    normalization = normalization or data.attrs.get("normalization", "gec_tec")
    units = GEC_NORMALIZATIONS.get(normalization, "GECu")

    times = pd.to_datetime(data["datetime"], utc=True, errors="coerce")
    start = utc(start_datetime) if start_datetime is not None else times.min()
    end = utc(end_datetime) if end_datetime is not None else times.max()
    if start > end:
        raise ValueError("end_datetime must be greater than or equal to start_datetime.")
    frame = data.assign(datetime=times).loc[times.between(start, end)].sort_values("datetime")
    if frame.empty:
        raise ValueError("GEC data has no timestamps in the selected UTC interval.")
    frame.attrs["frequency_policies"] = {
        **{source: GEC_FREQUENCIES[source] for source in sources if source in GEC_FREQUENCIES},
        **data.attrs.get("frequency_policies", {}),
    }

    values = frame[list(sources)].apply(pd.to_numeric, errors="coerce").to_numpy(
        dtype=float, na_value=np.nan
    )
    y_limits, y_ticks = auto_ylim_and_ticks(pd.Series(values[np.isfinite(values)]))
    if start == end:
        padding = pd.Timedelta(minutes=30)
        start, end = start - padding, end + padding

    fig, panels = plt.subplots(
        len(sources),
        1,
        figsize=(18, max(4.5, 4 * len(sources))),
        sharex=True,
        sharey=True,
        squeeze=False,
        layout="constrained",
        facecolor="white",
    )
    axes = panels[:, 0]
    for ax, source, label in zip(axes, sources, labels):
        plot_timeseries_on_ax(
            ax,
            frame,
            time_col="datetime",
            value_col=source,
            color="black",
            linewidth=1.5,
            isolated_markers_only=True,
        )
        ax.set_ylabel(units, fontweight="bold", fontsize=30)
        ax.set_facecolor("white")
        style_axes(ax)
        ax.set_axisbelow(True)
        ax.grid(True, which="major", axis="both", color="#c0c0c0", linewidth=0.75, alpha=1)
        ax.tick_params(axis="x", pad=20, labelbottom=True, labelsize=28)
        ax.tick_params(axis="y", labelsize=28)
        text_style = {
            "transform": ax.transAxes,
            "va": "top",
            "fontweight": "bold",
            "fontsize": 30,
            "bbox": {"facecolor": "white", "edgecolor": "none", "alpha": 0.85, "pad": 1},
        }
        ax.text(0.0125, 0.97, label, ha="left", **text_style)
        ax.text(0.98, 0.90, source.upper(), ha="right", **text_style)

    axis = axes[-1]
    axis.set_yticks(y_ticks)
    axis.set_ylim(*y_limits)
    axis.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M\n%d %b", tz="UTC"))
    ticks = mdates.AutoDateLocator(tz="UTC", minticks=4, maxticks=9)
    set_time_ticks_with_end(axis, (start, end), ticks)
    axis.set_xlabel("UTC", fontweight="bold", fontsize=30)
    fig.suptitle(f"GEC {normalization}", fontsize=30)
    fig.align_ylabels(axes)

    path = Path(save_dir) / f"GEC_{normalization}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=DPI, bbox_inches="tight", pad_inches=0.12)
    get_logger(__name__).info(
        "Plot saved", extra={"event": "plot_saved", "context": {"path": str(path)}}
    )
    return fig
