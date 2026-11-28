"""Error responses for ``responses=`` dicts, shaped as the API sends them.

FastAPI answers an error with ``{"detail": <string>}`` (a list for a 422), and
a 500 nothing handled is the plain text ``Internal Server Error``. The
OpenAPI examples must show those bodies.
"""

from __future__ import annotations

from typing import Any, Dict


def detail_response(description: str, detail: str) -> Dict[str, Any]:
    """A ``responses=`` entry whose example is ``{"detail": detail}``."""
    return {
        "description": description,
        "content": {"application/json": {"example": {"detail": detail}}},
    }


def server_error_response(description: str, detail: str) -> Dict[str, Any]:
    """A 500 entry. A failure a route catches answers JSON ``{"detail": ...}``;
    one nothing handled answers the plain text the server sends."""
    return {
        "description": (
            f"{description.rstrip('.')}. A failure the route catches answers a detail naming what"
            " failed (the example is one route's); anything else answers the plain text."
        ),
        "content": {
            "application/json": {"example": {"detail": detail}},
            "text/plain": {"example": "Internal Server Error"},
        },
    }
