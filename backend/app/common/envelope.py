"""Response envelope helpers matching docs/api.md conventions."""

from typing import Any


def success(data: Any) -> dict[str, Any]:
    return {"success": True, "data": data}


def failure(code: str, message: str, details: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"success": False, "error": error}
