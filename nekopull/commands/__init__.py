"""CLI subcommand handlers."""

from __future__ import annotations

from .inspect import command_forget, command_list, command_verify
from .lookup import command_lookup
from .manage import command_add, command_edit, command_remove
from .run import command_daemon, command_run

__all__ = [
    "command_add",
    "command_daemon",
    "command_edit",
    "command_forget",
    "command_list",
    "command_lookup",
    "command_remove",
    "command_run",
    "command_verify",
]
