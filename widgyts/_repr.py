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

import html
import uuid

import numpy as np

_MAX_PARAMS = 200
_MAX_GRIDS_DRAWN = 2000
_MAX_MINMAX_SIZE = 10_000_000
_SVG_SIZE = 180

# Perceptually ordered, readable on light and dark backgrounds.
_LEVEL_COLORS = [
    "#4c72b0",
    "#55a868",
    "#c4a000",
    "#dd8452",
    "#c44e52",
    "#8172b3",
    "#937860",
    "#da8bc3",
]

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


def _dataset_svg(ds) -> str:
    if ds.geometry != "cartesian" and str(ds.geometry) != "Geometry.CARTESIAN":
        return ""
    if ds.dimensionality < 2:
        return ""
    cv, dle, dre = _domain_canvas(ds)
    cv.rect(dle[:2], dre[:2], fill="none", stroke="currentColor", stroke_width=1.5)

    caption = f"{_e(' × '.join(str(int(d)) for d in ds.domain_dimensions))} root cells"
    index = ds.index if _index_loaded(ds) else None
    if index is not None and getattr(index, "grid_left_edge", None) is not None:
        levels = np.asarray(index.grid_levels).ravel()
        gle = _code(index.grid_left_edge)
        gre = _code(index.grid_right_edge)
        order = np.argsort(levels, kind="stable")[:_MAX_GRIDS_DRAWN]
        for i in order:
            lev = int(levels[i])
            color = _LEVEL_COLORS[lev % len(_LEVEL_COLORS)]
            cv.rect(
                gle[i, :2],
                gre[i, :2],
                fill=color,
                fill_opacity="0.10",
                stroke=color,
                stroke_width="0.6",
            )
        drawn = len(order)
        caption = (
            f"x–y projection of {drawn:,}"
            + (f" of {len(levels):,}" if drawn < len(levels) else "")
            + f" grids, levels 0–{int(levels.max())}"
        )
    else:
        # Root grid lines, like dask's chunk diagram, when they are legible.
        nx, ny = (int(d) for d in ds.domain_dimensions[:2])
        for n, k in ((nx, 0), (ny, 1)):
            if 1 < n <= 64:
                for t in np.linspace(dle[k], dre[k], n + 1)[1:-1]:
                    a, b = dle[:2].copy(), dre[:2].copy()
                    a[k] = b[k] = t
                    cv.line(a, b, stroke="currentColor", stroke_opacity="0.15")
        if all(int(d) == 1 for d in ds.domain_dimensions):
            caption = "domain (particle or unstructured data)"
        if index is None:
            caption += " · index not loaded"
    return cv.render(caption)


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
            f"{_fmt_quantity(ds.domain_left_edge)} → "
            f"{_fmt_quantity(ds.domain_right_edge)}",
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
            trs = "".join(
                f"<tr><td class='yt-num'>{lev}</td>"
                f"<td class='yt-num'>{int(stats['numgrids'][lev]):,}</td>"
                f"<td class='yt-num'>{int(stats['numcells'][lev]):,}</td></tr>"
                for lev in range(nlev)
            )
            body = (
                "<table><tr><th>level</th><th>grids</th><th>cells</th></tr>"
                f"{trs}</table>"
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

    fd = getattr(obj, "field_data", {}) or {}
    if fd:
        trs = []
        for key in fd:
            arr = fd[key]
            name = ", ".join(key) if isinstance(key, tuple) else key
            size = getattr(arr, "size", 0)
            if size and size <= _MAX_MINMAX_SIZE:
                d = np.asarray(getattr(arr, "d", arr))
                rng = f"{_fmt_num(np.nanmin(d))} … {_fmt_num(np.nanmax(d))}"
            else:
                rng = ""
            trs.append(
                f"<tr><td><code>{_e(name)}</code></td>"
                f"<td class='yt-num'>{size:,}</td><td class='yt-num'>{rng}</td>"
                f"<td class='yt-muted'>{_e(getattr(arr, 'units', ''))}</td></tr>"
            )
        body = (
            "<table><tr><th>field</th><th>size</th><th>range</th><th>units</th></tr>"
            + "".join(trs)
            + "</table>"
        )
        main += _section("Loaded fields", body, count=len(fd), open_=True)
    else:
        main += (
            "<div class='yt-hint'>No fields loaded yet; e.g. "
            "<code>obj['gas', 'density']</code> reads data on first access.</div>"
        )
    return _wrap(header, main, _container_svg(obj))
