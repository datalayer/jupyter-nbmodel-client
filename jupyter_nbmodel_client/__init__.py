# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

"""Client to interact with Jupyter notebook model.

The notebook is held in a CRDT, Loro (the default) or Yjs. `NotebookModel` is
the API common to both; `get_notebook_client` makes the client of a backend.
"""

from __future__ import annotations

import typing as t

from nbformat import NotebookNode

from jupyter_nbmodel_client._version import VERSION as __version__  # noqa: N811
from jupyter_nbmodel_client.base import (
    BACKEND_LORO,
    BACKEND_YJS,
    BACKENDS,
    NotebookChange,
    NotebookModel,
)
from jupyter_nbmodel_client.helpers import (
    get_datalayer_loro_websocket_url,
    get_datalayer_notebook_websocket_url,
    get_jupyter_loro_websocket_url,
    get_jupyter_notebook_websocket_url,
    get_notebook_websocket_url,
)
from jupyter_nbmodel_client.loro_client import LoroNbModelClient
from jupyter_nbmodel_client.loro_model import LoroNotebookModel

if t.TYPE_CHECKING:
    from jupyter_nbmodel_client.client import NbModelClient
    from jupyter_nbmodel_client.model import YNotebookModel

# The Yjs classes need the `yjs` extra (pycrdt, jupyter_ydoc): they are
# imported when first used.
_YJS = {
    "NbModelClient": "jupyter_nbmodel_client.client",
    "YNotebookModel": "jupyter_nbmodel_client.model",
}


def __getattr__(name: str) -> t.Any:
    module = _YJS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    try:
        return getattr(importlib.import_module(module), name)
    except ImportError as error:
        raise ImportError(
            f"{name} is the Yjs client: install it with `pip install jupyter_nbmodel_client[yjs]`"
        ) from error


def get_notebook_client(
    websocket_url: str,
    *,
    backend: str = BACKEND_LORO,
    **kwargs: t.Any,
) -> LoroNbModelClient | NbModelClient:
    """Make the client of a notebook for a collaboration backend.

    Args:
        websocket_url: Endpoint of the notebook, from `get_notebook_websocket_url`
            called with the same backend.
        backend: ``loro`` (default) or ``yjs``.
        **kwargs: The other arguments of the client (``path``, ``username``,
            ``timeout``, ``log``; see `LoroNbModelClient` and `NbModelClient`).

    Returns:
        A `LoroNbModelClient` or a `NbModelClient`: both are `NotebookModel`s.
    """
    if backend == BACKEND_LORO:
        return LoroNbModelClient(websocket_url, **kwargs)
    if backend == BACKEND_YJS:
        return __getattr__("NbModelClient")(websocket_url, **kwargs)
    raise ValueError(f"Unknown backend {backend!r}: one of {BACKENDS}")


__all__ = [
    "BACKENDS",
    "BACKEND_LORO",
    "BACKEND_YJS",
    "LoroNbModelClient",
    "LoroNotebookModel",
    "NbModelClient",
    "NotebookChange",
    "NotebookModel",
    "NotebookNode",
    "YNotebookModel",
    "__version__",
    "get_datalayer_loro_websocket_url",
    "get_datalayer_notebook_websocket_url",
    "get_jupyter_loro_websocket_url",
    "get_jupyter_notebook_websocket_url",
    "get_notebook_client",
    "get_notebook_websocket_url",
]
