# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

"""The notebook model API, whatever the CRDT the notebook is held in.

`NotebookModel` is what a consumer programs against. `YNotebookModel`
(Yjs, `jupyter_nbmodel_client.model`) and `LoroNotebookModel` (Loro,
`jupyter_nbmodel_client.loro_model`) implement it.
"""

from __future__ import annotations

import typing as t
from abc import abstractmethod
from collections.abc import MutableSequence
from dataclasses import dataclass
from typing import Literal

from nbformat import NotebookNode, current_nbformat, versions

if t.TYPE_CHECKING:
    from jupyter_kernel_client import JupyterKernelClient

current_api = versions[current_nbformat]

BACKEND_LORO = "loro"
BACKEND_YJS = "yjs"
BACKENDS = (BACKEND_LORO, BACKEND_YJS)


@dataclass(frozen=True)
class NotebookChange:
    """A change of the notebook, as `NotebookModel.observe` reports it."""

    #: True when the change was made through this model, False when it came
    #: from the room (another client, the server).
    local: bool
    #: The ids of the cells that were added or whose content changed (source,
    #: outputs, metadata, execution) and that are still in the notebook.
    cells: tuple[str, ...] = ()
    #: Cells were added, removed or moved.
    structure: bool = False
    #: The notebook's own metadata changed.
    metadata: bool = False


#: Called with every change of the notebook.
ChangeCallback = t.Callable[[NotebookChange], None]


class NotebookModel(MutableSequence):
    """A notebook: a mutable sequence of cells, addressed by position.

    ``model[0]`` is the first cell as a `NotebookNode`, ``len(model)`` the
    number of cells, ``model.insert(1, cell)`` and ``del model[2]`` edit it.
    """

    #: `loro` or `yjs`.
    backend: str = ""

    # -- the sequence of cells

    @abstractmethod
    def __getitem__(self, index: int) -> NotebookNode: ...

    @abstractmethod
    def __setitem__(self, index: int, value: dict[str, t.Any]) -> None: ...

    @abstractmethod
    def __delitem__(self, index: int) -> None: ...

    @abstractmethod
    def __len__(self) -> int: ...

    @abstractmethod
    def insert(self, index: int, value: dict[str, t.Any]) -> None:
        """Insert a new cell at position index.

        Args:
            index: The position of the inserted cell
            value: A mapping describing the cell
        """

    # -- the notebook

    @property
    @abstractmethod
    def nbformat(self) -> int:
        """Notebook format major version."""

    @property
    @abstractmethod
    def nbformat_minor(self) -> int:
        """Notebook format minor version."""

    @property
    @abstractmethod
    def metadata(self) -> dict[str, t.Any]:
        """Notebook metadata."""

    @metadata.setter
    @abstractmethod
    def metadata(self, value: dict[str, t.Any]) -> None: ...

    @abstractmethod
    def as_dict(self) -> dict[str, t.Any]:
        """Export the notebook as dictionary.

        Returns:
            The dictionary
        """

    def get_notebook_metadata(self, key: str, default: t.Any = None) -> t.Any:
        """Get a notebook metadata.

        Args:
            key: Metadata key
        Returns:
            Metadata value or the default value if not found
        """
        return self.metadata.get(key, default)

    @abstractmethod
    def set_notebook_metadata(self, key: str, value: t.Any) -> None:
        """Set a notebook metadata.

        Args:
            key: Metadata key
            value: Metadata value
        """

    # -- adding cells

    def insert_cell(
        self,
        index: int,
        source: str,
        cell_type: Literal["code", "markdown", "raw"],
        **kwargs: t.Any,
    ) -> None:
        """Insert a cell at the specified position

        This is a unified insertion interface that automatically creates the appropriate type
        of cell based on the cell_type parameter.

        Args:
            index: Insertion position index (0-based), using -1 to insert at the end
            source: Cell source code or text content
            cell_type: Cell type, options: "code" (code), "markdown" (Markdown), "raw" (raw text)
            **kwargs: Additional parameters passed to cell creation function (e.g., metadata)

        Raises:
            IndexError: When index is outside valid range [-1, len(notebook)]
            ValueError: When cell_type is not a valid value

        Examples:
            >>> # Insert code cell
            >>> notebook.insert_cell(0, "import pandas as pd", cell_type="code")

            >>> # Insert Markdown cell
            >>> notebook.insert_cell(1, "# Data Analysis", cell_type="markdown")

            >>> # With metadata
            >>> notebook.insert_cell(
            ...     3,
            ...     "print('hello')",
            ...     cell_type="code",
            ...     metadata={"tags": ["important"]}
            ... )
        """
        if index < -1 or index > len(self):
            raise IndexError(f"Index {index} is outside valid range [-1, {len(self)}]")
        if cell_type not in ["code", "markdown", "raw"]:
            raise ValueError(f"Invalid cell type: {cell_type}")

        if index == -1:
            if cell_type == "code":
                self.add_code_cell(source, **kwargs)
            elif cell_type == "markdown":
                self.add_markdown_cell(source, **kwargs)
            elif cell_type == "raw":
                self.add_raw_cell(source, **kwargs)
        else:
            if cell_type == "code":
                self.insert_code_cell(index, source, **kwargs)
            elif cell_type == "markdown":
                self.insert_markdown_cell(index, source, **kwargs)
            elif cell_type == "raw":
                self.insert_raw_cell(index, source, **kwargs)

    def add_code_cell(self, source: str, **kwargs: t.Any) -> int:
        """Add a code cell

        Args:
            source: Code cell source

        Returns:
            Index of the newly added cell
        """
        self.insert(len(self), current_api.new_code_cell(source, **kwargs))
        return len(self) - 1

    def add_markdown_cell(self, source: str, **kwargs: t.Any) -> int:
        """Add a markdown cell

        Args:
            source: Markdown cell source

        Returns:
            Index of the newly added cell
        """
        self.insert(len(self), current_api.new_markdown_cell(source, **kwargs))
        return len(self) - 1

    def add_raw_cell(self, source: str, **kwargs: t.Any) -> int:
        """Add a raw cell

        Args:
            source: Raw cell source

        Returns:
            Index of the newly added cell
        """
        self.insert(len(self), current_api.new_raw_cell(source, **kwargs))
        return len(self) - 1

    def insert_code_cell(self, index: int, source: str, **kwargs: t.Any) -> None:
        """Insert a code cell at position index.

        Args:
            index: The position of the inserted cell
            source: Code cell source
        """
        self.insert(index, current_api.new_code_cell(source, **kwargs))

    def insert_markdown_cell(self, index: int, source: str, **kwargs: t.Any) -> None:
        """Insert a markdown cell at position index.

        Args:
            index: The position of the inserted cell
            source: Markdown cell source
        """
        self.insert(index, current_api.new_markdown_cell(source, **kwargs))

    def insert_raw_cell(self, index: int, source: str, **kwargs: t.Any) -> None:
        """Insert a raw cell at position index.

        Args:
            index: The position of the inserted cell
            source: Raw cell source
        """
        self.insert(index, current_api.new_raw_cell(source, **kwargs))

    # -- reading and editing cells

    def get_cell_metadata(self, index: int, key: str, default: t.Any = None) -> t.Any:
        """Get a cell metadata.

        Args:
            index: Cell index
            key: Metadata key
        Returns:
            Metadata value or the default value if key is not found.
        """
        return self[index]["metadata"].get(key, default)

    def get_cell_source(self, index: int) -> str:
        """Get cell source.

        Args:
            index: Cell index
        Returns:
            The cell source
        """
        return self[index]["source"]

    @abstractmethod
    def set_cell_metadata(self, index: int, key: str, value: t.Any) -> None:
        """Set a cell metadata.

        Args:
            index: Cell index
            key: Metadata key
            value: Metadata value
        """

    @abstractmethod
    def set_cell_source(self, index: int, source: str) -> None:
        """Set a cell source.

        Args:
            index: Cell index
            source: New cell source
        """

    @abstractmethod
    def delete_cell(self, index: int) -> NotebookNode:
        """Delete a cell at the specified index and return its content

        Args:
            index: Cell index (0-based)

        Returns:
            The deleted cell content (NotebookNode object)

        Raises:
            IndexError: When index is out of range
        """

    @abstractmethod
    def delete_many_cells(self, index_list: list[int]) -> list[NotebookNode]:
        """Delete multiple cells at the specified indices and return their contents

        Args:
            index_list: List of cell indices (0-based) to delete

        Returns:
            List of deleted cell contents (NotebookNode objects) in the same order as input indices

        Raises:
            IndexError: When any index in index_list is out of range
        """

    # -- execution

    @abstractmethod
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

    # -- observation

    @abstractmethod
    def observe(self, callback: ChangeCallback) -> t.Callable[[], None]:
        """Call `callback` with a `NotebookChange` after every change of the
        notebook, local or received.

        The callback runs where the change is applied (the event loop for a
        received one): it must not block, and it must not edit the notebook.

        Returns:
            A function that stops the observation.
        """
