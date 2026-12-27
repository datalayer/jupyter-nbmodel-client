# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import logging
from urllib.parse import quote, urlencode, urljoin

from jupyter_nbmodel_client.base import BACKEND_LORO, BACKEND_YJS, BACKENDS
from jupyter_nbmodel_client.constants import DEFAULT_LOGGER, HTTP_PROTOCOL_REGEXP, REQUEST_TIMEOUT
from jupyter_nbmodel_client.utils import fetch, url_path_join

DATALAYER_SYNC_ENDPOINT = "/api/spacer/v1/sync"
"""The door of the Loro rooms on Datalayer spacer."""


def get_notebook_websocket_url(
    server_url: str,
    path: str,
    provider: "jupyter" | "datalayer" = "jupyter",
    token: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
    log: logging.Logger | None = None,
    headers: dict[str, str] | None = None,
    backend: "loro" | "yjs" = BACKEND_LORO,
) -> str:
    """Get the websocket endpoint to connect to a collaborative Jupyter notebook.

    Args:
        server_url: Jupyter Server URL
        provider: jupyter or datalayer
        path: Notebook path relative to the server root directory
        token: [optional] Jupyter Server authentication token; default None
        timeout: [optional] Request timeout in seconds; default to environment variable REQUEST_TIMEOUT
        log: [optional] Custom logger; default local logger
        headers: [optional] Extra HTTP headers for the session request, e.g. Cookie and
            X-XSRFToken for cookie/XSRF-protected servers; default None
        backend: [optional] The CRDT the server holds the notebook in, ``loro`` or ``yjs``;
            default ``loro``. The endpoint is for the client of the same backend
            (see `get_notebook_client`).

    Returns:
        The websocket endpoint
    """
    if backend not in BACKENDS:
        raise ValueError(f"Unknown backend {backend!r}: one of {BACKENDS}")
    if provider not in ("jupyter", "datalayer"):
        raise ValueError(f"Unknown provider {provider!r}: jupyter or datalayer")
    getters = {
        ("jupyter", BACKEND_LORO): get_jupyter_loro_websocket_url,
        ("datalayer", BACKEND_LORO): get_datalayer_loro_websocket_url,
        ("jupyter", BACKEND_YJS): get_jupyter_notebook_websocket_url,
        ("datalayer", BACKEND_YJS): get_datalayer_notebook_websocket_url,
    }
    return getters[(provider, backend)](server_url, path, token, timeout, log, headers)


def get_jupyter_loro_websocket_url(
    server_url: str,
    path: str,
    token: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
    log: logging.Logger | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    """Get the websocket endpoint of the Loro room of a notebook on a Jupyter
    server (jupyter-server-nbmodel with its Loro backend).

    Args:
        server_url: Jupyter Server URL
        path: Notebook path relative to the server root directory
        token: [optional] Jupyter Server authentication token; default None
        timeout: [optional] Request timeout in seconds; default to environment variable REQUEST_TIMEOUT
        log: [optional] Custom logger; default local logger
        headers: [optional] Extra HTTP headers for the session request; default None

    Returns:
        The websocket endpoint: ``ws…/api/loro/ws/notebook/<room id>?token=<token>``
    """
    (log or DEFAULT_LOGGER).debug("Request the notebook room from the Jupyter server.")
    response = fetch(
        url_path_join(server_url, "/api/loro/session", quote(path)),
        token,
        method="PUT",
        json={"format": "json", "type": "notebook"},
        timeout=timeout,
        headers=headers,
    )
    content = response.json()

    base_ws_url = HTTP_PROTOCOL_REGEXP.sub("ws", server_url, 1)
    room_url = url_path_join(
        base_ws_url, "api/loro/ws", content["type"], quote(content["roomId"], safe="")
    )
    if token is not None:
        room_url += "?" + urlencode({"token": token})
    return room_url


def get_datalayer_loro_websocket_url(
    server_url: str,
    room_id: str,
    token: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
    log: logging.Logger | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    """Get the websocket endpoint of the Loro room of a notebook on Datalayer
    spacer.

    Args:
        server_url: Datalayer Server URL
        room_id: Document ID to connect to
        token: [optional] Datalayer Server JWT authentication token; default None
        timeout: [optional] Request timeout in seconds; default to environment variable REQUEST_TIMEOUT
        log: [optional] Custom logger; default local logger
        headers: [optional] Extra HTTP headers for the door request; default None

    Returns:
        The websocket endpoint:
        ``ws…/api/spacer/v1/sync/ws/notebook/<room id>?token=<room token>``
    """
    (log or DEFAULT_LOGGER).debug("Request the notebook room from the Datalayer server.")
    # The door answers where the rooms are and a token to enter this one.
    response = fetch(
        url_path_join(server_url, DATALAYER_SYNC_ENDPOINT, "notebook", quote(room_id, safe="")),
        token,
        method="GET",
        timeout=timeout,
        headers=headers,
    )
    content = response.json()
    endpoint, kind, room_token = content.get("endpoint"), content.get("kind"), content.get("token")
    if not endpoint or not room_token:
        emsg = f"Failed to fetch the room of {room_id}: {content.get('message', '')}"
        raise ValueError(emsg)
    if kind != "notebook":
        emsg = f"Document {room_id} is a {kind}, not a notebook"
        raise ValueError(emsg)

    # The endpoint is the base of the rooms' websocket, relative to the
    # door's origin; a room is at `<endpoint>/<kind>/<room id>`.
    base_ws_url = urljoin(HTTP_PROTOCOL_REGEXP.sub("ws", server_url, 1), endpoint)
    room_url = url_path_join(base_ws_url, kind, quote(room_id, safe=""))
    return room_url + "?" + urlencode({"token": room_token})


def get_jupyter_notebook_websocket_url(
    server_url: str,
    path: str,
    token: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
    log: logging.Logger | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    """Get the websocket endpoint to connect to a collaborative Jupyter notebook.

    Args:
        server_url: Jupyter Server URL
        path: Notebook path relative to the server root directory
        token: [optional] Jupyter Server authentication token; default None
        timeout: [optional] Request timeout in seconds; default to environment variable REQUEST_TIMEOUT
        log: [optional] Custom logger; default local logger
        headers: [optional] Extra HTTP headers for the session request, e.g. Cookie and
            X-XSRFToken for cookie/XSRF-protected servers; default None

    Returns:
        The websocket endpoint
    """
    (log or DEFAULT_LOGGER).debug("Request the session ID from the Jupyter server.")
    # Fetch a session ID.
    response = fetch(
        url_path_join(server_url, "/api/collaboration/session", quote(path)),
        token,
        method="PUT",
        json={"format": "json", "type": "notebook"},
        timeout=timeout,
        headers=headers,
    )

    response.raise_for_status()
    content = response.json()

    room_id = f"{content['format']}:{content['type']}:{content['fileId']}"

    base_ws_url = HTTP_PROTOCOL_REGEXP.sub("ws", server_url, 1)
    room_url = url_path_join(base_ws_url, "api/collaboration/room", room_id)
    params = {"sessionId": content["sessionId"]}
    if token is not None:
        params["token"] = token
    room_url += "?" + urlencode(params)
    return room_url


def get_datalayer_notebook_websocket_url(
    server_url: str,
    room_id: str,
    token: str | None = None,
    timeout: float = REQUEST_TIMEOUT,
    log: logging.Logger | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    """Get the websocket endpoint to connect to a collaborative notebook
    on Datalayer spacer.

    Args:
        server_url: Datalayer Server URL
        room_id: Document ID to connect to
        token: [optional] Datalayer Server JWT authentication token; default None
        timeout: [optional] Request timeout in seconds; default to environment variable REQUEST_TIMEOUT
        log: [optional] Custom logger; default local logger
        headers: [optional] Extra HTTP headers for the session request, e.g. Cookie and
            X-XSRFToken for cookie/XSRF-protected servers; default None

    Returns:
        The websocket endpoint
    """
    DATALAYER_DOCUMENTS_ENDPOINT = "/api/spacer/v1/documents"
    (log or DEFAULT_LOGGER).debug("Request the session ID from the Datalayer server.")
    # Fetch a session ID
    response = fetch(
        url_path_join(server_url, DATALAYER_DOCUMENTS_ENDPOINT, room_id),
        token,
        method="GET",
        timeout=timeout,
        headers=headers,
    )

    response.raise_for_status()
    content = response.json()
    session_id = content.get("sessionId") if content.get("success", False) else ""

    if not session_id:
        emsg = f"Failed to fetch session_id: {content.get('message', '')}"
        raise ValueError(emsg)

    base_ws_url = HTTP_PROTOCOL_REGEXP.sub("ws", server_url, 1)
    # The websocket lives one segment deeper than the session endpoint: the
    # session is fetched from `/documents/{id}`, but the room is served from
    # `/documents/ws/{id}`. Reusing the session path for the socket produced a
    # 403 on the upgrade — and, because a refused socket leaves the document
    # simply unsynced rather than raising, an *empty* notebook that accepted
    # edits and discarded them. Silent, and indistinguishable from a notebook
    # that really had no cells.
    room_url = url_path_join(base_ws_url, DATALAYER_DOCUMENTS_ENDPOINT, "ws", room_id)
    params = {"sessionId": session_id}
    if token is not None:
        params["token"] = token
    room_url += "?" + urlencode(params)
    return room_url
