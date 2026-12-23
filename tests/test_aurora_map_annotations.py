import cartopy.crs as ccrs
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from cartopy.mpl.geoaxes import GeoAxes
from matplotlib.offsetbox import AnchoredOffsetbox, TextArea
from matplotlib.text import Annotation, Text
from shapely.geometry import LineString, box

from app.visualization import geo_utils
from app.visualization.aurora_map_annotations import (
    GeomagneticLabels,
    GeomagneticLine,
    _place_label,
)
from app.visualization.aurora_map_plotter import plot_aurora_observations_on_ax


@pytest.mark.parametrize("show_legend", [False, True])
@pytest.mark.parametrize("show_labels", [False, True])
def test_aurora_legend_and_map_labels_are_independent(monkeypatch, show_legend, show_labels):
    monkeypatch.setattr(GeoAxes, "add_feature", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        geo_utils.ppigrf,
        "igrf",
        lambda lon, lat, height, date: (
            np.ones_like(lat), np.zeros_like(lat), -2 * np.tan(np.deg2rad(lat))
        ),
    )
    time = pd.Timestamp("2026-01-19")
    observations = pd.DataFrame(
        {"date": [time], "lon": [15], "lat": [52], "colors": ["Green;Red"]}
    )
    fig, ax = plt.subplots(figsize=(8, 5), subplot_kw={"projection": ccrs.PlateCarree()})
    try:
        plot_aurora_observations_on_ax(
            ax, observations, time=time, geomagnetic_levels=[33, 40, 50, 60, 85],
            show_terminator=False, legend_fontsize=12,
            show_legend=show_legend, show_geomagnetic_labels=show_labels,
        )
        fig.canvas.draw()
        legends = ax.findobj(AnchoredOffsetbox)
        overlays = ax.findobj(GeomagneticLabels)
        assert bool(legends) == show_legend
        assert bool(overlays) == show_labels
        assert ax.collections[0].get_visible() != show_labels
        assert len(ax.patches) == 2  # Both observation sectors are always drawn.
        if show_legend:
            renderer = fig.canvas.get_renderer()
            entries = {entry.get_text(): entry.get_window_extent(renderer)
                       for entry in legends[0].findobj(TextArea)}
            assert list(entries) == [
                "Geomagnetic:", "+33°", "+40°", "+50°", "+60°", "Aurora observations",
            ]
            assert entries["+33°"].y0 == entries["+40°"].y0 == entries["+50°"].y0
            assert entries["+33°"].x0 == pytest.approx(entries["+60°"].x0)
            assert entries["+33°"].y0 > entries["+60°"].y0 > entries["Aurora observations"].y0
    finally:
        plt.close(fig)


def test_aurora_uses_inline_positions_or_callouts_for_short_fragments():
    frame = box(0, 0, 100, 100)
    long_fragment = LineString([(0, 50), (100, 50)])
    short_fragment = LineString([(0, 1), (2, 0)])
    anchor, center, bounds = _place_label(long_fragment, frame, 12, 8, [])
    assert anchor == center
    assert long_fragment.difference(bounds).geom_type == "MultiLineString"
    anchor, center, bounds = _place_label(short_fragment, frame, 12, 8, [bounds])
    assert anchor != center
    assert frame.covers(bounds)


def test_map_labels_fit_the_exported_image_and_use_callouts(tmp_path, monkeypatch):
    rendered = []
    original_draw = Annotation.draw

    def record_draw(self, renderer):
        original_draw(self, renderer)
        rendered.append((
            self.get_text(), self.arrow_patch, Text.get_window_extent(self, renderer),
        ))

    monkeypatch.setattr(Annotation, "draw", record_draw)
    fig, ax = plt.subplots(figsize=(5, 3))
    try:
        ax.set(xlim=(0, 100), ylim=(0, 100))
        frame = box(0, 0, 100, 100)
        fragments = [LineString([(0, 1), (2, 0)]), LineString([(0, 50), (100, 50)])]
        ax.add_artist(GeomagneticLabels([GeomagneticLine(30, "--", fragments)], frame, None))
        file = tmp_path / "aurora.png"
        fig.savefig(file, dpi=220)
        assert [label for label, _, _ in rendered] == ["+30°", "+30°"]
        assert [arrow is not None for _, arrow, _ in rendered] == [True, False]
        # Compare export-space text bounds to the axes at the same DPI.
        fig.set_dpi(220)
        for _, _, bbox in rendered:
            assert ax.bbox.contains(bbox.x0, bbox.y0)
            assert ax.bbox.contains(bbox.x1, bbox.y1)
        assert file.stat().st_size > 0
    finally:
        plt.close(fig)
