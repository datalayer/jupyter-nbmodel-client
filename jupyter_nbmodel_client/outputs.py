# Copyright (c) 2023-2024 Datalayer, Inc.
#
# BSD 3-Clause License

"""Kernel output messages turned into notebook outputs, whatever the model."""

from __future__ import annotations

import typing as t
from copy import deepcopy

from jupyter_nbmodel_client.base import current_api

try:
    from jupyter_kernel_client.client import output_hook
except ImportError:

    def output_hook(outputs: list[dict[str, t.Any]], message: dict[str, t.Any]) -> set[int]:
        # This is a very simple version - we highly recommend
        # having `jupyter_kernel_client` installed
        msg_type = message["header"]["msg_type"]
        if msg_type == "update_display_data":
            message = deepcopy(message)
            msg_type = "display_data"
            message["header"]["msg_type"] = msg_type

        if msg_type in ("display_data", "stream", "execute_result", "error"):
            output = current_api.output_from_msg(message)
            index = len(outputs)
            outputs.append(output)
            return {index}

        elif msg_type == "clear_output":
            size = len(outputs)
            outputs.clear()
            return set(range(size))

        return set()


def persistable_output(output: dict[str, t.Any]) -> dict[str, t.Any]:
    """Copy an output without the kernel protocol fields absent from the nbformat schema.

    ``transient`` is part of the kernel messaging protocol, not of the notebook format; see
    https://jupyter-client.readthedocs.io/en/stable/messaging.html#display-data. It must be
    kept in ``outputs`` for ``update_display_data`` matching, but a document may only contain
    schema-valid outputs.

    Args:
        output: The output to copy

    Returns:
        The output without its transient information
    """
    return {key: value for key, value in output.items() if key != "transient"}
