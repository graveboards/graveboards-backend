"""Typing literals enumerating role and request-status values."""

from __future__ import annotations

from typing import Literal

__all__ = ["RequestStatusIntLiteral", "RequestStatusLiteral", "RoleNameLiteral"]


RoleNameLiteral = Literal["admin"]
RequestStatusLiteral = Literal[
    "cancelled", "rejected", "pending", "accepted", "modded", "nominated", "ranked", "on_hold"
]
RequestStatusIntLiteral = Literal[-2, -1, 0, 1, 2, 3, 4, 5]
