"""Read back node parameters, cook status, and model state after a mutation."""

from __future__ import annotations

from typing import Any, Optional

from _validation_common import (
    CHECK_NAMES,  # noqa: E402
    call,  # noqa: E402
    normalized_unavailable,  # noqa: E402
    path_of,  # noqa: E402
    state_is_valid,  # noqa: E402
    vector,  # noqa: E402
)
from dcc_mcp_core.skill import skill_entry, skill_error, skill_exception, skill_success

_MAX_PARAMETERS = 64
_PARAMETER_UNAVAILABLE_PREFIX = "parameter:"
_EXTRA_UNAVAILABLE = frozenset(("model_state", "geometry", "parameters", "parameters_truncated"))


def _parameter_readback(node: Any) -> tuple[dict[str, Any], list[str]]:
    parameters: dict[str, Any] = {}
    unavailable: list[str] = []
    parms = call(node, "parms")
    if parms is None:
        unavailable.append("parameters")
        return parameters, unavailable
    try:
        items = list(parms)
    except (TypeError, ValueError):
        unavailable.append("parameters")
        return parameters, unavailable
    for parm in items[:_MAX_PARAMETERS]:
        name = call(parm, "name")
        if not name:
            continue
        value = call(parm, "eval")
        if value is None:
            value = call(parm, "evalAsString")
        if value is None:
            parameters[str(name)] = None
            unavailable.append("parameter:{}".format(name))
        elif isinstance(value, (bool, int, float, str)):
            parameters[str(name)] = value
        else:
            converted = vector(value)
            parameters[str(name)] = converted if converted is not None else str(value)
    if len(items) > _MAX_PARAMETERS:
        unavailable.append("parameters_truncated")
    return parameters, unavailable


def _cook_status(node: Any, force_cook: bool) -> dict[str, Any]:
    status: dict[str, Any] = {"force_cook": force_cook, "cook_raised": False}
    if force_cook:
        cook_method = getattr(node, "cook", None)
        status["cook_invoked"] = callable(cook_method)
        if callable(cook_method):
            try:
                cook_method(True)
            except Exception as exc:  # noqa: BLE001
                status["cook_invoked"] = False
                status["cook_raised"] = True
                status["errors"] = ["{}: {}".format(type(exc).__name__, exc)]
    errors = call(node, "errors")
    warnings = call(node, "warnings")
    hom_errors = [str(value) for value in errors] if isinstance(errors, (list, tuple)) else []
    status["errors"] = hom_errors + list(status.get("errors") or [])
    status["warnings"] = [str(value) for value in warnings] if isinstance(warnings, (list, tuple)) else []
    status["cook_failed"] = status["cook_raised"] or bool(status["errors"]) or bool(call(node, "isCookFailed", False))
    cook_progress = call(node, "cookProgress")
    if cook_progress is not None:
        try:
            status["cook_progress"] = float(cook_progress)
        except (TypeError, ValueError):
            pass
    status["status"] = "failed" if status["cook_failed"] else "cooked"
    return status


def readback_model_mutation(
    node_path: str,
    export_model_state: Optional[Any] = None,
    force_cook: bool = False,
) -> dict:
    """Return parameters, cook status, and bounded model-state readback.

    A failed or unreadable cook preserves the failure state and reports
    ``partial: true`` so the caller cannot mistake an error for a verified pass.
    """
    if not isinstance(node_path, str) or not node_path.strip():
        return skill_error("Invalid node path", "node_path must be a non-empty string")
    if export_model_state is not None and not callable(export_model_state):
        return skill_error("Invalid state export", "export_model_state must be callable when supplied")

    try:
        import hou  # noqa: PLC0415
    except ImportError:
        return skill_error("Houdini not available", "hou could not be imported")

    try:
        node = hou.node(node_path)
        if node is None:
            return skill_error("Houdini node not found", node_path)
        resolved_path = path_of(node) or node_path
        cook = _cook_status(node, bool(force_cook))
        parameters, parameter_unavailable = _parameter_readback(node)
        unavailable = set(parameter_unavailable)
        state = None
        state_error = None
        if not cook["cook_failed"]:
            exporter = export_model_state
            if exporter is None:
                import export_model_state as _exporter_module  # noqa: PLC0415

                exporter = _exporter_module.export_model_state
            try:
                result = exporter(resolved_path)
            except Exception as exc:  # noqa: BLE001
                state_error = "{}: {}".format(type(exc).__name__, exc)
                result = None
            if isinstance(result, dict) and result.get("success") is True:
                candidate = (result.get("context") or {}).get("state")
                if state_is_valid(candidate):
                    state = candidate
                    unavailable.update(normalized_unavailable(state))
                    if state.get("partial"):
                        unavailable.add("model_state")
                else:
                    state_error = "Exported model state failed dcc-mcp/model-state@1 validation"
            else:
                state_error = (result or {}).get("message") or "Failed to export model state"
        else:
            state_error = "Preserved failed cook state; model state was not exported"

        if cook["cook_failed"] or state is None:
            unavailable.add("model_state")
        if not cook["cook_failed"] and call(node, "geometry", None) is None:
            unavailable.add("geometry")
        allowed = set(CHECK_NAMES) | set(_EXTRA_UNAVAILABLE)
        unavailable = {
            name for name in unavailable if name in allowed or name.startswith(_PARAMETER_UNAVAILABLE_PREFIX)
        }
        partial = bool(unavailable)
        return skill_success(
            "Read back Houdini modeling mutation",
            node_path=resolved_path,
            parameters=parameters,
            cook_status=cook,
            state=state,
            partial=partial,
            unavailable=sorted(unavailable),
            state_error=state_error,
            verified=not partial,
        )
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to read back Houdini modeling mutation")


@skill_entry
def main(**kwargs) -> dict:
    return readback_model_mutation(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
