# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

"""The notebook model over a Loro document (`loro_sync`'s `notebook` kind)."""

from __future__ import annotations

import threading
import typing as t
import warnings
from collections.abc import Mapping
from functools import partial

from loro import LoroDoc
from loro_sync.kinds.notebook import (
    EXECUTION_IDLE,
    EXECUTION_RUNNING,
    empty_notebook,
)
from loro_sync.kinds.notebook import NotebookChange as LoroNotebookChange
from loro_sync.kinds.notebook import NotebookModel as LoroNotebook
from nbformat import NotebookNode

from jupyter_nbmodel_client.base import (
    BACKEND_LORO,
    ChangeCallback,
    NotebookChange,
    NotebookModel,
)
from jupyter_nbmodel_client.outputs import output_hook, persistable_output

if t.TYPE_CHECKING:
    from jupyter_kernel_client import JupyterKernelClient

#: Origin of the commits made through a `LoroNotebookModel`.
ORIGIN = "jupyter-nbmodel-client"


def _plain(value: t.Any) -> t.Any:
    """A copy made of plain dicts and lists (nbformat hands out `NotebookNode`s)."""
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _text(value: t.Any) -> str:
    if isinstance(value, list):
        return "".join(value)
    return value or ""


def _common_prefix_length(left: str, right: str) -> int:
    if right.startswith(left):
        return len(left)
    shared = 0
    for a, b in zip(left, right):
        if a != b:
            break
        shared += 1
    return shared


class LoroNotebookModel(NotebookModel):
    """Notebook model held in a Loro document.

    Its API is based on a mutable sequence of cells.

    Args:
        doc: [optional] The Loro document of the notebook; a new, empty one by default.
    """

    backend = BACKEND_LORO

    def __init__(self, doc: LoroDoc | None = None) -> None:
        self._lock = threading.RLock()
        """Serializes the edits made through this model from several threads
        (a cell is typically executed off the event loop)."""
        self._observers: list[ChangeCallback] = []
        self._subscription: t.Any = None
        self._notebook: LoroNotebook
        self._set_doc(doc if doc is not None else LoroDoc())

    def _set_doc(self, doc: LoroDoc) -> None:
        """Make the model the notebook of `doc`."""
        if self._subscription is not None:
            self._subscription.unsubscribe()
            self._subscription = None
        self._notebook = LoroNotebook(doc, origin=ORIGIN)
        if self._observers:
            self._subscription = self._notebook.observe(self._on_change)

    @property
    def doc(self) -> LoroDoc:
        """The Loro document the notebook is held in."""
        return self._notebook.doc

    @property
    def cell_ids(self) -> list[str]:
        """The ids of the cells, in order."""
        return [] if self._notebook.is_empty else self._notebook.cell_ids()

    # -- the sequence of cells

    def __getitem__(self, index: int) -> NotebookNode:
        return NotebookNode(**self._notebook.get_cell(index))

    def __setitem__(self, index: int, value: dict[str, t.Any]) -> None:
        with self._lock:
            self._notebook[index] = _plain(value)

    def __delitem__(self, index: int) -> None:
        with self._lock:
            del self._notebook[index]

    def __len__(self) -> int:
        """Number of cells"""
        return len(self._notebook)

    def insert(self, index: int, value: dict[str, t.Any]) -> None:
        with self._lock:
            self._notebook.insert(index, _plain(value))

    # -- the notebook

    @property
    def nbformat(self) -> int:
        """Notebook format major version."""
        return empty_notebook()["nbformat"] if self._notebook.is_empty else self._notebook.nbformat

    @property
    def nbformat_minor(self) -> int:
        """Notebook format minor version."""
        if self._notebook.is_empty:
            return empty_notebook()["nbformat_minor"]
        return self._notebook.nbformat_minor

    @property
    def metadata(self) -> dict[str, t.Any]:
        """Notebook metadata."""
        return {} if self._notebook.is_empty else self._notebook.metadata

    @metadata.setter
    def metadata(self, value: dict[str, t.Any]) -> None:
        with self._lock, self._notebook.batch():
            for key in self._notebook.metadata:
                if key not in value:
                    self._notebook.delete_metadata(key)
            for key, item in value.items():
                self._notebook.set_metadata(key, _plain(item))

    def as_dict(self) -> dict[str, t.Any]:
        return empty_notebook() if self._notebook.is_empty else self._notebook.as_dict()

    def set_notebook_metadata(self, key: str, value: t.Any) -> None:
        with self._lock:
            self._notebook.set_metadata(key, _plain(value))

    # -- editing cells

    def set_cell_metadata(self, index: int, key: str, value: t.Any) -> None:
        with self._lock:
            self._notebook.set_cell_metadata(index, key, _plain(value))

    def set_cell_source(self, index: int, source: str) -> None:
        # Written as a text diff: what somebody else typed elsewhere in the
        # cell meanwhile stays.
        with self._lock:
            self._notebook.set_cell_source(index, source)

    def delete_cell(self, index: int) -> NotebookNode:
        if index < 0 or index >= len(self):
            raise IndexError(f"Index {index} is out of range")
        with self._lock:
            cell = self[index]
            self._notebook.delete_cell(index)
        return cell

    def delete_many_cells(self, index_list: list[int]) -> list[NotebookNode]:
        if len(index_list) == 0:
            return []
        notebook_length = len(self)
        for index in index_list:
            if index < 0 or index >= notebook_length:
                raise IndexError(f"Index {index} is out of range")
        with self._lock:
            deleted_cells = [self[index] for index in index_list]
            # In reverse order, so that the positions still to delete hold;
            # one update for all of them.
            with self._notebook.batch():
                for index in sorted(set(index_list), reverse=True):
                    self._notebook.delete_cell(index)
        return deleted_cells

    # -- execution

    def execute_cell(
        self,
        index: int,
        kernel_client: JupyterKernelClient,
        silent: bool = False,
        store_history: bool = True,
        stop_on_error: bool = True,
        timeout: float | None = None,
    ) -> dict:
        try:
            import jupyter_kernel_client  # noqa: F401
        except ImportError:
            warnings.warn(
                "We recommend installing `jupyter_kernel_client` for a better execution behavior.",
                stacklevel=2,
            )

        notebook = self._notebook
        with self._lock:
            cell = notebook.get_cell(index)
            if cell["cell_type"] != "code":
                raise ValueError(f"Cell {index} is not a code cell")
            # The cell is followed by its id from here on: cells may be
            # inserted before it while it runs.
            cell_id = cell["id"]
            source = cell["source"]
            # Reset cell
            with notebook.batch():
                notebook.clear_outputs(cell_id)
                notebook.set_execution_count(cell_id, None)
                notebook.set_execution_state(cell_id, EXECUTION_RUNNING)

        outputs: list[dict[str, t.Any]] = []
        written: list[dict[str, t.Any]] = []
        reply_content: dict[str, t.Any] = {}
        try:
            reply = kernel_client.execute_interactive(
                source,
                output_hook=partial(self._save_outputs, cell_id, outputs, written),
                allow_stdin=False,
                silent=silent,
                store_history=False if silent else store_history,
                stop_on_error=stop_on_error,
                timeout=timeout,
            )

            reply_content = reply["content"]
        finally:
            with self._lock:
                if cell_id in notebook.cell_ids():
                    with notebook.batch():
                        notebook.set_execution_count(cell_id, reply_content.get("execution_count"))
                        notebook.set_execution_state(cell_id, EXECUTION_IDLE)

        return {
            "execution_count": reply_content.get("execution_count"),
            "outputs": outputs,
            "status": reply_content["status"],
        }

    def _save_outputs(
        self,
        cell_id: str,
        outputs: list[dict[str, t.Any]],
        written: list[dict[str, t.Any]],
        msg: dict[str, t.Any],
    ) -> None:
        """Callback on execution request when an output is emitted.

        Args:
            cell_id: The cell being executed
            outputs: A list of previously emitted outputs
            written: The outputs as they were last written to the cell
            msg: The output message
        """
        indexes = output_hook(outputs, msg)
        if not indexes:
            return
        notebook = self._notebook
        with self._lock:
            if cell_id not in notebook.cell_ids():
                # Deleted while it runs.
                return
            # One update per kernel message.
            with notebook.batch():
                if len(outputs) < len(written):
                    # clear_output
                    notebook.clear_outputs(cell_id)
                    written.clear()
                for index in sorted(indexes):
                    if index >= len(outputs):
                        continue
                    output = persistable_output(outputs[index])
                    if index >= len(written):
                        notebook.append_output(cell_id, _plain(output))
                        written.append(output)
                        continue
                    before = written[index]
                    if (
                        output.get("output_type") == "stream"
                        and before.get("output_type") == "stream"
                        and before.get("name") == output.get("name")
                    ):
                        # A stream that grew: only what is new is written.
                        old, new = _text(before.get("text")), _text(output.get("text"))
                        shared = _common_prefix_length(old, new)
                        notebook.append_stream_text(
                            cell_id, index, new[shared:], shared if shared < len(old) else None
                        )
                        written[index] = output
                    else:
                        written[index] = output
                        notebook.set_outputs(cell_id, [_plain(item) for item in written])

    # -- observation

    def observe(self, callback: ChangeCallback) -> t.Callable[[], None]:
        self._observers.append(callback)
        if self._subscription is None:
            self._subscription = self._notebook.observe(self._on_change)

        def unobserve() -> None:
            if callback in self._observers:
                self._observers.remove(callback)

        return unobserve

    def _on_change(self, change: LoroNotebookChange) -> None:
        if not self._observers:
            return
        tree = self._notebook.tree
        roots = tree.roots
        root = roots[0] if roots else None
        cells: list[str] = []
        structure = False
        metadata = False

        def touched(node: t.Any) -> None:
            nonlocal metadata
            if node == root:
                metadata = True
            elif not tree.is_node_deleted(node):
                cell_id = tree.get_meta(node).get("id")
                cell_id = getattr(cell_id, "value", None)
                if cell_id and cell_id not in cells:
                    cells.append(cell_id)

        for event in change.event.events:
            path = event.path
            if len(path) >= 2:
                # Inside a node of the tree: a cell, or the root (the
                # notebook's metadata).
                node = getattr(path[1].index, "target", None)
                if node is not None:
                    touched(node)
            else:
                # The tree itself: nodes created, moved or deleted.
                for item in event.diff.diff.diff:
                    if item.target == root:
                        continue
                    structure = True
                    if type(item.action).__name__.endswith("Create"):
                        touched(item.target)
        notification = NotebookChange(change.local, tuple(cells), structure, metadata)
        for callback in list(self._observers):
            callback(notification)
