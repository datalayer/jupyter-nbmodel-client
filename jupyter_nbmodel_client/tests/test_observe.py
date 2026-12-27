# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

"""`NotebookModel.observe`, the same on both backends."""

from __future__ import annotations

import pytest

from jupyter_nbmodel_client import (
    LoroNotebookModel,
    NotebookChange,
    NotebookModel,
    YNotebookModel,
)


class _YjsPair:
    """Two Yjs models of one notebook, synced by hand."""

    def __init__(self) -> None:
        self.here, self.there = YNotebookModel(), YNotebookModel()
        self.here._fix_model()
        self.sync()

    def sync(self) -> None:
        for source, target in ((self.here, self.there), (self.there, self.here)):
            update = source._doc.ydoc.get_update(target._doc.ydoc.get_state())
            target._doc.ydoc.apply_update(update)


class _LoroPair:
    """Two Loro models of one notebook, synced by hand."""

    def __init__(self) -> None:
        from loro import LoroDoc
        from loro_sync.kinds.notebook import NotebookHandler

        doc = LoroDoc()
        NotebookHandler().seed(doc)
        doc.commit()
        self.here, self.there = LoroNotebookModel(doc), LoroNotebookModel()
        self.sync()

    def sync(self) -> None:
        from loro import ExportMode

        for source, target in ((self.here, self.there), (self.there, self.here)):
            target.doc.import_(source.doc.export(ExportMode.Updates(target.doc.oplog_vv)))


@pytest.fixture(params=["loro", "yjs"])
def pair(request):
    return _LoroPair() if request.param == "loro" else _YjsPair()


def test_models_share_the_neutral_api(pair):
    assert isinstance(pair.here, NotebookModel)
    assert pair.here.backend in ("loro", "yjs")
    with pytest.raises(TypeError):
        NotebookModel()


def test_observe_reports_local_and_received_changes(pair):
    seen: list[NotebookChange] = []
    stop = pair.here.observe(seen.append)

    pair.here.add_code_cell("a = 1", id="a")
    pair.here.add_markdown_cell("# b", id="b")
    assert seen == [
        NotebookChange(local=True, cells=("a",), structure=True),
        NotebookChange(local=True, cells=("b",), structure=True),
    ]
    pair.here.set_cell_source(0, "a = 2")
    pair.here.set_cell_metadata(1, "tags", ["x"])
    assert seen[2:] == [
        NotebookChange(local=True, cells=("a",)),
        NotebookChange(local=True, cells=("b",)),
    ]
    pair.here.set_notebook_metadata("title", "T")
    assert seen[4:] == [NotebookChange(local=True, metadata=True)]

    pair.sync()
    assert [cell["source"] for cell in pair.there] == ["a = 2", "# b"]
    del seen[:]

    # Changed on the other side: received, not local.
    pair.there.set_cell_source(1, "# changed there")
    pair.sync()
    assert seen == [NotebookChange(local=False, cells=("b",))]
    assert pair.here.get_cell_source(1) == "# changed there"

    pair.there.delete_cell(0)
    pair.sync()
    assert seen[1:] == [NotebookChange(local=False, structure=True)]
    assert len(pair.here) == 1

    stop()
    pair.here.set_cell_source(0, "unobserved")
    assert len(seen) == 2


def test_observer_may_read_the_notebook(pair):
    sources: list[list[str]] = []
    pair.here.observe(lambda change: sources.append([cell["source"] for cell in pair.here]))

    pair.here.add_code_cell("first")
    pair.here.set_cell_source(0, "second")

    assert sources == [["first"], ["second"]]
