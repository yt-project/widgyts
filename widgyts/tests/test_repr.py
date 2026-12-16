"""Tests for the rich HTML reprs and the IPython extension."""

import base64
import io
import re
import subprocess
import sys

import numpy as np
import pytest
from yt.testing import fake_amr_ds, fake_particle_ds, fake_random_ds

from widgyts import container_html, dataset_html
from widgyts._ipython import disable_rich_repr, enable_rich_repr
from widgyts.image_canvas import (
    WidgytsViewer,
    disable_png_fallback,
    display_yt,
    enable_png_fallback,
)


@pytest.fixture
def ds():
    return fake_amr_ds(fields=["density"], units=["g/cm**3"])


def test_dataset_repr_does_not_build_index(ds):
    out = dataset_html(ds)
    assert getattr(ds, "_instantiated_index", None) is None
    assert "Index not loaded" in out
    assert "<svg" in out
    assert "Parameters" not in out or "<details" in out


def test_dataset_repr_with_index(ds):
    _ = ds.index
    out = dataset_html(ds)
    assert "On-disk fields" in out
    assert "density" in out
    assert f"{ds.index.num_grids:,} grids" in out
    assert "levels 0–" in out


def test_particle_dataset_repr():
    pds = fake_particle_ds()
    _ = pds.index
    out = dataset_html(pds)
    assert "particle types" in out
    assert "4,096" in out


@pytest.mark.parametrize(
    "make, kind",
    [
        (lambda ds: ds.r[0.1:0.4, 0.2:0.9, :], "region"),
        (lambda ds: ds.sphere("c", 0.2), "sphere"),
        (lambda ds: ds.r[:, :, 0.5], "slice"),
        (lambda ds: ds.ray([0.1, 0.1, 0.1], [0.9, 0.8, 0.7]), "ray"),
        (lambda ds: ds.ortho_ray(0, (0.3, 0.6)), "ortho_ray"),
        (lambda ds: ds.point([0.5, 0.5, 0.5]), "point"),
    ],
)
def test_container_repr_has_diagram(ds, make, kind):
    obj = make(ds)
    out = container_html(obj)
    assert obj._type_name == kind
    assert "<svg" in out, kind
    assert "No fields loaded yet" in out
    assert not obj.field_data  # repr must not read data


def _caption(out):
    return re.search(r"<figcaption>(.*?)</figcaption>", out).group(1)


@pytest.mark.parametrize(
    "make, plane",
    [
        (lambda ds: ds.r[0.1:0.4, 0.2:0.9, :], "x–y"),
        (lambda ds: ds.r[:, :, 0.49:0.51], "y–z"),
        (lambda ds: ds.ray([0.5, 0.5, 0.1], [0.5, 0.5, 0.9]), "y–z"),
        (lambda ds: ds.ortho_ray(2, (0.3, 0.6)), "y–z"),
        (lambda ds: ds.cutting([1, 1, 0], "c"), "x–y"),
        (lambda ds: ds.cutting([0, 0, 1], "c"), "y–z"),
    ],
)
def test_container_diagram_plane(ds, make, plane):
    assert f"{plane} plane" in _caption(container_html(make(ds)))


@pytest.mark.parametrize(
    "make, kind",
    [
        (
            lambda ds: ds.ellipsoid("c", 0.3, 0.2, 0.1, np.array([1.0, 1, 0]), 0.3),
            "ellipsoid",
        ),
        (lambda ds: ds.disk("c", [1, 0, 1], 0.3, 0.05), "disk"),
        (lambda ds: ds.covering_grid(1, [0.25] * 3, [16] * 3), "covering_grid"),
        (lambda ds: ds.arbitrary_grid([0.0] * 3, [0.5] * 3, [8] * 3), "arbitrary_grid"),
        (lambda ds: ds.index.grids[3], "grid"),
        (lambda ds: ds.proj(("gas", "density"), 2), "projection along z"),
    ],
)
def test_more_container_diagrams(ds, make, kind):
    out = container_html(make(ds))
    assert "<svg" in out
    assert _caption(out).startswith(kind)


def test_tilted_shapes_are_outlines_not_circles(ds):
    out = container_html(ds.disk("c", [1, 0, 1], 0.3, 0.05))
    assert "<polygon" in out
    assert "<ellipse" not in out


@pytest.mark.parametrize(
    "op, name, masks",
    [
        ("__and__", "intersection", 1),
        ("__or__", "union", 0),
        ("__sub__", "difference", 1),
        ("__xor__", "symmetric difference", 2),
    ],
)
def test_boolean_diagrams(ds, op, name, masks):
    reg, sp = ds.r[0.1:0.4, 0.2:0.9, :], ds.sphere("c", 0.2)
    out = container_html(getattr(reg, op)(sp))
    assert _caption(out).startswith(f"{name} of 2 objects")
    assert out.count("<mask ") == masks
    assert "YTRegion" in out and "YTSphere" in out


def test_intersection_container_is_masked(ds):
    reg, sp = ds.r[0.1:0.4, 0.2:0.9, :], ds.sphere("c", 0.2)
    assert "<mask " in container_html(ds.intersection([reg, sp]))
    assert "<mask " not in container_html(ds.union([reg, sp]))


def test_data_source_shown(ds):
    reg = ds.r[0.1:0.4, 0.2:0.9, :]
    out = container_html(ds.sphere("c", 0.3, data_source=reg))
    assert "<th>data_source</th>" in out
    assert "dashed: data source" in _caption(out)
    plain = container_html(ds.sphere("c", 0.3))
    assert "data_source" not in plain


def test_implicit_data_sources_hidden(ds):
    for obj in (
        ds.covering_grid(1, [0.25] * 3, [16] * 3),
        ds.sphere("c", 0.2).cut_region(["obj['gas', 'density'] > 0.5"]),
    ):
        assert "data_source" not in container_html(obj)


def test_grid_patch_rows(ds):
    g = ds.index.grids[3]
    out = container_html(g)
    assert "<th>level</th>" in out
    assert " × ".join(str(int(v)) for v in g.ActiveDimensions) in out


def test_container_repr_lists_loaded_fields(ds):
    sp = ds.sphere("c", 0.2)
    sp["gas", "density"]
    out = container_html(sp)
    assert "Fields" in out
    assert "gas, density" in out
    assert "g/cm**3" in out
    assert "MiB" in out


def test_container_repr_uses_yt_extrema_cache(ds):
    sp = ds.sphere("c", 0.2)
    lo, hi = sp.min("density"), sp.max("density")
    assert not sp.field_data
    out = container_html(sp)
    assert "gas, density" in out
    assert "not in memory" in out
    assert f"{float(lo):.3e}" in out
    assert f"{float(hi):.4g}" in out
    assert not sp.field_data


def test_container_repr_range_memo_tracks_reloads(ds):
    sp = ds.sphere("c", 0.2)
    sp["gas", "density"]
    first = container_html(sp)
    sp.field_data["gas", "density"] = sp["gas", "density"] * 0 + 7
    out = container_html(sp)
    assert out != first
    assert "7 … 7" in out


def test_container_repr_selection_grid(ds):
    sp = ds.sphere("c", 0.2)
    assert "Selection" not in container_html(sp)
    sp["gas", "density"]
    out = container_html(sp)
    assert "Selection" in out
    assert f"{sp.size:,}" in out
    assert f"{len(sp._chunk_info):,} <span class='yt-muted'>levels" in out


def test_container_repr_selection_particles():
    pds = fake_particle_ds(npart=512)
    ad = pds.all_data()
    ad["all", "particle_mass"]
    out = container_html(ad)
    assert "data files" in out


def test_ipython_formatter_roundtrip(ds):
    IPython = pytest.importorskip("IPython")
    from IPython.core.interactiveshell import InteractiveShell

    ip = InteractiveShell.instance()
    try:
        enable_rich_repr(ip)
        fmt, _ = ip.display_formatter.format(ds)
        assert "yt-repr" in fmt["text/html"]
        fmt, _ = ip.display_formatter.format(ds.sphere("c", 0.1))
        assert "YTSphere" in fmt["text/html"]
        disable_rich_repr(ip)
        fmt, _ = ip.display_formatter.format(ds)
        assert "text/html" not in fmt
    finally:
        disable_rich_repr(ip)
        InteractiveShell.clear_instance()
    assert IPython


def test_import_enables_rich_repr_in_ipython():
    pytest.importorskip("IPython")
    code = """
from IPython.core.interactiveshell import InteractiveShell
from yt.testing import fake_amr_ds

ip = InteractiveShell.instance()
ds = fake_amr_ds(fields=["density"], units=["g/cm**3"])
assert "text/html" not in ip.display_formatter.format(ds)[0]
import widgyts
assert "yt-repr" in ip.display_formatter.format(ds)[0]["text/html"]
widgyts.disable_rich_repr()
assert "text/html" not in ip.display_formatter.format(ds)[0]
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_viewer_mimebundle_has_png_fallback():
    ds = fake_random_ds(16, fields=["density"], units=["g/cm**3"])
    viewer = display_yt(ds.r[:, :, 0.5], ("gas", "density"))
    assert isinstance(viewer, WidgytsViewer)
    bundle = viewer._repr_mimebundle_()
    assert "application/vnd.jupyter.widget-view+json" in bundle
    png = base64.b64decode(bundle["image/png"])
    assert png.startswith(b"\x89PNG")
    viewer.include_png = False
    assert "image/png" not in viewer._repr_mimebundle_()


def test_png_fallback_global_switch():
    ds = fake_random_ds(16, fields=["density"], units=["g/cm**3"])
    viewer = display_yt(ds.r[:, :, 0.5], ("gas", "density"))
    try:
        disable_png_fallback()
        assert "image/png" not in viewer._repr_mimebundle_()
        viewer.include_png = True
        assert "image/png" in viewer._repr_mimebundle_()
        enable_png_fallback()
        viewer.include_png = None
        assert "image/png" in viewer._repr_mimebundle_()
    finally:
        enable_png_fallback()


def test_png_orientation():
    """A field that increases with y must be brighter at the top of the PNG."""
    from matplotlib import image

    ds = fake_random_ds(16, fields=["density"], units=["g/cm**3"])
    slc = ds.r[:, :, 0.5]
    viewer = display_yt(slc, ("gas", "density"))
    canvas = viewer.canvas
    vmm = canvas.variable_mesh_model
    vmm.field_values[0].array = (vmm._py + 0.01 * vmm._px).tobytes()
    canvas.min_val, canvas.max_val, canvas.is_log = 0.0, 1.0, False
    canvas.colormap_name = "gray"
    canvas.frb_model.view_center = (0.5, 0.5)
    canvas.frb_model.view_width = (1.0, 1.0)
    img = image.imread(io.BytesIO(canvas.to_png()))[..., 0]
    assert img[5, :].mean() > img[-5, :].mean()  # top brighter than bottom
    assert img[:, -5].mean() > img[:, 5].mean()  # slight x gradient, right > left
    assert np.isfinite(img).all()


def test_level_map_nested_and_subpixel():
    from widgyts._repr import _level_map

    lo, hi = np.zeros(2), np.ones(2)
    gle = np.array([[0.0, 0.0], [0.25, 0.25], [0.5, 0.5], [0.9001, 0.9001]])
    gre = np.array([[1.0, 1.0], [0.75, 0.75], [0.625, 0.625], [0.9002, 0.9002]])
    levels = np.array([0, 1, 2, 3])
    lmap = _level_map(gle, gre, levels, lo, hi, (8, 8))
    assert lmap[0, 0] == 0
    assert lmap[2, 2] == 1 and lmap[5, 5] == 1
    assert lmap[4, 4] == 2  # finest level wins where nested
    assert lmap[7, 7] == 3  # sub-pixel grid still marks its pixel
    assert (lmap >= 0).all()


def test_level_map_scales_to_many_grids():
    """200k grids and 30 levels: fast, and output size independent of N."""
    import time

    from widgyts._repr import _level_map, _level_map_png, _level_rgba

    rng = np.random.default_rng(0)
    n = 200_000
    levels = rng.integers(0, 30, n)
    size = 0.5**levels
    gle = rng.random((n, 2)) * (1 - size[:, None])
    gre = gle + size[:, None]
    t0 = time.perf_counter()
    lmap = _level_map(gle, gre, levels, np.zeros(2), np.ones(2), (360, 360))
    png = _level_map_png(lmap, _level_rgba(30))
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0, elapsed
    # Random noise is the worst case for PNG; real hierarchies are far smaller.
    assert len(png) < 150_000  # base64; bounded by pixels, not grid count


def test_hierarchy_parts_are_cached_per_index(ds):
    import gc
    import weakref

    from widgyts import _repr

    assert getattr(ds, "_instantiated_index", None) is None
    dataset_html(ds)  # before the index exists nothing is cached
    index = ds.index
    assert index not in _repr._HIERARCHY_CACHE
    first = dataset_html(ds)
    entry = _repr._HIERARCHY_CACHE[index]
    assert set(entry) == {"svg", "extents"}
    entry["svg"] = "<!-- cached -->"
    assert "<!-- cached -->" in dataset_html(ds)  # served from the cache
    assert first != dataset_html(ds)

    # The cache must not keep the index (or dataset) alive.
    ref = weakref.ref(index)
    del index, entry
    ds._instantiated_index = None
    gc.collect()
    assert ref() is None
