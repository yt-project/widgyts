"""Static HTML representations of yt datasets and data objects.

These follow the pattern used by xarray, pandas and dask: a self-contained
HTML + CSS + inline SVG fragment returned from a ``text/html`` formatter.

Design rules:

* **Never trigger I/O or index construction.**  Displaying ``ds`` must be as
  cheap as printing it.  Anything that needs the index (field lists, grid
  hierarchy) is shown only if ``ds.index`` has already been built, and data
  container summaries only describe fields already in ``field_data``.
* **No JavaScript.**  Collapsible sections use ``<details>``, so the output
  renders the same in JupyterLab, Notebook 7, VS Code, Colab, nbviewer,
  GitHub and Sphinx (nbsphinx / myst-nb), and survives a kernel restart.
* **Theme aware.**  Colors come from JupyterLab's ``--jp-*`` CSS variables with
  fallbacks, and SVG strokes use ``currentColor``.
"""

from __future__ import annotations

import base64
import html
import io
import uuid
import weakref

import numpy as np

_MAX_PARAMS = 200
# Above this many grids, draw a rasterized "finest level" map instead of one
# SVG rect per grid: output size and render cost stay constant no matter how
# large the hierarchy is (FLASH/Enzo runs routinely have 10^4-10^6 grids).
_VECTOR_GRID_LIMIT = 250
# Show an inset zoomed on the finest level when it spans less than this
# fraction of the domain width.
_INSET_FRACTION = 0.12
# Collapse the per-level table beyond this many levels.
_MAX_LEVEL_ROWS_OPEN = 10
_MAX_INSET_ZOOM = 40
_MAX_MINMAX_SIZE = 10_000_000
_SVG_SIZE = 180


_CSS = """
<style>
.yt-repr {
  --yt-fg: var(--jp-content-font-color0, inherit);
  --yt-fg-muted: var(--jp-content-font-color2, #777);
  --yt-border: var(--jp-border-color2, #ddd);
  --yt-bg-alt: var(--jp-layout-color2, rgba(127,127,127,0.08));
  --yt-accent: var(--jp-brand-color1, #2a6ebb);
  font-family: var(--jp-content-font-family, sans-serif);
  font-size: var(--jp-content-font-size1, 13px);
  color: var(--yt-fg);
  max-width: 980px;
  line-height: 1.4;
}
.yt-repr .yt-header { display: flex; gap: 0.6em; align-items: baseline;
  border-bottom: 1px solid var(--yt-border); padding-bottom: 4px;
  margin-bottom: 6px; flex-wrap: wrap; }
.yt-repr .yt-cls { font-weight: 600; }
.yt-repr .yt-name { font-family: var(--jp-code-font-family, monospace); }
.yt-repr .yt-muted { color: var(--yt-fg-muted); }
.yt-repr .yt-body { display: flex; gap: 18px; flex-wrap: wrap;
  align-items: flex-start; }
.yt-repr .yt-main { flex: 1 1 420px; min-width: 0; }
.yt-repr .yt-diagram { flex: 0 0 auto; text-align: center; }
.yt-repr .yt-diagram figcaption { font-size: 0.85em;
  color: var(--yt-fg-muted); max-width: 220px; }
.yt-repr table { border-collapse: collapse; margin: 2px 0 6px 0; }
.yt-repr th, .yt-repr td { text-align: left; padding: 1px 10px 1px 0;
  vertical-align: top; border: none; background: none; }
.yt-repr th { color: var(--yt-fg-muted); font-weight: normal;
  white-space: nowrap; }
.yt-repr td.yt-num { font-family: var(--jp-code-font-family, monospace);
  text-align: right; }
.yt-repr code { font-family: var(--jp-code-font-family, monospace);
  font-size: 0.95em; background: none; padding: 0; }
.yt-repr details { margin: 2px 0; }
.yt-repr summary { cursor: pointer; font-weight: 600; padding: 1px 0; }
.yt-repr summary .yt-muted { font-weight: normal; }
.yt-repr details > div { padding-left: 14px; }
.yt-repr .yt-chip { display: inline-block; border: 1px solid var(--yt-border);
  border-radius: 3px; padding: 0 4px; margin: 1px 2px;
  font-family: var(--jp-code-font-family, monospace); font-size: 0.9em; }
.yt-repr .yt-hint { color: var(--yt-fg-muted); font-style: italic; }
.yt-repr svg text { fill: currentColor; font-size: 10px; }
</style>
"""


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _e(obj) -> str:
    return html.escape(str(obj))


def _fmt_num(v) -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return _e(v)
    if v == 0:
        return "0"
    if 1e-3 <= abs(v) < 1e5:
        return f"{v:.4g}"
    return f"{v:.3e}"


def _fmt_bytes(n) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _fmt_quantity(q) -> str:
    """Format a unyt quantity or array compactly, e.g. ``[0, 0, 0] code_length``."""
    units = getattr(q, "units", None)
    vals = np.atleast_1d(np.asarray(getattr(q, "d", q)))
    if vals.size == 1:
        body = _fmt_num(vals[0])
    elif vals.size <= 6:
        body = "[" + ", ".join(_fmt_num(v) for v in vals) + "]"
    else:
        body = f"array of {vals.size}"
    if units is not None and str(units) != "dimensionless":
        return f"{_e(body)} <span class='yt-muted'>{_e(units)}</span>"
    return _e(body)


def _nice(ds, q):
    """Express a length in the smallest sensible physical unit, if possible."""
    try:
        unit = ds.get_smallest_appropriate_unit(q.max())
        return q.to(unit)
    except Exception:
        return q


def _nice_like(ds, q, ref):
    """Convert ``q`` to the unit ``_nice`` picks for ``ref``."""
    try:
        return q.to(_nice(ds, ref).units)
    except Exception:
        return q


def _row(label, value_html) -> str:
    return f"<tr><th>{_e(label)}</th><td>{value_html}</td></tr>"


def _table(rows) -> str:
    rows = [r for r in rows if r]
    return "<table>" + "".join(rows) + "</table>" if rows else ""


def _section(title, body, count=None, open_=False) -> str:
    n = f" <span class='yt-muted'>({count})</span>" if count is not None else ""
    o = " open" if open_ else ""
    return f"<details{o}><summary>{_e(title)}{n}</summary><div>{body}</div></details>"


def _wrap(header, main, diagram="") -> str:
    uid = uuid.uuid4().hex[:8]
    return (
        f"{_CSS}<div class='yt-repr' id='yt-repr-{uid}'>"
        f"<div class='yt-header'>{header}</div>"
        f"<div class='yt-body'><div class='yt-main'>{main}</div>{diagram}</div>"
        "</div>"
    )


# Per-index cache for the parts of the repr derived from the grid hierarchy
# (the diagram and the per-level extents), which dominate the cost for large
# hierarchies and cannot change once the index is built.  Keyed weakly on the
# index object, so entries vanish with their dataset; values are plain
# strings, so the cache never keeps an index or dataset alive.
_HIERARCHY_CACHE: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _cached(index, key, compute):
    try:
        entry = _HIERARCHY_CACHE.setdefault(index, {})
    except TypeError:  # not weak-referenceable; just compute
        return compute()
    if key not in entry:
        entry[key] = compute()
    return entry[key]


def _index_loaded(ds) -> bool:
    return getattr(ds, "_instantiated_index", None) is not None


# --------------------------------------------------------------------------
# SVG diagrams
# --------------------------------------------------------------------------


class _Canvas:
    """Maps a 2D window in code units onto an SVG of bounded size."""

    def __init__(self, lo, hi, size=_SVG_SIZE, pad=22):
        lo = np.asarray(lo, dtype="f8")
        hi = np.asarray(hi, dtype="f8")
        width = np.where(hi - lo > 0, hi - lo, 1.0)
        self.lo, self.width = lo, width
        aspect = width[1] / width[0]
        if aspect >= 1:
            self.h, self.w = size, max(size / aspect, 30)
        else:
            self.w, self.h = size, max(size * aspect, 30)
        self.pad = pad
        self.parts: list[str] = []

    def x(self, v):
        return self.pad + (v - self.lo[0]) / self.width[0] * self.w

    def y(self, v):  # SVG y grows downwards; physics y grows upwards
        return self.pad + self.h - (v - self.lo[1]) / self.width[1] * self.h

    def rect(self, lo, hi, **attrs):
        x0, x1 = sorted((self.x(lo[0]), self.x(hi[0])))
        y0, y1 = sorted((self.y(lo[1]), self.y(hi[1])))
        self.parts.append(
            f"<rect x='{x0:.1f}' y='{y0:.1f}' width='{max(x1 - x0, 0.5):.1f}' "
            f"height='{max(y1 - y0, 0.5):.1f}' {_attrs(attrs)}/>"
        )

    def circle(self, c, r, **attrs):
        rx = r / self.width[0] * self.w
        ry = r / self.width[1] * self.h
        self.parts.append(
            f"<ellipse cx='{self.x(c[0]):.1f}' cy='{self.y(c[1]):.1f}' "
            f"rx='{rx:.1f}' ry='{ry:.1f}' {_attrs(attrs)}/>"
        )

    def line(self, a, b, **attrs):
        self.parts.append(
            f"<line x1='{self.x(a[0]):.1f}' y1='{self.y(a[1]):.1f}' "
            f"x2='{self.x(b[0]):.1f}' y2='{self.y(b[1]):.1f}' {_attrs(attrs)}/>"
        )

    def image(self, lo, hi, png_b64):
        x0, x1 = sorted((self.x(lo[0]), self.x(hi[0])))
        y0, y1 = sorted((self.y(lo[1]), self.y(hi[1])))
        self.parts.append(
            f"<image x='{x0:.1f}' y='{y0:.1f}' width='{x1 - x0:.1f}' "
            f"height='{y1 - y0:.1f}' preserveAspectRatio='none' "
            "style='image-rendering: pixelated' "
            f"href='data:image/png;base64,{png_b64}'/>"
        )

    def text(self, x, y, s, anchor="middle", rotate=None):
        rot = f" transform='rotate({rotate} {x:.1f} {y:.1f})'" if rotate else ""
        self.parts.append(
            f"<text x='{x:.1f}' y='{y:.1f}' text-anchor='{anchor}'{rot}>{_e(s)}</text>"
        )

    def axis_labels(self, xlabel, ylabel):
        self.text(self.pad + self.w / 2, self.pad + self.h + 14, xlabel)
        self.text(self.pad - 8, self.pad + self.h / 2, ylabel, rotate=-90)

    def render(self, caption) -> str:
        W, H = self.w + 2 * self.pad, self.h + 2 * self.pad
        svg = (
            f"<svg width='{W:.0f}' height='{H:.0f}' viewBox='0 0 {W:.0f} {H:.0f}' "
            "xmlns='http://www.w3.org/2000/svg' style='color: inherit'>"
            + "".join(self.parts)
            + "</svg>"
        )
        return (
            f"<figure class='yt-diagram' style='margin:0'>{svg}"
            f"<figcaption>{caption}</figcaption></figure>"
        )


def _attrs(attrs) -> str:
    return " ".join(f"{k.replace('_', '-')}='{v}'" for k, v in attrs.items())


def _axis_names(ds):
    try:
        return list(ds.coordinates.axis_order)
    except Exception:
        return ["x", "y", "z"]


def _code(arr):
    return np.asarray(arr.to("code_length").d, dtype="f8")


def _domain_canvas(ds, ix=0, iy=1):
    dle, dre = _code(ds.domain_left_edge), _code(ds.domain_right_edge)
    cv = _Canvas(dle[[ix, iy]], dre[[ix, iy]])
    names = _axis_names(ds)
    width = _nice(ds, ds.domain_width)
    cv.axis_labels(
        f"{names[ix]}: {_fmt_num(width[ix].d)} {width.units}",
        f"{names[iy]}: {_fmt_num(width[iy].d)} {width.units}",
    )
    return cv, dle, dre


def _level_rgba(nlev):
    """RGBA colors for levels 0..nlev-1 on a continuous scale (any depth)."""
    from matplotlib import colormaps

    cmap = colormaps["viridis"]
    return np.array([cmap(0.1 + 0.85 * lev / max(nlev - 1, 1)) for lev in range(nlev)])


def _hex(rgba) -> str:
    r, g, b = (int(round(255 * c)) for c in rgba[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def _level_map(gle, gre, levels, lo, hi, shape):
    """Finest refinement level covering each pixel of an x–y window.

    ``gle``/``gre`` are (N, 2) grid edges in code units and ``shape`` is the
    (nx, ny) pixel size of the window ``lo``–``hi``.  Each level is painted with
    a 2D difference array (four ``np.bincount`` scatters and two cumsums), so the
    cost is O(N + levels × pixels) with no Python loop over grids.  Grids
    smaller than a pixel still mark the pixel they fall in.  Returns an int
    array indexed ``[ix, iy]``; -1 where no grid covers the pixel.
    """
    nx, ny = shape
    width = np.where(hi - lo > 0, hi - lo, 1.0)
    fx0 = (gle[:, 0] - lo[0]) / width[0] * nx
    fx1 = (gre[:, 0] - lo[0]) / width[0] * nx
    fy0 = (gle[:, 1] - lo[1]) / width[1] * ny
    fy1 = (gre[:, 1] - lo[1]) / width[1] * ny
    keep = (fx1 > 0) & (fx0 < nx) & (fy1 > 0) & (fy0 < ny)
    i0 = np.clip(np.floor(fx0[keep]), 0, nx - 1).astype(np.intp)
    j0 = np.clip(np.floor(fy0[keep]), 0, ny - 1).astype(np.intp)
    i1 = np.maximum(np.clip(np.ceil(fx1[keep]), 1, nx).astype(np.intp), i0 + 1)
    j1 = np.maximum(np.clip(np.ceil(fy1[keep]), 1, ny).astype(np.intp), j0 + 1)
    lev = levels[keep]

    lmap = np.full((nx, ny), -1, dtype=np.int32)
    for level in np.unique(lev):  # ascending, so finer levels overwrite
        m = lev == level
        stride, size = ny + 1, (nx + 1) * (ny + 1)
        a0, a1, b0, b1 = i0[m] * stride, i1[m] * stride, j0[m], j1[m]
        diff = (
            np.bincount(a0 + b0, minlength=size)
            - np.bincount(a1 + b0, minlength=size)
            - np.bincount(a0 + b1, minlength=size)
            + np.bincount(a1 + b1, minlength=size)
        ).reshape(nx + 1, ny + 1)
        covered = diff.cumsum(axis=0).cumsum(axis=1)[:nx, :ny] > 0
        lmap[covered] = level
    return lmap


def _level_map_png(lmap, colors) -> str:
    """Base64 indexed-color PNG of a level map.

    One byte per pixel with a palette keeps the worst case (a noisy map of
    many levels) small; level 0 and uncovered pixels are transparent.
    """
    from PIL import Image  # a hard dependency of matplotlib

    idx = np.clip(lmap, 0, 255).astype(np.uint8)
    idx = idx.T[::-1]  # [ix, iy] -> image rows with y increasing upwards
    palette = np.zeros((256, 3), dtype=np.uint8)
    palette[: len(colors)] = np.round(np.asarray(colors)[:, :3] * 255)
    img = Image.fromarray(np.ascontiguousarray(idx), mode="P")
    img.putpalette(palette.ravel().tolist())
    img.info["transparency"] = 0
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True, transparency=0)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _draw_hierarchy(cv, gle, gre, levels, lo, hi, colors):
    """Draw grids into ``cv``: outlines when few, a level map when many."""
    in_view = (
        (gre[:, 0] > lo[0])
        & (gle[:, 0] < hi[0])
        & (gre[:, 1] > lo[1])
        & (gle[:, 1] < hi[1])
    )
    if in_view.sum() <= _VECTOR_GRID_LIMIT:
        for i in np.flatnonzero(in_view)[np.argsort(levels[in_view], kind="stable")]:
            lev = int(levels[i])
            if lev == 0:
                cv.rect(
                    gle[i],
                    gre[i],
                    fill="none",
                    stroke="currentColor",
                    stroke_opacity="0.25",
                    stroke_width="0.5",
                )
            else:
                c = _hex(colors[lev])
                cv.rect(
                    gle[i],
                    gre[i],
                    fill=c,
                    fill_opacity="0.15",
                    stroke=c,
                    stroke_width="0.7",
                )
        return "outlines"
    # 2 map pixels per SVG pixel keeps edges crisp on high-DPI screens.
    shape = (int(round(cv.w * 2)), int(round(cv.h * 2)))
    lmap = _level_map(gle, gre, levels, lo, hi, shape)
    cv.image(lo, hi, _level_map_png(lmap, colors))
    return "map"


def _legend(colors, max_level) -> str:
    if max_level < 1:
        return ""
    stops = ", ".join(_hex(colors[lev]) for lev in range(1, max_level + 1))
    if max_level == 1:
        stops = f"{stops}, {stops}"
    return (
        "<div style='display:flex; align-items:center; gap:4px; "
        "justify-content:center; font-size:0.85em' class='yt-muted'>"
        "<span>level 1</span>"
        f"<span style='display:inline-block; width:90px; height:8px; "
        f"border-radius:2px; background:linear-gradient(to right, {stops})'></span>"
        f"<span>{max_level}</span></div>"
    )


def _dataset_svg(ds) -> str:
    if _index_loaded(ds):
        return _cached(ds.index, "svg", lambda: _dataset_svg_uncached(ds))
    return _dataset_svg_uncached(ds)


def _dataset_svg_uncached(ds) -> str:
    if str(ds.geometry) not in ("cartesian", "Geometry.CARTESIAN"):
        return ""
    if ds.dimensionality < 2:
        return ""
    cv, dle, dre = _domain_canvas(ds)
    lo, hi = dle[:2], dre[:2]

    index = ds.index if _index_loaded(ds) else None
    if index is None or getattr(index, "grid_left_edge", None) is None:
        cv.rect(lo, hi, fill="none", stroke="currentColor", stroke_width=1.5)
        caption = " × ".join(str(int(d)) for d in ds.domain_dimensions) + " root cells"
        # Root grid lines, like dask's chunk diagram, when they are legible.
        nx, ny = (int(d) for d in ds.domain_dimensions[:2])
        for n, k in ((nx, 0), (ny, 1)):
            if 1 < n <= 64:
                for t in np.linspace(dle[k], dre[k], n + 1)[1:-1]:
                    a, b = lo.copy(), hi.copy()
                    a[k] = b[k] = t
                    cv.line(a, b, stroke="currentColor", stroke_opacity="0.15")
        if all(int(d) == 1 for d in ds.domain_dimensions):
            caption = "domain (particle or unstructured data)"
        if index is None:
            caption += " · index not loaded"
        return cv.render(_e(caption))

    levels = np.asarray(index.grid_levels).ravel().astype(np.int64)
    gle = _code(index.grid_left_edge)[:, :2]
    gre = _code(index.grid_right_edge)[:, :2]
    max_level = int(levels.max())
    colors = _level_rgba(max_level + 1)

    mode = _draw_hierarchy(cv, gle, gre, levels, lo, hi, colors)
    cv.rect(lo, hi, fill="none", stroke="currentColor", stroke_width=1.5)
    what = "grid outlines" if mode == "outlines" else "finest level along z"
    caption = f"{_e(what)} · {len(levels):,} grids, levels 0–{max_level}"

    figures = [cv.render(caption)]
    inset = _finest_inset(gle, gre, levels, lo, hi, colors, cv, ds)
    if inset:
        figures.append(inset)
    return (
        "<div class='yt-diagram'><div style='display:flex; gap:6px; "
        "align-items:flex-start'>"
        + "".join(figures)
        + "</div>"
        + _legend(colors, max_level)
        + "</div>"
    )


def _finest_inset(gle, gre, levels, lo, hi, colors, main_cv, ds):
    """One zoomed view toward the finest level, if it is too small to see.

    The zoom is capped at ``_MAX_INSET_ZOOM``: deep zoom-in runs can span
    tens of levels (factors of 10^12), which no single picture can show; the
    per-level extent column in the index table carries that information.
    """
    if levels.max() == 0:
        return ""
    finest = levels == levels.max()
    flo, fhi = gle[finest].min(axis=0), gre[finest].max(axis=0)
    extent = (fhi - flo).max()
    domain = (hi - lo).max()
    if extent >= _INSET_FRACTION * domain:
        return ""
    if domain / max(extent, 1e-300) > 3 * _MAX_INSET_ZOOM:
        return _nesting_svg(gle, gre, levels, colors, ds)
    zoom = min(_MAX_INSET_ZOOM, domain / (3 * max(extent, 1e-300)))
    center = (flo + fhi) / 2
    half = domain / (2 * zoom)
    wlo, whi = center - half, center + half
    # Mark the inset on the main view; keep the marker visible even when the
    # window is far smaller than a pixel.
    cx, cy = main_cv.x(center[0]), main_cv.y(center[1])
    r = max(4.0, (main_cv.x(whi[0]) - main_cv.x(wlo[0])) / 2)
    main_cv.parts.append(
        f"<rect x='{cx - r:.1f}' y='{cy - r:.1f}' width='{2 * r:.1f}' "
        f"height='{2 * r:.1f}' fill='none' stroke='currentColor' "
        "stroke-width='1' stroke-dasharray='3,2'/>"
    )
    cv = _Canvas(wlo, whi, size=_SVG_SIZE * 0.75, pad=10)
    _draw_hierarchy(cv, gle, gre, levels, wlo, whi, colors)
    cv.rect(
        wlo,
        whi,
        fill="none",
        stroke="currentColor",
        stroke_width="1",
        stroke_dasharray="3,2",
    )
    shown = levels[
        (gre[:, 0] > wlo[0])
        & (gle[:, 0] < whi[0])
        & (gre[:, 1] > wlo[1])
        & (gle[:, 1] < whi[1])
    ]
    width = _nice(ds, ds.arr(2 * half, "code_length"))
    return cv.render(
        f"zoom ×{zoom:,.0f} toward level {int(levels.max())}: "
        f"levels {int(shown.min())}–{int(shown.max())}, "
        f"{_fmt_num(width.d)} {_e(width.units)} across"
    )


def _nesting_svg(gle, gre, levels, colors, ds) -> str:
    """Schematic of a deep zoom: one square per level, side ∝ log(extent).

    Used when the finest level is too many orders of magnitude below the
    domain for any linear inset to show it.
    """
    nlev = int(levels.max()) + 1
    ext = np.full(nlev, np.nan)
    for lev in range(nlev):
        m = levels == lev
        if m.any():
            ext[lev] = (gre[m].max(axis=0) - gle[m].min(axis=0)).max()
    good = np.isfinite(ext) & (ext > 0)
    lmax, lmin = np.log10(ext[good].max()), np.log10(ext[good].min())
    big, small, pad = _SVG_SIZE * 0.75, 4.0, 10.0
    span = max(lmax - lmin, 1e-12)
    c = pad + big / 2
    parts = []
    for lev in np.flatnonzero(good):
        side = small + (big - small) * (np.log10(ext[lev]) - lmin) / span
        col = _hex(colors[lev])
        parts.append(
            f"<rect x='{c - side / 2:.1f}' y='{c - side / 2:.1f}' "
            f"width='{side:.1f}' height='{side:.1f}' fill='{col}' "
            f"fill-opacity='0.12' stroke='{col}' stroke-width='0.8'/>"
        )
    # Label a few levels along the right edge with their physical extent.
    labels = []
    for lev in sorted({0, nlev // 3, 2 * nlev // 3, nlev - 1}):
        if not good[lev]:
            continue
        side = small + (big - small) * (np.log10(ext[lev]) - lmin) / span
        q = _nice(ds, ds.arr([ext[lev]], "code_length"))
        y = c - side / 2
        labels.append(
            f"<line x1='{c + side / 2:.1f}' y1='{y:.1f}' x2='{pad + big + 6:.1f}' "
            f"y2='{y:.1f}' stroke='currentColor' stroke-opacity='0.35' "
            "stroke-width='0.5'/>"
            f"<text x='{pad + big + 8:.1f}' y='{y + 3:.1f}' text-anchor='start'>"
            f"L{lev}: {_e(_fmt_num(q.d[0]))} {_e(q.units)}</text>"
        )
    W, H = pad + big + 125, 2 * pad + big
    svg = (
        f"<svg width='{W:.0f}' height='{H:.0f}' viewBox='0 0 {W:.0f} {H:.0f}' "
        "xmlns='http://www.w3.org/2000/svg' style='color: inherit'>"
        + "".join(parts)
        + "".join(labels)
        + "</svg>"
    )
    decades = lmax - lmin
    return (
        f"<figure class='yt-diagram' style='margin:0'>{svg}<figcaption>"
        f"level nesting, log scale (schematic): {decades:.1f} decades in "
        f"{nlev} levels</figcaption></figure>"
    )


def _container_svg(obj) -> str:
    ds = obj.ds
    if str(ds.geometry) not in ("cartesian", "Geometry.CARTESIAN"):
        return ""
    if ds.dimensionality < 2:
        return ""
    kind = getattr(obj, "_type_name", "")
    # CSS variables are only honoured inside style="", not presentation attrs.
    accent = "var(--yt-accent, #2a6ebb)"
    hl = {
        "style": f"fill: {accent}; fill-opacity: 0.25; stroke: {accent}",
        "stroke_width": "1.5",
    }
    hl_line = {"style": f"stroke: {accent}"}
    names = _axis_names(ds)
    try:
        if kind == "region":
            cv, dle, dre = _domain_canvas(ds)
            cv.rect(dle[:2], dre[:2], fill="none", stroke="currentColor")
            cv.rect(_code(obj.left_edge)[:2], _code(obj.right_edge)[:2], **hl)
            cap = f"region in the {names[0]}–{names[1]} plane"
        elif kind in ("sphere", "disk", "ellipsoid"):
            cv, dle, dre = _domain_canvas(ds)
            cv.rect(dle[:2], dre[:2], fill="none", stroke="currentColor")
            c = _code(obj.center)
            r = float(
                (obj.radius if kind != "ellipsoid" else obj._A).to("code_length").d
            )
            cv.circle(c[:2], r, **hl)
            cap = f"{kind} projected on the {names[0]}–{names[1]} plane"
        elif kind in ("slice", "cutting"):
            if kind == "slice":
                ax = int(obj.axis)
                other = (ax + 1) % 3
                cv, dle, dre = _domain_canvas(ds, other, ax)
                cv.rect(
                    dle[[other, ax]],
                    dre[[other, ax]],
                    fill="none",
                    stroke="currentColor",
                )
                coord = float(obj.coord.to("code_length").d)
                cv.line(
                    (dle[other], coord),
                    (dre[other], coord),
                    stroke_width="2.5",
                    **hl_line,
                )
                cap = f"slice at {names[ax]} = {_fmt_num(coord)} (side view)"
            else:
                return ""
        elif kind in ("ray", "ortho_ray"):
            cv, dle, dre = _domain_canvas(ds)
            cv.rect(dle[:2], dre[:2], fill="none", stroke="currentColor")
            if kind == "ray":
                a, b = _code(obj.start_point), _code(obj.end_point)
            else:
                a, b = dle.copy(), dre.copy()
                a[obj.px_ax] = b[obj.px_ax] = float(obj.px)
                a[obj.py_ax] = b[obj.py_ax] = float(obj.py)
            cv.line(a[:2], b[:2], stroke_width="2", **hl_line)
            cap = f"{kind} in the {names[0]}–{names[1]} plane"
        elif kind == "point":
            cv, dle, dre = _domain_canvas(ds)
            cv.rect(dle[:2], dre[:2], fill="none", stroke="currentColor")
            p = _code(obj.p)
            cv.circle(
                p[:2], float(ds.domain_width.to("code_length").d.max()) / 80, **hl
            )
            cap = "point"
        else:
            return ""
    except Exception:
        # Diagrams are decoration; never let them break the repr.
        return ""
    return cv.render(cap)


# --------------------------------------------------------------------------
# public entry points
# --------------------------------------------------------------------------


def dataset_html(ds) -> str:
    """HTML summary of a ``yt.Dataset``, without loading the index."""
    loaded = _index_loaded(ds)
    header = (
        f"<span class='yt-cls'>{_e(type(ds).__name__)}</span>"
        f"<span class='yt-name'>{_e(ds.basename)}</span>"
        f"<span class='yt-muted'>{_e(getattr(ds, 'dataset_type', None) or '')}</span>"
    )

    time = ds.current_time
    try:
        # code_time is still convertible for real datasets; show physical time.
        nice_time = time.to("Myr")
    except Exception:
        nice_time = time
    rows = [
        _row("time", _fmt_quantity(nice_time)),
        _row("redshift", _fmt_num(ds.current_redshift))
        if getattr(ds, "cosmological_simulation", 0)
        else "",
        _row("geometry", f"{_e(ds.geometry)}, {ds.dimensionality}D"),
        _row(
            "domain",
            _fmt_quantity(_nice_like(ds, ds.domain_left_edge, ds.domain_width))
            + " → "
            + _fmt_quantity(_nice_like(ds, ds.domain_right_edge, ds.domain_width)),
        ),
        _row("width", _fmt_quantity(_nice(ds, ds.domain_width))),
        _row(
            "root grid",
            " × ".join(str(int(d)) for d in ds.domain_dimensions)
            + (f", refine_by={ds.refine_by}" if hasattr(ds, "refine_by") else ""),
        ),
        _row("periodic", _e(tuple(bool(p) for p in ds.periodicity))),
    ]
    main = _table(rows)

    if getattr(ds, "cosmological_simulation", 0):
        cosmo = _table(
            [
                _row(k, _fmt_num(getattr(ds, k, None)))
                for k in (
                    "hubble_constant",
                    "omega_matter",
                    "omega_lambda",
                    "omega_radiation",
                )
                if getattr(ds, k, None) is not None
            ]
        )
        main += _section("Cosmology", cosmo)

    if loaded:
        main += _index_section(ds)
        main += _fields_section(ds)
    else:
        main += (
            "<div class='yt-hint'>Index not loaded: accessing "
            "<code>ds.index</code> or <code>ds.field_list</code> will read the "
            "hierarchy and add grid and field summaries here.</div>"
        )

    params = getattr(ds, "parameters", {}) or {}
    if params:
        items = list(params.items())[:_MAX_PARAMS]
        body = _table(
            [
                _row(k, f"<code>{_e(_short(v))}</code>")
                for k, v in sorted(items, key=lambda kv: str(kv[0]))
            ]
        )
        if len(params) > _MAX_PARAMS:
            body += f"<div class='yt-hint'>… {len(params) - _MAX_PARAMS} more</div>"
        main += _section("Parameters", body, count=len(params))

    return _wrap(header, main, _dataset_svg(ds))


def _short(v, n=80) -> str:
    s = repr(v)
    return s if len(s) <= n else s[: n - 1] + "…"


def _index_section(ds) -> str:
    index = ds.index
    rows = [_row("index", _e(type(index).__name__))]
    body = ""
    if getattr(index, "num_grids", None) is not None:
        rows.append(_row("grids", f"{index.num_grids:,}"))
        rows.append(_row("max level", str(index.max_level)))
        stats = getattr(index, "level_stats", None)
        if stats is not None:
            nlev = index.max_level + 1
            cells = np.asarray(stats["numcells"][:nlev], dtype="f8")
            extents = _cached(index, "extents", lambda: _level_extents(ds, index, nlev))
            rows.append(_row("cells", f"{int(cells.sum()):,}"))
            colors = _level_rgba(nlev)
            peak = cells.max() or 1.0
            trs = "".join(
                f"<tr><td class='yt-num'>{lev}</td>"
                f"<td class='yt-num'>{int(stats['numgrids'][lev]):,}</td>"
                f"<td class='yt-num'>{int(cells[lev]):,}</td>"
                f"<td class='yt-num'>{extents[lev]}</td>"
                f"<td><span style='display:inline-block; height:8px; "
                f"width:{max(1, round(80 * cells[lev] / peak))}px; "
                f"background:{_hex(colors[lev])}'></span></td></tr>"
                for lev in range(nlev)
            )
            table = (
                "<table><tr><th>level</th><th>grids</th><th>cells</th>"
                "<th title='width of the bounding box of all grids on the level'>"
                "extent</th><th></th>"
                f"</tr>{trs}</table>"
            )
            body = (
                table
                if nlev <= _MAX_LEVEL_ROWS_OPEN
                else _section("Levels", table, count=nlev)
            )
    total = getattr(index, "total_particles", None)
    if total is not None:
        rows.append(_row("particles", f"{int(total):,}"))
    ptypes = [p for p in getattr(ds, "particle_types_raw", ()) if p != "all"]
    if ptypes:
        # Particle frontends count particles while building the index, so this
        # is cached by now; never let it fall through to an expensive read.
        counts = dict(getattr(ds, "_particle_type_counts", None) or {})
        rows.append(
            _row(
                "particle types",
                " ".join(
                    f"<span class='yt-chip'>{_e(p)}"
                    + (f": {counts[p]:,}" if p in counts else "")
                    + "</span>"
                    for p in ptypes
                ),
            )
        )
    return _section("Index", _table(rows) + body, open_=True)


def _level_extents(ds, index, nlev):
    """Formatted bounding-box width of each level (shows deep zoom nesting)."""
    levels = np.asarray(index.grid_levels).ravel()
    gle, gre = _code(index.grid_left_edge), _code(index.grid_right_edge)
    out = []
    for lev in range(nlev):
        m = levels == lev
        if not m.any():
            out.append("")
            continue
        w = float((gre[m].max(axis=0) - gle[m].min(axis=0)).max())
        q = _nice(ds, ds.arr([w], "code_length"))
        out.append(f"{_fmt_num(q.d[0])} {_e(q.units)}")
    return out


def _fields_section(ds) -> str:
    by_type: dict[str, list[str]] = {}
    for ftype, fname in ds.field_list:
        by_type.setdefault(ftype, []).append(fname)
    parts = []
    for ftype in sorted(by_type):
        chips = []
        for fname in sorted(by_type[ftype]):
            try:
                units = ds.field_info[ftype, fname].units
            except Exception:
                units = ""
            title = f" title='{_e(units)}'" if units else ""
            chips.append(f"<span class='yt-chip'{title}>{_e(fname)}</span>")
        parts.append(
            f"<div><b>{_e(ftype)}</b> <span class='yt-muted'>"
            f"({len(chips)})</span><br>{''.join(chips)}</div>"
        )
    n_derived = len(getattr(ds, "derived_field_list", []))
    hint = f"<div class='yt-hint'>{n_derived:,} derived fields available</div>"
    return _section("On-disk fields", "".join(parts) + hint, count=len(ds.field_list))


# Per-container memo of min/max for arrays in ``field_data``.  The weak
# reference to the array detects a field being reloaded or replaced.
_FIELD_RANGE_CACHE: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _field_range(obj, key, arr):
    try:
        memo = _FIELD_RANGE_CACHE.setdefault(obj, {})
    except TypeError:
        memo = {}
    hit = memo.get(key)
    if hit is not None and hit[0]() is arr:
        return hit[1], hit[2]
    d = np.asarray(getattr(arr, "d", arr))
    lo, hi = np.nanmin(d), np.nanmax(d)
    try:
        memo[key] = (weakref.ref(arr), lo, hi)
    except TypeError:
        pass
    return lo, hi


def _cached_extrema(obj):
    """yt's own extrema cache, filled by ``obj.min()``, ``obj.max()`` etc."""
    out = {}
    for key, (lo, hi) in (getattr(obj, "_extrema_cache", None) or {}).items():
        try:
            key = obj._determine_fields(key)[0]
        except Exception:
            pass
        out[key] = (lo, hi)
    return out


def _fields_table(obj) -> str:
    fd = getattr(obj, "field_data", {}) or {}
    extrema = _cached_extrema(obj)
    keys = list(fd) + [k for k in extrema if k not in fd]
    if not keys:
        return (
            "<div class='yt-hint'>No fields loaded yet; e.g. "
            "<code>obj['gas', 'density']</code> reads data on first access.</div>"
        )
    trs = []
    total = 0
    for key in keys:
        name = ", ".join(key) if isinstance(key, tuple) else key
        arr = fd.get(key)
        rng = ""
        if key in extrema:
            lo, hi = extrema[key]
            rng = f"{_fmt_num(lo)} … {_fmt_num(hi)}"
            units = getattr(lo, "units", "")
        if arr is None:
            size, mem = "—", "<span class='yt-muted'>not in memory</span>"
        else:
            units = getattr(arr, "units", "")
            n = getattr(arr, "size", 0)
            nbytes = getattr(arr, "nbytes", 0)
            total += nbytes
            size, mem = f"{n:,}", _fmt_bytes(nbytes)
            if not rng and n and n <= _MAX_MINMAX_SIZE:
                lo, hi = _field_range(obj, key, arr)
                rng = f"{_fmt_num(lo)} … {_fmt_num(hi)}"
        trs.append(
            f"<tr><td><code>{_e(name)}</code></td>"
            f"<td class='yt-num'>{size}</td><td class='yt-num'>{mem}</td>"
            f"<td class='yt-num'>{rng}</td>"
            f"<td class='yt-muted'>{_e(units)}</td></tr>"
        )
    body = (
        "<table><tr><th>field</th><th>size</th><th>memory</th><th>range</th>"
        "<th>units</th></tr>" + "".join(trs) + "</table>"
    )
    count = f"{len(keys)}, {_fmt_bytes(total)} in memory" if total else len(keys)
    return _section("Fields", body, count=count, open_=True)


def _selection_section(obj) -> str:
    """What yt resolved the selection to; present only after a first read."""
    info = vars(obj).get("_chunk_info")
    if info is None:
        return ""
    chunks = [c for c in info if c is not None]
    rows = []
    size = vars(obj).get("size")
    if isinstance(size, (int, np.integer)):
        rows.append(_row("cells", f"{int(size):,}"))
        per_field = _fmt_bytes(int(size) * 8)
        rows.append(
            _row("per field", f"≈ {per_field} <span class='yt-muted'>as float64</span>")
        )
    if chunks and hasattr(chunks[0], "Level"):
        counts = np.bincount([int(g.Level) for g in chunks])
        levels = np.nonzero(counts)[0]
        per = ""
        if len(counts) <= _MAX_LEVEL_ROWS_OPEN:
            per = " · ".join(f"L{i} {c:,}" for i, c in enumerate(counts) if c)
            per = f"<br><span class='yt-muted'>{per}</span>"
        rows.append(
            _row(
                "grids",
                f"{len(chunks):,} <span class='yt-muted'>levels "
                f"{levels[0]}–{levels[-1]}</span>{per}",
            )
        )
        files = {g.filename for g in chunks if getattr(g, "filename", None)}
        if files:
            rows.append(_row("files", f"{len(files):,}"))
    elif chunks and hasattr(chunks[0], "data_files"):
        files = {getattr(df, "filename", id(df)) for c in chunks for df in c.data_files}
        rows.append(_row("data files", f"{len(files):,}"))
    elif chunks and hasattr(chunks[0], "domain_id"):
        rows.append(_row("domains", f"{len(chunks):,}"))
    else:
        rows.append(_row("chunks", f"{len(chunks):,}"))
    return _section("Selection", _table(rows), open_=True)


def container_html(obj) -> str:
    """HTML summary of a yt data container, describing only data in memory."""
    ds = obj.ds
    kind = getattr(obj, "_type_name", type(obj).__name__)
    header = (
        f"<span class='yt-cls'>{_e(type(obj).__name__)}</span>"
        f"<span class='yt-muted'>{_e(kind)} of</span>"
        f"<span class='yt-name'>{_e(ds.basename)}</span>"
    )
    rows = []
    for arg in getattr(obj, "_con_args", ()):
        val = getattr(obj, arg, None)
        if val is None:
            continue
        if hasattr(val, "units"):
            rendered = _fmt_quantity(val)
        elif arg == "axis" and isinstance(val, (int, np.integer)):
            rendered = f"{int(val)} ({_e(_axis_names(ds)[int(val)])})"
        else:
            rendered = f"<code>{_e(_short(val))}</code>"
        rows.append(_row(arg.lstrip("_"), rendered))
    main = _table(rows)
    try:
        main += _selection_section(obj)
    except Exception:
        pass
    main += _fields_table(obj)
    return _wrap(header, main, _container_svg(obj))
