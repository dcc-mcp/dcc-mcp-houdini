"""Verify repeatable fixed-view reference-fit evidence for a Houdini SOP."""

from __future__ import annotations

import math
from typing import Any, Optional

from _validation_common import (
    CHECK_NAMES,  # noqa: E402
    DEFAULT_RESOLUTION,  # noqa: E402
    REVIEW_VIEWS,  # noqa: E402
    call,  # noqa: E402
    normalized_unavailable,  # noqa: E402
    path_of,  # noqa: E402
    review_view_plan,  # noqa: E402
    state_is_valid,  # noqa: E402
)
from dcc_mcp_core.skill import skill_entry, skill_error, skill_exception, skill_success
from dcc_mcp_core.verification.scene_spec import validate_scene_vs_spec, validate_spec_document

_MAX_CAPTURES = 16
_VIEWPORT_TARGETS = frozenset(("active_viewport", "viewport", "scene_viewer"))


def _resolution(value: Any) -> Optional[tuple[int, int]]:
    if value is None:
        return DEFAULT_RESOLUTION
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    width, height = value
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in (width, height)):
        return None
    return int(width), int(height)


def _views(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        return REVIEW_VIEWS
    views = tuple(str(item) for item in value)
    return views if all(item in REVIEW_VIEWS for item in views) and len(set(views)) == len(views) else ()


def _capture_failures(
    plan: list[dict[str, Any]],
    captures: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_view: dict[str, dict[str, Any]] = {}
    for capture in captures[:_MAX_CAPTURES]:
        if isinstance(capture, dict):
            by_view.setdefault(str(capture.get("view")), capture)
    failures: list[dict[str, Any]] = []
    for entry in plan:
        view = entry["view"]
        capture = by_view.get(view)
        if capture is None:
            failures.append({"view": view, "check": "missing", "message": "no capture for required view"})
            continue
        width, height = entry["resolution"]
        if capture.get("width") != width or capture.get("height") != height:
            failures.append(
                {
                    "view": view,
                    "check": "resolution",
                    "message": "capture resolution does not match the fixed view plan",
                }
            )
        target = capture.get("target")
        if target is None:
            failures.append({"view": view, "check": "missing", "message": "capture target is missing"})
        elif str(target) not in _VIEWPORT_TARGETS:
            failures.append({"view": view, "check": "target", "message": "capture target must be a viewport"})
        if capture.get("hidden") or capture.get("blocked"):
            failures.append({"view": view, "check": "hidden", "message": "window is hidden or blocked"})
        if capture.get("blank") or capture.get("is_blank"):
            failures.append({"view": view, "check": "blank", "message": "capture is blank"})
    return failures


def _numeric(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _vector3(value: Any) -> Optional[list[float]]:
    """Return a finite, non-boolean 3D numeric vector or None."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    numbers = [_numeric(item) for item in value]
    if any(number is None for number in numbers):
        return None
    return [float(number) for number in numbers]


def _bounds_of(state: dict[str, Any]) -> Optional[dict[str, list[float]]]:
    """Return the union of bounds across all meshes, or None if any is invalid."""
    meshes = state.get("meshes") or []
    if not isinstance(meshes, (list, tuple)):
        return None
    union_min: Optional[list[float]] = None
    union_max: Optional[list[float]] = None
    found = False
    for mesh in meshes:
        bounds = _parse_bounds(mesh.get("bounds")) if isinstance(mesh, dict) else None
        if bounds is None:
            return None
        found = True
        if union_min is None or union_max is None:
            union_min = list(bounds["min"])
            union_max = list(bounds["max"])
        else:
            union_min = [min(a, b) for a, b in zip(union_min, bounds["min"])]
            union_max = [max(a, b) for a, b in zip(union_max, bounds["max"])]
    if not found:
        return None
    return {"min": union_min, "max": union_max}


def _parse_bounds(bounds: Any) -> Optional[dict[str, list[float]]]:
    if not isinstance(bounds, dict):
        return None
    minimum = _vector3(bounds.get("min"))
    maximum = _vector3(bounds.get("max"))
    if minimum is None or maximum is None:
        return None
    if any(low > high for low, high in zip(minimum, maximum)):
        return None
    return {"min": minimum, "max": maximum}


def _reference_fit(
    state: dict[str, Any],
    reference_bounds: dict[str, list[float]],
    tolerance: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    unavailable = normalized_unavailable(state)
    observed = _bounds_of(state)
    reference = _parse_bounds(reference_bounds)
    details: dict[str, Any] = {
        "check": "reference_bounds",
        "tolerance": tolerance,
        "observed_bounds": observed,
        "reference_bounds": reference,
    }
    if "bounds" in unavailable or observed is None or reference is None:
        details["status"] = "unknown"
        details["message"] = "cooked or reference bounds are unavailable or malformed"
        return details, []
    raw_deltas = {
        "min": [abs(a - b) for a, b in zip(observed["min"], reference["min"])],
        "max": [abs(a - b) for a, b in zip(observed["max"], reference["max"])],
    }
    max_delta = max(raw_deltas["min"] + raw_deltas["max"])
    deltas = {
        "min": [round(value, 6) for value in raw_deltas["min"]],
        "max": [round(value, 6) for value in raw_deltas["max"]],
    }
    details["deltas"] = deltas
    details["max_delta"] = round(max_delta, 6)
    if max_delta > tolerance:
        details["status"] = "fail"
        details["message"] = "cooked bounds differ from reference beyond tolerance"
        return details, [{"check": "reference_bounds", "message": details["message"], "detail": deltas}]
    details["status"] = "pass"
    details["message"] = "cooked bounds match reference within tolerance"
    return details, []


def verify_reference_fit(
    node_path: str,
    state: Optional[dict[str, Any]] = None,
    spec: Optional[dict[str, Any]] = None,
    reference_bounds: Optional[dict[str, list[float]]] = None,
    tolerance: Optional[float] = 0.01,
    captures: Optional[list[dict[str, Any]]] = None,
    resolution: Optional[list[int]] = None,
    views: Optional[list[str]] = None,
    export_model_state: Optional[Any] = None,
) -> dict:
    """Validate model state, reference bounds, and fixed-view captures together.

    ``captures`` is a list of capture records keyed by ``view`` with ``width``,
    ``height``, ``target`` (viewport), and ``hidden`` / ``blocked`` / ``blank``
    flags. It is normally produced by repeating a fixed-view capture after a
    rebuild. Omitting ``captures`` returns the repeatable plan and leaves the
    view status ``unknown``; the overall result never reports ``pass`` without
    complete evidence.
    """
    if not isinstance(node_path, str) or not node_path.strip():
        return skill_error("Invalid node path", "node_path must be a non-empty string")
    if state is not None and not state_is_valid(state):
        return skill_error("Invalid model state", "state must be a valid dcc-mcp/model-state@1 export")
    if spec is not None:
        try:
            validate_spec_document(spec)
        except (TypeError, ValueError) as exc:
            return skill_error("Invalid model spec", str(exc))
    if tolerance is not None and (_numeric(tolerance) is None or float(tolerance) < 0.0):
        return skill_error("Invalid tolerance", "tolerance must be a finite non-negative number")
    if captures is not None:
        if not isinstance(captures, list) or len(captures) > _MAX_CAPTURES:
            return skill_error("Invalid captures", "captures must be an array of at most 16 capture records")
        capture_views = [str(capture.get("view")) for capture in captures if isinstance(capture, dict)]
        if len(set(capture_views)) != len(capture_views):
            return skill_error("Invalid captures", "captures must contain at most one record per view")
    if export_model_state is not None and not callable(export_model_state):
        return skill_error("Invalid state export", "export_model_state must be callable when supplied")

    resolved_views = _views(views)
    if not resolved_views:
        return skill_error("Invalid views", "views must be a non-empty subset of front, side, top, three_quarter")
    resolved_resolution = _resolution(resolution)
    if resolved_resolution is None:
        return skill_error("Invalid resolution", "resolution must be two positive integers")
    plan = review_view_plan(resolved_views, resolved_resolution)

    try:
        import hou  # noqa: PLC0415
    except ImportError:
        return skill_error("Houdini not available", "hou could not be imported")

    try:
        node = hou.node(node_path)
        if node is None:
            return skill_error("Houdini node not found", node_path)
        resolved_path = path_of(node) or node_path
        errors = call(node, "errors")
        cook_errors = [str(value) for value in errors] if isinstance(errors, (list, tuple)) else []
        cook_failed = bool(cook_errors) or bool(call(node, "isCookFailed", False))
        if cook_failed:
            return skill_success(
                "Reference-fit verification blocked by failed cook",
                node_path=resolved_path,
                status="unknown",
                passed=False,
                failures=[{"check": "cook_status", "message": "SOP cook failed; failed state preserved"}],
                cook_errors=cook_errors,
                plan=plan,
                partial=True,
                state=state,
            )

        current_state = state
        if current_state is None:
            exporter = export_model_state
            if exporter is None:
                import export_model_state as _exporter_module  # noqa: PLC0415

                exporter = _exporter_module.export_model_state
            result = exporter(resolved_path)
            if not isinstance(result, dict) or result.get("success") is not True:
                return skill_error(
                    "Model state export failed",
                    (result or {}).get("message") or "Failed to export dcc-mcp/model-state@1",
                )
            current_state = (result.get("context") or {}).get("state")
            if not state_is_valid(current_state):
                return skill_error("Invalid model state", "Exporter returned an invalid dcc-mcp/model-state@1 payload")

        effective_spec = spec or {"checks": list(CHECK_NAMES)}
        verdict = validate_scene_vs_spec(current_state, effective_spec)
        failures = [failure.to_dict() for failure in verdict.failures]
        checks = [dict(check) for check in verdict.checks]
        configured_checks = set(effective_spec.get("checks") or CHECK_NAMES)
        unavailable = normalized_unavailable(current_state)
        optional_unavailable = (
            {"non_manifold"}
            if (
                "non_manifold" in unavailable
                and "non_manifold" in configured_checks
                and effective_spec.get("allow_non_manifold") is True
            )
            else set()
        )
        for index, check in enumerate(checks):
            if check["check"] in optional_unavailable and check["status"] == "unknown":
                checks[index] = {"check": check["check"], "status": "pass", "passed": True}
        if all(check["passed"] for check in checks):
            status = "pass"
        elif any(check["status"] == "fail" for check in checks):
            status = "fail"
        else:
            status = verdict.status

        if reference_bounds is not None:
            bounds_check, bounds_failures = _reference_fit(
                current_state, reference_bounds, float(tolerance) if tolerance is not None else 0.0
            )
            checks.append(bounds_check)
            failures.extend(bounds_failures)
            if bounds_check["status"] == "fail":
                status = "fail"
            elif status == "pass" and bounds_check["status"] == "unknown":
                status = "unknown"
        else:
            checks.append(
                {
                    "check": "reference_bounds",
                    "status": "unknown",
                    "passed": False,
                    "message": "reference_bounds not supplied",
                }
            )
            failures.append({"check": "reference_bounds", "message": "reference_bounds not supplied"})
            if status == "pass":
                status = "unknown"

        if captures is None:
            checks.append(
                {"check": "review_views", "status": "unknown", "passed": False, "message": "captures not supplied"}
            )
            failures.append({"check": "review_views", "message": "captures not supplied"})
            if status == "pass":
                status = "unknown"
            view_failures: list[dict[str, Any]] = []
        else:
            view_failures = _capture_failures(plan, captures)
            for failure in view_failures:
                failures.append(dict(failure, group="review_views"))
            observed_failures = [f for f in view_failures if f["check"] != "missing"]
            missing_views = [f for f in view_failures if f["check"] == "missing"]
            if observed_failures:
                view_status = "fail"
            elif missing_views:
                view_status = "unknown"
            else:
                view_status = "pass"
            checks.append(
                {
                    "check": "review_views",
                    "status": view_status,
                    "passed": view_status == "pass",
                }
            )
            if observed_failures:
                status = "fail"
            elif status == "pass" and missing_views:
                status = "unknown"

        partial = (
            bool(current_state.get("partial"))
            or bool(unavailable - optional_unavailable)
            or reference_bounds is None
            or captures is None
            or any(check["status"] == "unknown" for check in checks)
        )
        if partial and status == "pass":
            status = "unknown"

        return skill_success(
            "Reference-fit verification completed",
            node_path=resolved_path,
            status=status,
            passed=status == "pass",
            checks=checks,
            failures=failures,
            plan=plan,
            partial=partial,
            state=current_state,
            capture_count=0 if captures is None else len(captures),
        )
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to verify Houdini reference fit")


@skill_entry
def main(**kwargs) -> dict:
    return verify_reference_fit(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
