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


def _jupyter_labextension_paths():
    return [{"src": "labextension", "dest": "@yt-project/yt-widgets"}]
