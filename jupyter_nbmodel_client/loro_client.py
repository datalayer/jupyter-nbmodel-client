# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from loro import LoroDoc
from loro_sync.client import RoomClient, RoomError
from loro_sync.protocol import KIND_NOTEBOOK, ProtocolError, parse_room_path

from jupyter_nbmodel_client._version import VERSION
from jupyter_nbmodel_client.constants import DEFAULT_LOGGER, REQUEST_TIMEOUT
from jupyter_nbmodel_client.loro_model import LoroNotebookModel


def parse_loro_websocket_url(websocket_url: str) -> tuple[str, str, str | None]:
    """The rooms' base URL, the room id and the token of a notebook room URL
    (``<base>/notebook/<id>?token=<token>``)."""
    try:
        kind, room_id, token = parse_room_path(websocket_url)
    except ProtocolError as error:
        raise ValueError(f"Not a Loro notebook room URL: {websocket_url!r}") from error
    if kind != KIND_NOTEBOOK:
        raise ValueError(f"Not a notebook room: {websocket_url!r} is a {kind!r} room")
    parts = urlsplit(websocket_url)
    base_path = parts.path.rstrip("/").rsplit("/", 2)[0]
    return urlunsplit((parts.scheme, parts.netloc, base_path, "", "")), room_id, token


PRESENCE_SPACING = 0.002
"""Seconds between two presence publishes of one client."""


class LoroNbModelClient(LoroNotebookModel):
    """Client to one Jupyter notebook model held in a Loro room.

    The client keeps the model in step with the room, and reconnects after a
    lost connection, exchanging only what each side lacks.

    Args:
        websocket_url: Endpoint of the notebook's room:
            ``ws://…/notebook/<room id>?token=<token>``.
        path: [optional] Notebook path relative to the server root directory; default None
        username: [optional] Client user name; default to environment variable USER
        timeout: [optional] Request timeout in seconds; default to environment variable REQUEST_TIMEOUT
        log: [optional] Custom logger; default local logger
        reconnect: [optional] Reconnect after a lost connection; default True

    Examples:

    When connecting to a Jupyter server, you can leverage the get_jupyter_loro_websocket_url
    helper:

    >>> from jupyter_nbmodel_client import LoroNbModelClient, get_jupyter_loro_websocket_url
    >>> ws_url = get_jupyter_loro_websocket_url(
    >>>     "http://localhost:8888",
    >>>     "path/to/notebook.ipynb",
    >>>     "your-server-token"
    >>> )
    >>> async with LoroNbModelClient(ws_url) as notebook:
    >>>     notebook.add_code_cell("print('hello')")
    """

    user_agent: str = f"Datalayer-LoroNbModelClient/{VERSION}"
    """User agent used to identify the nbmodel client type in the presence state."""

    def __init__(
        self,
        websocket_url: str,
        path: str | None = None,
        username: str = os.environ.get("USER", "username"),
        timeout: float = REQUEST_TIMEOUT,
        log: logging.Logger | None = None,
        reconnect: bool = True,
    ) -> None:
        super().__init__()
        self._ws_url = websocket_url
        self._base_url, self._room_id, self._token = parse_loro_websocket_url(websocket_url)
        self._path = path or websocket_url
        self._username = username
        self._timeout = timeout
        self._log = log or DEFAULT_LOGGER
        self._reconnect = reconnect
        self._client: RoomClient | None = None
        self._selection: Any = None
        self._focused = True
        self._user_fields: dict[str, Any] = {}
        self._presence_timer: asyncio.TimerHandle | None = None
        self._presence_sent = 0.0

    @property
    def path(self) -> str:
        """Document path relative to the server root path."""
        return self._path

    @property
    def room_id(self) -> str:
        """The id of the notebook's room: the `document_id` of an execution request."""
        return self._room_id

    @property
    def server_url(self) -> str:
        """Client server url."""
        parts = urlsplit(self._ws_url)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))

    @property
    def synced(self) -> bool:
        """Whether the model is synced or not."""
        return self._client is not None and self._client.synced

    @property
    def username(self) -> str:
        """Client owner username."""
        return self._username

    @property
    def read_only(self) -> bool:
        """Whether the room only lets this client view the notebook: its
        edits are then not accepted."""
        return self._client is not None and self._client.read_only

    async def __aenter__(self) -> LoroNbModelClient:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_value, exc_tb) -> None:
        await self.stop()

    def _connected(self) -> RoomClient:
        if self._client is None:
            raise RuntimeError("The client is not connected.")
        return self._client

    async def start(self) -> None:
        """Start the nbmodel client."""
        if self._client is not None:
            raise RuntimeError("The client is already connected.")
        self._log.info("Starting the nbmodel client…")
        client = RoomClient(
            self._base_url,
            KIND_NOTEBOOK,
            self._room_id,
            token=self._token,
            reconnect=self._reconnect,
            open_timeout=self._timeout,
        )
        client.user.update(
            {"name": self._username, "agent": self.user_agent, **self._user_fields}
        )
        self._set_doc(client.doc)
        self._log.debug("Waiting for model synchronization…")
        try:
            await client.connect(self._timeout)
        except (RoomError, OSError, asyncio.TimeoutError, TimeoutError) as error:
            self._set_doc(LoroDoc())
            emsg = f"Document {self._path} failed to sync: {error!r}."
            raise RuntimeError(emsg) from error
        self._client = client
        self._send_presence()

    async def stop(self) -> None:
        """Stop and reset the nbmodel client."""
        client, self._client = self._client, None
        if self._presence_timer is not None:
            self._presence_timer.cancel()
            self._presence_timer = None
        if client is None:
            return
        self._log.info("Stopping the nbmodel client…")
        # What is queued is sent before the socket closes.
        await client.close()
        self._set_doc(LoroDoc())

    async def wait_until_synced(self) -> None:
        """Wait until the model is synced."""
        await self._connected().wait_synced()

    async def flush(self) -> None:
        """Wait until every local change was written to the socket."""
        await self._connected().flush()

    # -- presence, with the names of the Yjs awareness API

    def get_local_client_id(self) -> int:
        """Get the local client ID.

        This is the identifier of the nbmodel client communicated to all peers
        (the Loro peer id).

        Returns:
            The local client ID.
        """
        return int(self._connected().peer_id)

    def get_connected_peers(self) -> list[int]:
        """Get the connected peer client IDs.

        Returns:
            A list of the connected peer client IDs.
        """
        return [int(peer_id) for peer_id in self._connected().peers()]

    def get_peer_state(self, client_id: int) -> dict[str, Any] | None:
        """Get the presence of a connected peer:
        ``{"user", "kind", "selection", "focused", "at"}``.

        Returns:
            The peer's presence, None when it has none.
        """
        client = self._connected()
        client.presence.remove_outdated()
        return client.presence.get_all_states().get(str(client_id))

    def set_local_state_field(self, key: str, value: Any) -> None:
        """Sets a field of the presence shared with the peer clients.

        Args:
            key: ``user`` (a dict merged into this client's identity),
                ``selection`` (``{"cell": <cell id>, "anchor"?, "focus"?}`` or None)
                or ``focused`` (a bool).
            value: The value associated with the field.
        """
        if key == "user":
            if not isinstance(value, dict):
                raise ValueError("The presence user is a dict")
            self._user_fields.update(value)
            if self._client is not None:
                self._client.user.update(value)
        elif key == "selection":
            self._selection = value
        elif key == "focused":
            self._focused = bool(value)
        else:
            raise ValueError(
                f"Unknown presence field {key!r}: a Loro room shares user, selection and focused"
            )
        self._publish_presence()

    def _publish_presence(self) -> None:
        """Publishes the presence, once for the fields set in one go.

        A presence store keeps the latest value by a millisecond clock and
        drops a second value stamped with the same millisecond: two publishes
        are therefore kept at least `PRESENCE_SPACING` apart.
        """
        if self._client is None or self._presence_timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Called off the event loop: nothing to schedule on.
            self._send_presence()
            return
        delay = max(0.0, self._presence_sent + PRESENCE_SPACING - time.monotonic())
        self._presence_timer = loop.call_later(delay, self._send_presence)

    def _send_presence(self) -> None:
        self._presence_timer = None
        if self._client is not None:
            self._presence_sent = time.monotonic()
            self._client.set_presence(self._selection, focused=self._focused)
