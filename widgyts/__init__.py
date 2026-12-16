try:
    from ._version import __version__
except ImportError:
    # Fallback when using the package in dev mode without installing
    # in editable mode with pip. It is highly recommended to install
    # the package from a stable release or in editable mode:
    # https://pip.pypa.io/en/stable/topics/local-project-installs/#editable-installs
    import warnings

    warnings.warn("Importing 'widgyts' outside a proper installation.", stacklevel=2)
    __version__ = "dev"

EXTENSION_VERSION = "~" + __version__

from ._ipython import (
    disable_rich_repr,
    enable_rich_repr,
    load_ipython_extension,
    unload_ipython_extension,
)
from ._repr import container_html, dataset_html
from .dataset_viewer import (
    AMRGridComponent,
    DatasetViewer,
    DomainViewer,
    FieldDefinitionViewer,
    FullscreenButton,
    ParametersViewer,
    ParticleComponent,
)
from .image_canvas import *

enable_rich_repr()


def _jupyter_labextension_paths():
    # Only used by `jupyter labextension develop`; regular installs use the
    # wheel's shared-data directory.
    return [{"src": "labextension", "dest": "@yt-project/yt-widgets"}]
