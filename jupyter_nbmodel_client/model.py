# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import threading
import typing as t
import warnings
from functools import partial
from uuid import uuid4

import pycrdt
from jupyter_ydoc import YNotebook
from nbformat import NotebookNode

from jupyter_nbmodel_client.base import (
    BACKEND_YJS,
    ChangeCallback,
    NotebookChange,
    NotebookModel,
    current_api,
)
from jupyter_nbmodel_client.outputs import output_hook
from jupyter_nbmodel_client.outputs import persistable_output as _persistable_output

if t.TYPE_CHECKING:
    from jupyter_kernel_client import JupyterKernelClient

def save_in_notebook_hook(
    lock: threading.Lock, outputs: list[dict], ycell: pycrdt.Map, origin: int, msg: dict
) -> None:
    """Callback on execution request when an output is emitted.

    Args:
        outputs: A list of previously emitted outputs
        ycell: The cell being executed
        origin: Document modification origin
        msg: The output message
    """
    indexes = output_hook(outputs, msg)
    cell_outputs = t.cast(pycrdt.Array, ycell["outputs"])
    if len(indexes) == len(cell_outputs):
        with lock:
            with cell_outputs.doc.transaction(origin=origin):
                cell_outputs.clear()
                cell_outputs.extend(map(_persistable_output, outputs))
    else:
        with lock:
            with cell_outputs.doc.transaction(origin=origin):
                for index in indexes:
                    if index >= len(cell_outputs):
                        cell_outputs.append(_persistable_output(outputs[index]))
                    else:
                        cell_outputs[index] = _persistable_output(outputs[index])


class YNotebookModel(NotebookModel):
    """Notebook model held in a Yjs document (``jupyter_ydoc``).

    Its API is based on a mutable sequence of cells.
    """

    backend = BACKEND_YJS

    # FIXME add notebook state (TBC)
    # FIXME add API to clear code cell; aka execution count and outputs

    def __init__(self) -> None:
        self._doc: YNotebook
        self._lock = threading.RLock()
        """Lock to prevent updating the document in multiple threads simultaneously.

        That may induce a Panic error; see https://github.com/datalayer/jupyter-nbmodel-client/issues/12
        """
        self._changes_origin = hash(
            uuid4().hex
        )  # hashed ID for doc modification origin - as pycrdt 0.10 return hashed origin and hash(hashed) == hashed

        self._observers: list[ChangeCallback] = []
        self._observer_subscriptions: tuple | None = None

        # Initialize _doc
        self._reset_y_model()

    def __delitem__(self, index: int) -> NotebookNode:
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                raw_ycell = self._doc.ycells.pop(index)
        cell: dict[str, t.Any] = raw_ycell.to_py()
        nbcell = NotebookNode(**cell)
        return nbcell

    def __getitem__(self, index: int) -> NotebookNode:
        raw_ycell = self._doc.ycells[index]
        with self._lock:
            cell = raw_ycell.to_py()
        nbcell = NotebookNode(**cell)
        return nbcell

    def __setitem__(self, index: int, value: dict[str, t.Any]) -> None:
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                self._doc.set_cell(index, value)

    def __len__(self) -> int:
        """Number of cells"""
        return self._doc.cell_number

    @property
    def nbformat(self) -> int:
        """Notebook format major version."""
        with self._lock:
            return int(self._doc._ymeta.get("nbformat") or current_api.nbformat_minor)

    @property
    def nbformat_minor(self) -> int:
        """Notebook format minor version."""
        with self._lock:
            return int(self._doc._ymeta.get("nbformat_minor") or current_api.nbformat_minor)

    @property
    def metadata(self) -> dict[str, t.Any]:
        """Notebook metadata."""
        with self._lock:
            return t.cast(pycrdt.Map, self._doc._ymeta["metadata"]).to_py() or {}

    @metadata.setter
    def metadata(self, value: dict[str, t.Any]) -> None:
        metadata = t.cast(pycrdt.Map, self._doc._ymeta["metadata"])
        with self._lock:
            with metadata.doc.transaction(origin=self._changes_origin):
                metadata.clear()
                metadata.update(value)

    def add_code_cell(self, source: str, **kwargs) -> int:
        """Add a code cell

        Args:
            source: Code cell source

        Returns:
            Index of the newly added cell
        """
        cell = current_api.new_code_cell(source, **kwargs)

        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                self._doc.append_cell(cell)

        return len(self) - 1

    def add_markdown_cell(self, source: str, **kwargs) -> int:
        """Add a markdown cell

        Args:
            source: Markdown cell source

        Returns:
            Index of the newly added cell
        """
        cell = current_api.new_markdown_cell(source, **kwargs)

        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                self._doc.append_cell(cell)

        return len(self) - 1

    def add_raw_cell(self, source: str, **kwargs) -> int:
        """Add a raw cell

        Args:
            source: Raw cell source

        Returns:
            Index of the newly added cell
        """
        cell = current_api.new_raw_cell(source, **kwargs)

        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                self._doc.append_cell(cell)

        return len(self) - 1

    def as_dict(self) -> dict[str, t.Any]:
        """Export the notebook as dictionary.

        Returns:
            The dictionary
        """
        with self._lock:
            return self._doc.source

    def execute_cell(
        self,
        index: int,
        kernel_client: JupyterKernelClient,
        silent: bool = False,
        store_history: bool = True,
        stop_on_error: bool = True,
        timeout: float | None = None,
    ) -> dict:
        """Execute a cell given by its index with the provided kernel client.

        The outputs will directly be stored within the notebook model.

        Args:
            index: Index of the cell to be executed
            kernel_client: Kernel client to use
            silent: optional (default False)
                If set, the kernel will execute the code as quietly possible, and
                will force store_history to be False.
            store_history: optional (default True)
                If set, the kernel will store command history.  This is forced
                to be False if silent is True.
            stop_on_error: optional (default True)
                Flag whether to abort the execution queue, if an exception is encountered.
            timeout: (default None)
                Timeout to use when waiting for a reply

        Returns:
            Execution results {"execution_count": int | None, "status": str, "outputs": list[dict]}

            The outputs will follow the structure of nbformat outputs.
        """
        try:
            import jupyter_kernel_client
        except ImportError:
            warnings.warn(
                "We recommend installing `jupyter_kernel_client` for a better execution behavior.",
                stacklevel=2,
            )

        ycell = t.cast(pycrdt.Map, self._doc.ycells[index])
        with self._lock:
            source = ycell["source"].to_py()

        # Reset cell
        with self._lock:
            with ycell.doc.transaction(origin=self._changes_origin):
                del ycell["outputs"][:]
                ycell["execution_count"] = None
                ycell["execution_state"] = "running"

        outputs = []
        reply_content = {}
        try:
            reply = kernel_client.execute_interactive(
                source,
                output_hook=partial(
                    save_in_notebook_hook, self._lock, outputs, ycell, self._changes_origin
                ),
                allow_stdin=False,
                silent=silent,
                store_history=False if silent else store_history,
                stop_on_error=stop_on_error,
                timeout=timeout,
            )

            reply_content = reply["content"]
        finally:
            with self._lock:
                with ycell.doc.transaction(origin=self._changes_origin):
                    ycell["execution_count"] = reply_content.get("execution_count")
                    ycell["execution_state"] = "idle"

        return {
            "execution_count": reply_content.get("execution_count"),
            "outputs": outputs,
            "status": reply_content["status"],
        }

    def insert(self, index: int, value: dict[str, t.Any]) -> None:
        """Insert a new cell at position index.

        Args:
            index: The position of the inserted cell
            value: A mapping describing the cell
        """
        ycell = self._doc.create_ycell(value)
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                self._doc.ycells.insert(index, ycell)

    def set_cell_metadata(self, index: int, key: str, value: t.Any) -> None:
        """Set a cell metadata.

        Args:
            index: Cell index
            key: Metadata key
            value: Metadata value
        """
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                metadata = t.cast(
                    pycrdt.Map, t.cast(pycrdt.Map, self._doc._ycells[index])["metadata"]
                )
                if key in metadata:
                    del metadata[key]  # FIXME pycrdt only support inserting key
                metadata[key] = value

    def set_cell_source(self, index: int, source: str) -> None:
        """Set a cell source.

        Args:
            index: Cell index
            source: New cell source
        """
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                text = t.cast(pycrdt.Map, self._doc._ycells[index])["source"]
                text.clear()
                text.insert(0, source)

    def set_notebook_metadata(self, key: str, value: t.Any) -> None:
        """Set a notebook metadata.

        Args:
            key: Metadata key
            value: Metadata value
        """
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                metadata = t.cast(pycrdt.Map, self._doc._ymeta["metadata"])
                if key in metadata:
                    del metadata[key]  # FIXME pycrdt only support inserting key
                metadata[key] = value
    
    def delete_cell(self, index: int) -> NotebookNode:
        """Delete a cell at the specified index and return its content
        
        Args:
            index: Cell index (0-based)
            
        Returns:
            The deleted cell content (NotebookNode object)
            
        Raises:
            IndexError: When index is out of range
            
        Example:
            >>> deleted_cell = notebook.delete_cell(5)
            >>> print(f"Deleted cell type: {deleted_cell['cell_type']}")
            >>> print(f"Deleted cell source: {deleted_cell['source']}")
        """
        if index < 0 or index >= len(self):
            raise IndexError(f"Index {index} is out of range")
        raw_ycell = self._doc.ycells[index]
        with self._lock:
            cell = raw_ycell.to_py().copy()
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                del self._doc.ycells[index]
        nbcell = NotebookNode(**cell)
        return nbcell

    def delete_many_cells(self, index_list: list[int]) -> list[NotebookNode]:
        """Delete multiple cells at the specified indices and return their contents
        
        This method handles the deletion of multiple cells efficiently by:
        1. Storing cell contents before deletion
        2. Deleting cells in reverse order to avoid index offset issues
        3. Returning deleted cells in the original index order
        
        Args:
            index_list: List of cell indices (0-based) to delete
            
        Returns:
            List of deleted cell contents (NotebookNode objects) in the same order as input indices
            
        Raises:
            IndexError: When any index in index_list is out of range
            
        Example:
            >>> # Delete cells at indices 2, 5, and 3
            >>> deleted_cells = notebook.delete_many_cells([2, 5, 3])
            >>> for i, cell in enumerate(deleted_cells):
            ...     print(f"Deleted cell {i}: type={cell['cell_type']}, source={cell['source'][:20]}...")
        """
        # Validate all indices first
        if len(index_list) == 0:
            return []
        notebook_length = len(self)
        for index in index_list:
            if index < 0 or index >= notebook_length:
                raise IndexError(f"Index {index} is out of range")
        
        # Store all cell contents before deletion
        deleted_cells = []
        for index in index_list:
            raw_ycell = self._doc.ycells[index]
            with self._lock:
                cell = raw_ycell.to_py().copy()
            nbcell = NotebookNode(**cell)
            deleted_cells.append(nbcell)
        
        # Delete cells in reverse order to avoid index offset issues
        sorted_indices = sorted(index_list, reverse=True)
        with self._lock:
            with self._doc._ydoc.transaction(origin=self._changes_origin):
                for index in sorted_indices:
                    del self._doc.ycells[index]
        
        # Return deleted cells in the original order
        return deleted_cells

    def observe(self, callback: ChangeCallback) -> t.Callable[[], None]:
        """Call `callback` with a `NotebookChange` after every change of the
        notebook, local or received.

        The callback runs inside the transaction that made the change: it
        must not block, and it must not edit the notebook.

        Returns:
            A function that stops the observation.
        """
        self._observers.append(callback)
        if self._observer_subscriptions is None:
            self._subscribe_observers()

        def unobserve() -> None:
            if callback in self._observers:
                self._observers.remove(callback)

        return unobserve

    def _subscribe_observers(self) -> None:
        """Listen to the cells and the metadata of the current document."""
        self._observer_subscriptions = (
            self._doc._ycells.observe_deep(self._on_cells_events),
            self._doc._ymeta.observe_deep(self._on_meta_events),
        )

    def _is_local(self, events: list[t.Any]) -> bool:
        transaction = getattr(events[0], "transaction", None) if events else None
        if transaction is None:
            return False
        origin = transaction.origin
        return (origin() if callable(origin) else origin) == self._changes_origin

    def _on_cells_events(self, events: list[t.Any]) -> None:
        if not self._observers:
            return
        cells: list[str] = []
        structure = False
        ycells = self._doc._ycells
        for event in events:
            path = event.path
            if not path:
                # The list of cells itself: cells added or removed.
                structure = True
                for change in getattr(event, "delta", None) or []:
                    for inserted in change.get("insert") or []:
                        cell_id = inserted.get("id") if hasattr(inserted, "get") else None
                        if cell_id and cell_id not in cells:
                            cells.append(cell_id)
            elif isinstance(path[0], int) and path[0] < len(ycells):
                cell_id = ycells[path[0]].get("id")
                if cell_id and cell_id not in cells:
                    cells.append(cell_id)
        self._notify(NotebookChange(self._is_local(events), tuple(cells), structure, False))

    def _on_meta_events(self, events: list[t.Any]) -> None:
        if self._observers:
            self._notify(NotebookChange(self._is_local(events), (), False, True))

    def _notify(self, change: NotebookChange) -> None:
        for callback in list(self._observers):
            callback(change)

    def _fix_model(self) -> None:
        """Fix the model to set mandatory notebook attributes."""
        with self._lock:
            with self._doc._ymeta.doc.transaction():
                if "metadata" not in self._doc._ymeta:
                    self._doc._ymeta["metadata"] = pycrdt.Map()
                if "nbformat" not in self._doc._ymeta:
                    self._doc._ymeta["nbformat"] = current_api.nbformat
                if "nbformat_minor" not in self._doc._ymeta:
                    self._doc._ymeta["nbformat_minor"] = current_api.nbformat_minor

    def _reset_y_model(self) -> None:
        """Reset the Y model."""
        doc = pycrdt.Doc()
        awareness = pycrdt.Awareness(doc)
        self._doc = YNotebook(ydoc=doc, awareness=awareness)
        if self._observers:
            # The observers follow the model to its new document.
            self._subscribe_observers()
        else:
            self._observer_subscriptions = None
