"""Tests for Houdini modeling readback and reference-fit verification."""

from __future__ import annotations

import importlib.util
import itertools
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from skill_loader import skill_script_import_context

_SCRIPTS = Path(__file__).parents[1] / "src" / "dcc_mcp_houdini" / "skills" / "houdini-modeling-validation" / "scripts"
_MODULE_IDS = itertools.count(1)


def _load(name):
    path = _SCRIPTS / "{}.py".format(name)
    module_name = "houdini_validation_{}_{}".format(name, next(_MODULE_IDS))
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with skill_script_import_context(spec):
        spec.loader.exec_module(module)
    return module


def _state(bounds=None, unavailable=None, partial=False, material="/mat/toy"):
    mesh = {
        "name": "OUT",
        "uv_sets": 1,
        "material": material,
        "is_non_manifold": False,
        "vertex_count": 8,
    }
    if bounds is not None:
        mesh["bounds"] = bounds
    return {
        "schema_name": "dcc-mcp/model-state",
        "schema_version": 1,
        "partial": partial,
        "unavailable": list(unavailable or []),
        "parts": ["OUT"],
        "hierarchy": ["/obj/geo1/OUT"],
        "meshes": [mesh],
        "objects": [{"name": "geo1", "transform": {"object_path": "/obj/geo1"}, "euler": [0.0, 0.0, 0.0]}],
    }


def _node(errors=(), warnings=(), force_cook_error=None, parms=None, geometry=True):
    def cook(*_args):
        if force_cook_error:
            raise force_cook_error

    return SimpleNamespace(
        path=lambda: "/obj/geo1/OUT",
        cook=cook,
        errors=lambda: list(errors),
        warnings=lambda: list(warnings),
        isCookFailed=lambda: bool(errors),
        cookProgress=lambda: 1.0,
        parms=lambda: (
            parms
            if parms is not None
            else [
                SimpleNamespace(name=lambda n=name: n, eval=lambda v=value: v)
                for name, value in (("divs", 8), ("rad", (0.5, 0.5)))
            ]
        ),
        geometry=lambda: object() if geometry else None,
    )


def _exporter(state=None, calls=None):
    def export(_path):
        if calls is not None:
            calls.append(True)
        return {"success": True, "context": {"state": _state() if state is None else state}}

    return export


def _with_hou(node, fn):
    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: node)}):
        return fn()


def test_readback_reports_parameters_cook_status_and_state():
    module = _load("readback_model_mutation")
    state = _state()
    node = _node(
        parms=[
            SimpleNamespace(name=lambda: "dist", eval=lambda: 0.25),
            SimpleNamespace(name=lambda: "group", eval=lambda: "*"),
        ]
    )
    exporter = _exporter(state)

    result = _with_hou(node, lambda: module.readback_model_mutation("/obj/geo1/OUT", export_model_state=exporter))

    assert result["success"] is True
    context = result["context"]
    assert context["parameters"] == {"dist": 0.25, "group": "*"}
    assert context["cook_status"]["status"] == "cooked"
    assert context["cook_status"]["cook_failed"] is False
    assert context["state"] == state
    assert result["postcondition"]["verified"] is True
    assert context["partial"] is False


def test_readback_preserves_failed_cook_state():
    module = _load("readback_model_mutation")
    called = []
    exporter = _exporter(calls=called)
    node = _node(errors=("SOP cook error",))

    result = _with_hou(node, lambda: module.readback_model_mutation("/obj/geo1/OUT", export_model_state=exporter))

    assert result["success"] is True
    context = result["context"]
    assert context["cook_status"]["status"] == "failed"
    assert context["cook_status"]["errors"] == ["SOP cook error"]
    assert context["state"] is None
    assert "model_state" in context["unavailable"]
    assert context["partial"] is True
    assert result["postcondition"]["verified"] is False
    assert called == []


def test_readback_marks_partial_when_state_declares_unavailable_checks():
    module = _load("readback_model_mutation")
    state = _state(unavailable=["non_manifold"])
    exporter = _exporter(state)

    result = _with_hou(
        _node(),
        lambda: module.readback_model_mutation("/obj/geo1/OUT", force_cook=True, export_model_state=exporter),
    )

    assert result["context"]["cook_status"]["force_cook"] is True
    assert result["context"]["partial"] is True
    assert result["context"]["unavailable"] == ["non_manifold"]
    assert result["context"]["state"] == state


def test_readback_discloses_bad_state_without_claiming_pass():
    module = _load("readback_model_mutation")

    def exporter(_path):
        return {"success": True, "context": {"state": {"schema_name": "wrong"}}}

    result = _with_hou(
        _node(),
        lambda: module.readback_model_mutation("/obj/geo1/OUT", export_model_state=exporter),
    )

    assert result["context"]["state"] is None
    assert result["context"]["partial"] is True
    assert "model_state" in result["context"]["unavailable"]
    assert "failed" in result["context"]["state_error"]


def test_readback_rejects_invalid_node_path():
    module = _load("readback_model_mutation")
    assert module.readback_model_mutation("")["success"] is False


def _captures(width=1920, height=1080, **flags):
    records = []
    for view in ("front", "side", "top", "three_quarter"):
        records.append({"view": view, "width": width, "height": height, "target": "active_viewport", **flags})
    return records


def test_verify_reference_fit_passes_with_complete_repeatable_evidence():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 2.0, 3.0]}
    state = _state(bounds=bounds)

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT",
            state=state,
            spec={"checks": ["parts", "materials", "uv_coverage"]},
            reference_bounds=bounds,
            captures=_captures(),
        ),
    )

    context = result["context"]
    assert result["success"] is True
    assert context["status"] == "pass" and context["passed"] is True
    assert context["partial"] is False
    assert len(context["plan"]) == 4
    assert {check["check"]: check["status"] for check in context["checks"]}["review_views"] == "pass"
    assert {check["check"]: check["status"] for check in context["checks"]}["reference_bounds"] == "pass"


def test_verify_reference_fit_without_captures_is_unknown_with_repeatable_plan():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, resolution=[640, 360]
        ),
    )

    context = result["context"]
    assert context["status"] == "unknown"
    assert context["passed"] is False
    assert context["partial"] is True
    assert all(entry["resolution"] == [640, 360] for entry in context["plan"])
    assert any(f["check"] == "review_views" and f["message"] == "captures not supplied" for f in context["failures"])


def test_verify_reference_fit_fails_on_out_of_tolerance_bounds():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    reference = {"min": [0.0, 0.0, 0.0], "max": [1.2, 1.0, 1.0]}

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT",
            state=_state(bounds=bounds),
            reference_bounds=reference,
            tolerance=0.05,
            captures=_captures(),
        ),
    )

    assert result["context"]["status"] == "fail"
    assert any(f["check"] == "reference_bounds" for f in result["context"]["failures"])


@pytest.mark.parametrize("flags", [{"blank": True}, {"hidden": True}, {"blocked": True}, {"width": 800}])
def test_verify_reference_fit_rejects_invalid_fixed_view_captures(flags):
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    captures = _captures()
    captures[0].update(flags)

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=captures
        ),
    )

    assert result["context"]["status"] == "fail"
    assert any(f.get("group") == "review_views" and f["view"] == "front" for f in result["context"]["failures"])


def test_verify_reference_fit_preserves_unknown_for_missing_evidence():
    module = _load("verify_reference_fit")
    state = _state(material=None, unavailable=["materials"])

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit("/obj/geo1/OUT", state=state, captures=_captures()),
    )

    assert result["context"]["status"] == "unknown"
    assert result["context"]["partial"] is True
    assert any(c["check"] == "materials" and c["status"] == "unknown" for c in result["context"]["checks"])


def test_verify_reference_fit_honors_spec_disabled_unavailable_check():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = _state(bounds=bounds, unavailable=["non_manifold"])
    spec = {
        "checks": ["parts", "hierarchy", "materials", "uv_coverage", "non_manifold", "euler"],
        "allow_non_manifold": True,
    }

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=state, spec=spec, reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "pass"
    assert result["context"]["partial"] is False
    assert {c["check"]: c["status"] for c in result["context"]["checks"]}["non_manifold"] == "pass"


def test_verify_reference_fit_does_not_pass_failed_cook():
    module = _load("verify_reference_fit")
    result = _with_hou(
        _node(errors=("cook failed",)),
        lambda: module.verify_reference_fit("/obj/geo1/OUT", state=_state(), captures=_captures()),
    )

    assert result["context"]["status"] == "unknown"
    assert result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert result["context"]["cook_errors"] == ["cook failed"]


def test_verify_reference_fit_validates_inputs():
    module = _load("verify_reference_fit")
    assert module.verify_reference_fit("")["success"] is False
    assert module.verify_reference_fit("/obj/geo1/OUT", state={"schema_name": "bad"})["success"] is False
    assert module.verify_reference_fit("/obj/geo1/OUT", spec={"checks": [], "bad": 1})["success"] is False
    assert module.verify_reference_fit("/obj/geo1/OUT", tolerance=-1)["success"] is False
    assert module.verify_reference_fit("/obj/geo1/OUT", views=["diagonal"])["success"] is False
    assert module.verify_reference_fit("/obj/geo1/OUT", resolution=[0, 1080])["success"] is False
    assert module.verify_reference_fit("/obj/geo1/OUT", resolution=[1920])["success"] is False


@pytest.mark.parametrize(
    "bad_bounds",
    [
        {"min": [float("nan"), 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
        {"min": [0.0, 0.0, 0.0], "max": [float("inf"), 1.0, 1.0]},
        {"min": [True, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
        {"min": [], "max": []},
        {"min": [0.0, 0.0], "max": [1.0, 1.0]},
        "not-a-mapping",
    ],
)
def test_reference_fit_never_passes_with_non_finite_or_malformed_bounds(bad_bounds):
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = _state(bounds=bounds)

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=state, reference_bounds=bad_bounds, captures=_captures()
        ),
    )

    checks = {c["check"]: c for c in result["context"]["checks"]}
    assert checks["reference_bounds"]["status"] == "unknown"
    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True


@pytest.mark.parametrize("bad_bounds", [{"min": [float("nan"), 0, 0], "max": [1, 1, 1]}])
def test_reference_fit_rejects_non_finite_observed_state_bounds(bad_bounds):
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bad_bounds), reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert {c["check"]: c for c in result["context"]["checks"]}["reference_bounds"]["status"] == "unknown"


def test_verify_reference_fit_detects_is_cook_failed_without_errors():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = _state(bounds=bounds)
    failed_node = SimpleNamespace(
        path=lambda: "/obj/geo1/OUT",
        errors=list,
        isCookFailed=lambda: True,
    )
    healthy_node = _node()

    def verify(node):
        return module.verify_reference_fit("/obj/geo1/OUT", state=state, reference_bounds=bounds, captures=_captures())

    result = _with_hou(failed_node, lambda: verify(failed_node))
    control = _with_hou(healthy_node, lambda: verify(healthy_node))

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert any(f["check"] == "cook_status" for f in result["context"]["failures"])
    assert control["context"]["status"] == "pass" and control["context"]["passed"] is True


def test_readback_preserves_parameter_unavailable_and_marks_partial():
    module = _load("readback_model_mutation")
    node = _node(parms=[SimpleNamespace(name=lambda: "dist", eval=lambda: None, evalAsString=lambda: None)])

    result = _with_hou(
        node,
        lambda: module.readback_model_mutation("/obj/geo1/OUT", export_model_state=_exporter()),
    )

    assert "parameter:dist" in result["context"]["unavailable"]
    assert result["context"]["partial"] is True
    assert result["postcondition"]["verified"] is False


def test_readback_reports_cook_invoked_on_successful_hom_cook():
    module = _load("readback_model_mutation")
    node = _node()
    node.cook = lambda force: None

    result = _with_hou(
        node,
        lambda: module.readback_model_mutation("/obj/geo1/OUT", force_cook=True, export_model_state=_exporter()),
    )

    assert result["context"]["cook_status"]["cook_invoked"] is True
    assert result["context"]["cook_status"]["cook_failed"] is False


def test_verify_reference_fit_never_passes_without_reference_bounds():
    module = _load("verify_reference_fit")
    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit("/obj/geo1/OUT", state=_state(), captures=_captures()),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert any(f["check"] == "reference_bounds" for f in result["context"]["failures"])


def test_verify_reference_fit_never_passes_when_state_is_partial():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = dict(_state(bounds=bounds), partial=True)

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=state, reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True


def test_verify_reference_fit_preserves_capture_failure_reason_codes():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    captures = _captures(blank=True)

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=captures
        ),
    )

    reasons = {f.get("check") for f in result["context"]["failures"]}
    assert "blank" in reasons
    assert result["context"]["status"] == "fail"


def test_readback_force_cook_exception_is_not_overwritten():
    module = _load("readback_model_mutation")
    node = _node()
    called = []
    exporter = _exporter(calls=called)

    def failing_cook(_force):
        raise RuntimeError("cook exploded")

    node.cook = failing_cook
    result = _with_hou(
        node,
        lambda: module.readback_model_mutation("/obj/geo1/OUT", force_cook=True, export_model_state=exporter),
    )

    cook_status = result["context"]["cook_status"]
    assert cook_status["cook_raised"] is True
    assert cook_status["cook_failed"] is True
    assert cook_status["status"] == "failed"
    assert "RuntimeError: cook exploded" in cook_status["errors"]
    assert called == []
    assert result["context"]["state"] is None
    assert result["context"]["partial"] is True
    assert result["postcondition"]["verified"] is False


def test_readback_does_not_access_geometry_after_failed_cook():
    module = _load("readback_model_mutation")
    node = _node()
    node.geometry = lambda: (_ for _ in ()).throw(AssertionError("geometry must not be read"))
    node.isCookFailed = lambda: True

    result = _with_hou(
        node,
        lambda: module.readback_model_mutation("/obj/geo1/OUT", export_model_state=_exporter()),
    )

    assert result["context"]["cook_status"]["cook_failed"] is True
    assert "geometry" not in result["context"]["unavailable"]
    assert result["context"]["partial"] is True


@pytest.mark.parametrize(
    "observed_max,tolerance",
    [
        ([1.0100004, 1.0, 1.0], 0.01),
        ([1.0000004, 1.0, 1.0], 0.0),
    ],
)
def test_reference_fit_uses_unrounded_delta_for_tolerance(observed_max, tolerance):
    module = _load("verify_reference_fit")
    reference = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = _state(bounds={"min": [0.0, 0.0, 0.0], "max": observed_max})

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT",
            state=state,
            reference_bounds=reference,
            tolerance=tolerance,
            captures=_captures(),
        ),
    )

    checks = {c["check"]: c for c in result["context"]["checks"]}
    assert checks["reference_bounds"]["status"] == "fail"
    assert result["context"]["status"] == "fail" and result["context"]["passed"] is False


def test_reference_fit_aggregates_bounds_across_all_meshes():
    module = _load("verify_reference_fit")
    expected_union = {"min": [-1.0, 0.0, 0.0], "max": [2.0, 1.0, 1.0]}
    state = _state(bounds={"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]})
    state["meshes"].append(
        {
            "name": "OUT2",
            "uv_sets": 1,
            "material": "/mat/toy",
            "is_non_manifold": False,
            "vertex_count": 8,
            "bounds": {"min": [-1.0, 0.0, 0.0], "max": [2.0, 1.0, 1.0]},
        }
    )

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT",
            state=state,
            reference_bounds={"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
            captures=_captures(),
        ),
    )

    checks = {c["check"]: c for c in result["context"]["checks"]}
    assert checks["reference_bounds"]["observed_bounds"] == expected_union
    assert checks["reference_bounds"]["status"] == "fail"
    assert result["context"]["status"] == "fail"


def test_reference_fit_returns_unknown_when_any_mesh_bounds_invalid():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = _state(bounds=bounds)
    state["meshes"].append(
        {
            "name": "OUT2",
            "uv_sets": 1,
            "material": "/mat/toy",
            "is_non_manifold": False,
            "vertex_count": 8,
            "bounds": {"min": [float("nan"), 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
        }
    )

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=state, reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert {c["check"]: c for c in result["context"]["checks"]}["reference_bounds"]["status"] == "unknown"


@pytest.mark.parametrize("captures", [[], _captures()[:2]])
def test_missing_view_captures_are_unknown_and_partial(captures):
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=captures
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert {c["check"]: c for c in result["context"]["checks"]}["review_views"]["status"] == "unknown"
    assert any(f.get("check") == "missing" for f in result["context"]["failures"])


def test_missing_and_observed_view_failures_combine_to_fail():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    captures = _captures()[:2]
    captures[0]["blank"] = True

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=captures
        ),
    )

    assert result["context"]["status"] == "fail" and result["context"]["passed"] is False
    assert {c["check"]: c for c in result["context"]["checks"]}["review_views"]["status"] == "fail"
    reasons = {f.get("check") for f in result["context"]["failures"]}
    assert "blank" in reasons and "missing" in reasons


def test_reference_fit_returns_unknown_when_any_mesh_lacks_bounds():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    state = _state(bounds=bounds)
    state["meshes"].append(
        {
            "name": "OUT2",
            "uv_sets": 1,
            "material": "/mat/toy",
            "is_non_manifold": False,
            "vertex_count": 8,
        }
    )

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=state, reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert {c["check"]: c for c in result["context"]["checks"]}["reference_bounds"]["status"] == "unknown"


@pytest.mark.parametrize(
    "bounds",
    [
        {"min": [2.0, 0.0, 0.0], "max": [-1.0, 1.0, 1.0]},
        {"min": [0.0, 3.0, 0.0], "max": [1.0, 1.0, 1.0]},
        {"min": [0.0, 0.0, 2.0], "max": [1.0, 1.0, 1.0]},
    ],
)
def test_reference_fit_rejects_inverted_bounds(bounds):
    module = _load("verify_reference_fit")

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert {c["check"]: c for c in result["context"]["checks"]}["reference_bounds"]["status"] == "unknown"


def test_reference_fit_accepts_degenerate_equal_endpoint_bounds():
    module = _load("verify_reference_fit")
    bounds = {"min": [1.0, 1.0, 1.0], "max": [1.0, 1.0, 1.0]}

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=_captures()
        ),
    )

    assert result["context"]["status"] == "pass" and result["context"]["passed"] is True
    assert result["context"]["partial"] is False


def test_verify_reference_fit_rejects_duplicate_capture_views():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    captures = _captures()
    captures.append(dict(captures[0], hidden=True))

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=captures
        ),
    )

    assert result["success"] is False
    assert "at most one record per view" in result["error"]


def test_verify_reference_fit_missing_capture_target_is_unknown_and_partial():
    module = _load("verify_reference_fit")
    bounds = {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}
    captures = _captures()
    del captures[0]["target"]

    result = _with_hou(
        _node(),
        lambda: module.verify_reference_fit(
            "/obj/geo1/OUT", state=_state(bounds=bounds), reference_bounds=bounds, captures=captures
        ),
    )

    assert result["context"]["status"] == "unknown" and result["context"]["passed"] is False
    assert result["context"]["partial"] is True
    assert {c["check"]: c for c in result["context"]["checks"]}["review_views"]["status"] == "unknown"
    assert any(f.get("check") == "missing" and f.get("view") == "front" for f in result["context"]["failures"])
