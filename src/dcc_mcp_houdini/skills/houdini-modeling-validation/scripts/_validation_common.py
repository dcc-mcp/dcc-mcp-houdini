"""Shared helpers for the Houdini modeling validation skill."""

from __future__ import annotations

from typing import Any, Optional

from dcc_mcp_core.verification.schemas import SCHEMA_MODEL_STATE, validate_state_export

CHECK_NAMES = ("parts", "hierarchy", "materials", "uv_coverage", "non_manifold", "euler")
REVIEW_VIEWS = ("front", "side", "top", "three_quarter")
DEFAULT_RESOLUTION = (1920, 1080)


def call(value: Any, method: str, default: Any = None, *args: Any) -> Any:
    """Call *method* on *value*, returning *default* when unavailable or failing."""
    function = getattr(value, method, None)
    if not callable(function):
        return default
    try:
        return function(*args)
    except Exception:  # noqa: BLE001
        return default


def vector(value: Any, length: int = 3) -> Optional[list[float]]:
    """Convert a bounded HOM vector to a JSON-safe float list."""
    if value is None:
        return None
    try:
        return [float(value[index]) for index in range(length)]
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def path_of(node: Any) -> Optional[str]:
    """Return a HOM node path without raising."""
    value = call(node, "path")
    return str(value) if value is not None else None


def state_is_valid(state: Any) -> bool:
    """Return whether *state* satisfies the versioned Core model-state schema."""
    if not isinstance(state, dict) or state.get("schema_name") != SCHEMA_MODEL_STATE:
        return False
    try:
        validate_state_export(state, SCHEMA_MODEL_STATE)
    except Exception:  # noqa: BLE001
        return False
    return True


def normalized_unavailable(state: dict) -> set[str]:
    """Return the check names explicitly declared unavailable in *state*."""
    raw = state.get("unavailable") or []
    if not isinstance(raw, (list, tuple)):
        return set()
    return {str(name) for name in raw if str(name) in CHECK_NAMES}


def review_view_plan(
    views: tuple[str, ...] = REVIEW_VIEWS,
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
) -> list[dict[str, Any]]:
    """Return the deterministic fixed-view capture plan used by Core."""
    return [{"view": view, "target": "active_viewport", "resolution": [resolution[0], resolution[1]]} for view in views]
