"""IPython integration, enabled on ``import widgyts`` or ``%load_ext widgyts``.

Registers ``text/html`` formatters for yt objects *by name*, so nothing in yt is
imported or monkeypatched until a yt object is actually displayed.  IPython's
deferred lookup walks the MRO, so every Dataset frontend and every data
container subclass picks these up.
"""

from __future__ import annotations

_HTML_FORMATTERS = {
    ("yt.data_objects.static_output", "Dataset"): "dataset_html",
    ("yt.data_objects.data_containers", "YTDataContainer"): "container_html",
}


def _lazy(name):
    def formatter(obj):
        from . import _repr

        try:
            return getattr(_repr, name)(obj)
        except Exception:
            # A failing rich repr should fall back to text/plain, not raise.
            return None

    return formatter


def enable_rich_repr(ip=None):
    """Turn on HTML summaries for yt datasets and data objects."""
    if ip is None:
        from IPython import get_ipython

        ip = get_ipython()
    if ip is None:
        return
    html = ip.display_formatter.formatters["text/html"]
    for (module, cls), func in _HTML_FORMATTERS.items():
        html.for_type_by_name(module, cls, _lazy(func))


def disable_rich_repr(ip=None):
    if ip is None:
        from IPython import get_ipython

        ip = get_ipython()
    if ip is None:
        return
    html = ip.display_formatter.formatters["text/html"]
    for module, cls in _HTML_FORMATTERS:
        html.deferred_printers.pop((module, cls), None)
        for typ in list(html.type_printers):
            if (typ.__module__, typ.__name__) == (module, cls):
                html.type_printers.pop(typ)


def load_ipython_extension(ip):
    enable_rich_repr(ip)


def unload_ipython_extension(ip):
    disable_rich_repr(ip)
