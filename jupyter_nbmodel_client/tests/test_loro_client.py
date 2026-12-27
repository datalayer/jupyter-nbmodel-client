# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

"""The Loro client against an in-process room server."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import nbformat
import pytest
from loro_sync.kinds.notebook import NotebookModel as LoroNotebook
from loro_sync.rooms import MemoryStore, RoomServer, serve_websockets

import jupyter_nbmodel_client.helpers as helpers_module
from jupyter_nbmodel_client import (
    LoroNbModelClient,
    NbModelClient,
    NotebookChange,
    NotebookModel,
    get_notebook_client,
    get_notebook_websocket_url,
)
from jupyter_nbmodel_client.loro_client import parse_loro_websocket_url


@dataclass
class Rooms:
    base_url: str
    server: RoomServer
    store: MemoryStore

    def url(self, room_id: str = "nb-1", token: str | None = "writer") -> str:  # noqa: S107
        url = f"{self.base_url}/notebook/{room_id}"
        return url if token is None else f"{url}?token={token}"

    def seed(self, room_id: str, *cells: dict) -> None:
        """Store a notebook the room is loaded from."""
        self.store.canonicals[("notebook", room_id)] = {
            "cells": list(cells),
            "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3"}},
            "nbformat": 4,
            "nbformat_minor": 5,
        }

    def notebook(self, room_id: str = "nb-1") -> LoroNotebook:
        """The room's notebook, as the server holds it."""
        return LoroNotebook(self.server.get_room("notebook", room_id).doc)

    def sources(self, room_id: str = "nb-1") -> list[str]:
        """The cell sources of the room's notebook."""
        return [cell["source"] for cell in self.notebook(room_id).as_dict()["cells"]]


@pytest.fixture
async def rooms(unused_port):
    """A room server: the token `writer` may update, `reader` may view."""

    async def admit(request):
        return {"writer": "update", "reader": "view"}.get(request.token)

    store = MemoryStore()
    server = RoomServer(store, admit=admit)
    listener = await serve_websockets(server, "localhost", unused_port)
    try:
        yield Rooms(f"ws://localhost:{unused_port}", server, store)
    finally:
        listener.close()
        await listener.wait_closed()
        await server.shutdown()


async def eventually(predicate, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("The condition was not met in time.")
        await asyncio.sleep(0.01)


def _code(source: str, cell_id: str) -> dict:
    return {
        "id": cell_id,
        "cell_type": "code",
        "source": source,
        "metadata": {},
        "execution_count": None,
        "outputs": [],
    }


async def test_create_notebook_context_manager(rooms):
    async with LoroNbModelClient(rooms.url()) as notebook:
        assert isinstance(notebook, NotebookModel)
        assert notebook.backend == "loro"
        assert notebook.synced
        assert len(notebook) == 0
        notebook.add_code_cell("print('hello')")
        await notebook.flush()
        await eventually(lambda: len(rooms.notebook()) == 1)

    assert rooms.notebook().as_dict()["cells"][0]["source"] == "print('hello')"


async def test_create_notebook_no_context_manager(rooms):
    notebook = LoroNbModelClient(rooms.url(), username="ada")
    assert not notebook.synced
    assert len(notebook) == 0
    assert notebook.as_dict() == {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}

    await notebook.start()
    try:
        assert notebook.synced
        assert notebook.username == "ada"
        assert notebook.room_id == "nb-1"
        assert notebook.server_url == rooms.url(token=None)
        with pytest.raises(RuntimeError, match="already connected"):
            await notebook.start()
        notebook.add_markdown_cell("# Title")
        await notebook.flush()
    finally:
        await notebook.stop()

    # Stopped, the model is empty again and the client can start over.
    assert not notebook.synced
    assert len(notebook) == 0
    async with notebook:
        assert [cell["source"] for cell in notebook] == ["# Title"]


async def test_loads_an_existing_notebook(rooms):
    rooms.seed("nb-2", {"id": "m", "cell_type": "markdown", "source": "# Hi", "metadata": {}},
               _code("1 + 1", "c"))

    async with LoroNbModelClient(rooms.url("nb-2")) as notebook:
        assert len(notebook) == 2
        assert notebook[0] == nbformat.NotebookNode(
            id="m", cell_type="markdown", source="# Hi", metadata={}
        )
        assert notebook.get_cell_source(1) == "1 + 1"
        assert notebook.cell_ids == ["m", "c"]
        assert notebook.nbformat == 4
        assert notebook.nbformat_minor == 5
        assert notebook.metadata == {"kernelspec": {"name": "python3", "display_name": "Python 3"}}
        assert notebook.get_notebook_metadata("kernelspec") == {"name": "python3", "display_name": "Python 3"}
        assert notebook.get_notebook_metadata("missing", 3) == 3
        nbformat.validate(nbformat.from_dict(notebook.as_dict()))


async def test_set_cell_source(rooms):
    async with LoroNbModelClient(rooms.url()) as notebook:
        index = notebook.add_code_cell("print('hello')")
        notebook.set_cell_source(index, "1 + 1")
        assert notebook[index]["source"] == "1 + 1"
        await notebook.flush()
        await eventually(lambda: rooms.sources() == ["1 + 1"])


async def test_insert_cells_of_every_type(rooms):
    async with LoroNbModelClient(rooms.url()) as notebook:
        notebook.add_code_cell("first")
        notebook.insert_cell(0, "import pandas as pd", cell_type="code")
        notebook.insert_cell(1, "# Analysis", cell_type="markdown")
        notebook.insert_cell(2, "raw text", cell_type="raw")
        notebook.insert_cell(-1, "at the end", cell_type="code", metadata={"tags": ["last"]})
        notebook.insert_raw_cell(0, "very first")
        assert notebook.add_raw_cell("the last") == 6

        assert [(cell["cell_type"], cell["source"]) for cell in notebook] == [
            ("raw", "very first"),
            ("code", "import pandas as pd"),
            ("markdown", "# Analysis"),
            ("raw", "raw text"),
            ("code", "first"),
            ("code", "at the end"),
            ("raw", "the last"),
        ]
        assert notebook.get_cell_metadata(5, "tags") == ["last"]
        assert notebook.get_cell_metadata(5, "missing", "default") == "default"
        assert notebook[1]["outputs"] == []
        assert notebook[1]["execution_count"] is None
        nbformat.validate(nbformat.from_dict(notebook.as_dict()))


async def test_insert_cell_invalid_type_and_index(rooms):
    async with LoroNbModelClient(rooms.url()) as notebook:
        notebook.add_code_cell("first")
        with pytest.raises(ValueError, match="Invalid cell type"):
            notebook.insert_cell(0, "x", cell_type="invalid")
        with pytest.raises(IndexError):
            notebook.insert_cell(10, "x", cell_type="code")
        with pytest.raises(IndexError):
            notebook.insert_cell(-2, "x", cell_type="code")
        assert len(notebook) == 1


async def test_delete_cells(rooms):
    async with LoroNbModelClient(rooms.url()) as notebook:
        for index in range(6):
            notebook.add_code_cell(f"cell {index}")

        deleted = notebook.delete_cell(1)
        assert deleted["cell_type"] == "code"
        assert deleted["source"] == "cell 1"
        assert [cell["source"] for cell in notebook] == [
            "cell 0", "cell 2", "cell 3", "cell 4", "cell 5",
        ]

        with pytest.raises(IndexError):
            notebook.delete_cell(10)
        with pytest.raises(IndexError):
            notebook.delete_cell(-1)

        many = notebook.delete_many_cells([3, 0, 2])
        assert [cell["source"] for cell in many] == ["cell 4", "cell 0", "cell 3"]
        assert [cell["source"] for cell in notebook] == ["cell 2", "cell 5"]
        assert notebook.delete_many_cells([]) == []
        with pytest.raises(IndexError):
            notebook.delete_many_cells([0, 7])

        del notebook[0]
        notebook[0] = nbformat.v4.new_markdown_cell("replaced")
        assert [(cell["cell_type"], cell["source"]) for cell in notebook] == [
            ("markdown", "replaced")
        ]
        await notebook.flush()
        await eventually(lambda: rooms.sources() == ["replaced"])


async def test_metadata(rooms):
    async with LoroNbModelClient(rooms.url()) as notebook:
        index = notebook.add_code_cell("x")
        notebook.set_cell_metadata(index, "tags", ["a"])
        notebook.set_cell_metadata(index, "tags", ["a", "b"])
        notebook.set_notebook_metadata("language", {"name": "python"})
        assert notebook.get_cell_metadata(index, "tags") == ["a", "b"]
        assert notebook.metadata == {"language": {"name": "python"}}

        notebook.metadata = {"title": "T"}
        assert notebook.metadata == {"title": "T"}
        await notebook.flush()
        await eventually(lambda: rooms.notebook().metadata == {"title": "T"})


async def test_two_clients_share_the_notebook(rooms):
    async with LoroNbModelClient(rooms.url()) as first, LoroNbModelClient(rooms.url()) as second:
        first.add_code_cell("a = 1")
        await eventually(lambda: len(second) == 1)
        second.set_cell_source(0, "a = 2")
        second.add_markdown_cell("from the second")
        await eventually(lambda: len(first) == 2)

        assert first.as_dict() == second.as_dict()
        assert first.get_cell_source(0) == "a = 2"


async def test_observe_tells_local_from_remote_and_which_cells(rooms):
    rooms.seed("nb-3", _code("a", "a"), _code("b", "b"))
    async with LoroNbModelClient(rooms.url("nb-3")) as first, LoroNbModelClient(
        rooms.url("nb-3")
    ) as second:
        seen: list[NotebookChange] = []
        stop = second.observe(seen.append)

        second.set_cell_source(1, "b = 2")
        assert seen == [NotebookChange(local=True, cells=("b",))]

        first.set_cell_source(0, "a = 1")
        await eventually(lambda: len(seen) == 2)
        assert seen[1] == NotebookChange(local=False, cells=("a",))

        first.add_code_cell("c", id="c")
        await eventually(lambda: len(seen) == 3)
        assert seen[2] == NotebookChange(local=False, cells=("c",), structure=True)

        first.delete_cell(0)
        await eventually(lambda: len(seen) == 4)
        assert seen[3] == NotebookChange(local=False, structure=True)

        first.set_notebook_metadata("title", "T")
        await eventually(lambda: len(seen) == 5)
        assert seen[4] == NotebookChange(local=False, metadata=True)

        # What the server writes while it executes a cell.
        rooms.notebook("nb-3").append_output(
            "b", {"output_type": "stream", "name": "stdout", "text": "out"}
        )
        await eventually(lambda: len(seen) == 6)
        assert seen[5] == NotebookChange(local=False, cells=("b",))
        assert second[0]["outputs"] == [
            {"output_type": "stream", "name": "stdout", "text": "out"}
        ]

        stop()
        second.set_cell_source(0, "unobserved")
        assert len(seen) == 6


async def test_presence_with_the_awareness_names(rooms):
    async with LoroNbModelClient(rooms.url(), username="ada") as first, LoroNbModelClient(
        rooms.url(), username="bob"
    ) as second:
        first_id, second_id = first.get_local_client_id(), second.get_local_client_id()
        assert isinstance(first_id, int) and first_id != second_id

        await eventually(lambda: first.get_connected_peers() == [second_id])
        await eventually(lambda: second.get_connected_peers() == [first_id])
        state = first.get_peer_state(second_id)
        assert state["kind"] == "notebook"
        assert state["user"]["name"] == "bob"
        assert state["user"]["id"] == str(second_id)
        assert state["user"]["agent"] == LoroNbModelClient.user_agent
        assert state["selection"] is None
        assert first.get_peer_state(first_id)["user"]["name"] == "ada"
        assert first.get_peer_state(12345) is None

        cell = second.add_code_cell("x")
        selection = {"cell": second.cell_ids[cell], "anchor": 0, "focus": 1}
        second.set_local_state_field("selection", selection)
        second.set_local_state_field("user", {"avatarUrl": "https://example.org/bob.png"})
        second.set_local_state_field("focused", False)
        await eventually(lambda: first.get_peer_state(second_id)["focused"] is False)
        state = first.get_peer_state(second_id)
        assert state["selection"] == selection
        assert state["user"]["avatarUrl"] == "https://example.org/bob.png"

        with pytest.raises(ValueError, match="Unknown presence field"):
            second.set_local_state_field("cursor", 3)

    # Gone with its connection.
    disconnected = LoroNbModelClient(rooms.url())
    with pytest.raises(RuntimeError, match="not connected"):
        disconnected.get_local_client_id()


async def test_a_reader_cannot_edit(rooms):
    async with LoroNbModelClient(rooms.url(token="writer")) as writer:  # noqa: S106
        writer.add_code_cell("kept")
        await writer.flush()
        async with LoroNbModelClient(rooms.url(token="reader")) as reader:  # noqa: S106
            assert reader.read_only
            assert not writer.read_only
            assert reader.get_cell_source(0) == "kept"
            reader.set_cell_source(0, "refused")
            await reader.flush()
            await asyncio.sleep(0.2)
            assert rooms.notebook().get_cell_source(0) == "kept"


async def test_start_fails_on_a_refused_or_missing_room(rooms, unused_tcp_port_factory):
    refused = LoroNbModelClient(rooms.url(token="stranger"), path="refused.ipynb")  # noqa: S106
    with pytest.raises(RuntimeError, match=r"refused.ipynb failed to sync.*4003"):
        await refused.start()
    assert not refused.synced

    nowhere = LoroNbModelClient(
        f"ws://localhost:{unused_tcp_port_factory()}/notebook/nb-1", timeout=0.5, reconnect=False
    )
    with pytest.raises(RuntimeError, match="failed to sync"):
        await nowhere.start()

    with pytest.raises(ValueError, match="Not a notebook room"):
        LoroNbModelClient(f"{rooms.base_url}/document/doc-1")
    with pytest.raises(ValueError, match="Not a Loro notebook room URL"):
        LoroNbModelClient("ws://localhost")


class _FakeKernelClient:
    """Emits the given messages for whatever it executes."""

    def __init__(self, messages: list[dict], status: str = "ok"):
        self.messages = messages
        self.status = status
        self.executed: list[tuple[str, dict]] = []

    def execute_interactive(self, source, output_hook, **kwargs):
        self.executed.append((source, kwargs))
        for message in self.messages:
            output_hook(message)
        return {"content": {"status": self.status, "execution_count": 4}}


def _stream(text: str, name: str = "stdout") -> dict:
    return {"header": {"msg_type": "stream"}, "content": {"name": name, "text": text}}


def _display(value: str) -> dict:
    return {
        "header": {"msg_type": "display_data"},
        "content": {"data": {"text/plain": value}, "metadata": {}},
    }


async def test_execute_cell_writes_the_outputs_into_the_room(rooms):
    rooms.seed("nb-4", _code("print('a')", "run"))
    kernel = _FakeKernelClient([_stream("a\n"), _display("shown"), _stream("é😀\n", "stderr")])

    async with LoroNbModelClient(rooms.url("nb-4")) as notebook, LoroNbModelClient(
        rooms.url("nb-4")
    ) as watcher:
        states: list[str] = []
        watcher.observe(
            lambda change: states.append(
                LoroNotebook(watcher.doc).get_execution_state("run")
            )
        )
        # Off the event loop, as a blocking kernel client is used.
        result = await asyncio.to_thread(notebook.execute_cell, 0, kernel, timeout=3)

        assert kernel.executed[0][0] == "print('a')"
        assert kernel.executed[0][1]["allow_stdin"] is False
        assert kernel.executed[0][1]["timeout"] == 3
        assert result["status"] == "ok"
        assert result["execution_count"] == 4
        assert len(result["outputs"]) == 3

        expected = [
            {"output_type": "stream", "name": "stdout", "text": "a\n"},
            {"output_type": "display_data", "data": {"text/plain": "shown"}, "metadata": {}},
            {"output_type": "stream", "name": "stderr", "text": "é😀\n"},
        ]
        assert notebook[0]["outputs"] == expected
        assert notebook[0]["execution_count"] == 4
        await eventually(lambda: watcher[0]["execution_count"] == 4)
        assert watcher[0]["outputs"] == expected
        assert states[0] == "running" and states[-1] == "idle"
        nbformat.validate(nbformat.from_dict(watcher.as_dict()))


async def test_execute_cell_clears_and_rejects_markdown(rooms):
    rooms.seed(
        "nb-5",
        {"id": "m", "cell_type": "markdown", "source": "# Hi", "metadata": {}},
        {**_code("x", "run"), "outputs": [{"output_type": "stream", "name": "stdout", "text": "old"}]},
    )
    clear = {"header": {"msg_type": "clear_output"}, "content": {"wait": False}}
    kernel = _FakeKernelClient([_stream("gone"), clear, _stream("kept")], status="error")

    async with LoroNbModelClient(rooms.url("nb-5")) as notebook:
        result = notebook.execute_cell(1, kernel)

        assert result["status"] == "error"
        assert notebook[1]["outputs"] == [
            {"output_type": "stream", "name": "stdout", "text": "kept"}
        ]
        with pytest.raises(ValueError, match="not a code cell"):
            notebook.execute_cell(0, kernel)


def test_parse_loro_websocket_url():
    assert parse_loro_websocket_url("ws://host:8888/base/api/loro/ws/notebook/abc?token=t") == (
        "ws://host:8888/base/api/loro/ws",
        "abc",
        "t",
    )
    assert parse_loro_websocket_url("wss://host/notebook/a%20b") == ("wss://host", "a b", None)


def test_get_notebook_client_picks_the_backend(rooms_url="ws://localhost:1/notebook/nb-1"):
    assert isinstance(get_notebook_client(rooms_url), LoroNbModelClient)
    loro = get_notebook_client(rooms_url, backend="loro", username="ada", path="a.ipynb")
    assert (loro.username, loro.path, loro.backend) == ("ada", "a.ipynb", "loro")
    yjs = get_notebook_client("ws://localhost:1/api/collaboration/room/x", backend="yjs")
    assert isinstance(yjs, NbModelClient)
    assert isinstance(yjs, NotebookModel)
    assert yjs.backend == "yjs"
    with pytest.raises(ValueError, match="Unknown backend"):
        get_notebook_client(rooms_url, backend="automerge")


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


def test_jupyter_loro_websocket_url(monkeypatch):
    captured = {}

    def fake_fetch(request, token=None, **kwargs):
        captured.update(request=request, token=token, **kwargs)
        return _FakeResponse({"roomId": "file-id", "fileId": "file-id", "format": "json", "type": "notebook"})

    monkeypatch.setattr(helpers_module, "fetch", fake_fetch)

    url = get_notebook_websocket_url(
        "http://localhost:8888/base", "folder/my notebook.ipynb", token="t", headers={"Cookie": "c"}
    )

    assert captured["request"] == "http://localhost:8888/base/api/loro/session/folder/my%20notebook.ipynb"
    assert captured["method"] == "PUT"
    assert captured["token"] == "t"
    assert captured["headers"] == {"Cookie": "c"}
    assert url == "ws://localhost:8888/base/api/loro/ws/notebook/file-id?token=t"
    assert parse_loro_websocket_url(url) == ("ws://localhost:8888/base/api/loro/ws", "file-id", "t")


def test_datalayer_loro_websocket_url(monkeypatch):
    captured = {}

    def fake_fetch(request, token=None, **kwargs):
        captured.update(request=request, token=token, **kwargs)
        return _FakeResponse(
            {
                "endpoint": "/api/spacer/v1/sync/ws/notebook/01NB",
                "kind": "notebook",
                "token": "room token",
                "access": "update",
            }
        )

    monkeypatch.setattr(helpers_module, "fetch", fake_fetch)

    url = get_notebook_websocket_url(
        "https://prod1.datalayer.run", "01NB", provider="datalayer", token="jwt"
    )

    assert captured["request"] == "https://prod1.datalayer.run/api/spacer/v1/sync/notebook/01NB"
    assert captured["method"] == "GET"
    assert captured["token"] == "jwt"
    assert url == "wss://prod1.datalayer.run/api/spacer/v1/sync/ws/notebook/01NB?token=room+token"
    assert parse_loro_websocket_url(url)[1:] == ("01NB", "room token")

    monkeypatch.setattr(
        helpers_module,
        "fetch",
        lambda *args, **kwargs: _FakeResponse({"endpoint": "/x", "kind": "document", "token": "t"}),
    )
    with pytest.raises(ValueError, match="not a notebook"):
        get_notebook_websocket_url("https://prod1.datalayer.run", "01DOC", provider="datalayer")


def test_yjs_websocket_url_is_one_flag_away(monkeypatch):
    monkeypatch.setattr(
        helpers_module,
        "fetch",
        lambda *args, **kwargs: _FakeResponse(
            {"format": "json", "type": "notebook", "fileId": "file-id", "sessionId": "s"}
        ),
    )

    url = get_notebook_websocket_url("http://localhost:8888", "a.ipynb", backend="yjs")

    assert url.startswith("ws://localhost:8888/api/collaboration/room/json:notebook:file-id")
    with pytest.raises(ValueError, match="Unknown backend"):
        get_notebook_websocket_url("http://localhost:8888", "a.ipynb", backend="automerge")
