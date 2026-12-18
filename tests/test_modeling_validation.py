from __future__ import annotations

import importlib.util
import itertools
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from dcc_mcp_core.verification.scene_spec import validate_scene_vs_spec
from skill_loader import skill_script_import_context

_ROOT = Path(__file__).parents[1] / "src" / "dcc_mcp_houdini" / "skills"


def _load_script():
    path = _ROOT / "houdini-modeling-validation" / "scripts" / "export_model_state.py"
    name = "houdini_modeling_validation_export_{}".format(next(_MODULE_IDS))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with skill_script_import_context(spec):
        spec.loader.exec_module(module)
    return module


_MODULE_IDS = itertools.count(1)


def _node(geometry):
    parent = SimpleNamespace(
        path=lambda: "/obj/geo1",
        worldTransform=lambda: None,
        parm=lambda _: SimpleNamespace(evalAsString=lambda: ""),
    )
    return SimpleNamespace(
        path=lambda: "/obj/geo1/OUT",
        name=lambda: "OUT",
        parent=lambda: parent,
        geometry=lambda: geometry,
    )


def test_export_model_state_reports_geometry_and_explicit_unavailable_checks():
    module = _load_script()
    uv = SimpleNamespace(name=lambda: "uv")
    material = SimpleNamespace(name=lambda: "shop_materialpath")
    primitive = SimpleNamespace(attribValue=lambda _: "/mat/toy")
    bounds = SimpleNamespace(minvec=lambda: (0, 1, 2), maxvec=lambda: (3, 4, 5))
    geometry = SimpleNamespace(
        pointCount=lambda: 8,
        primCount=lambda: 6,
        vertexCount=lambda: 24,
        boundingBox=lambda: bounds,
        vertexAttribs=lambda: [uv],
        pointAttribs=list,
        primAttribs=lambda: [material],
        globalAttribs=list,
        findPrimAttrib=lambda name: material if name == "shop_materialpath" else None,
        prim=lambda _: primitive,
    )

    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: _node(geometry))}):
        result = module.export_model_state("/obj/geo1/OUT")

    assert result["success"] is True
    state = result["context"]["state"]
    assert state["schema_name"] == "dcc-mcp/model-state"
    assert state["schema_version"] == 1
    assert state["parts"] == ["OUT"]
    assert state["hierarchy"] == ["/obj/geo1/OUT"]
    assert state["meshes"][0]["vertex_count"] == 24
    assert state["meshes"][0]["uv_sets"] == 1
    assert state["meshes"][0]["material"] == "/mat/toy"
    assert state["meshes"][0]["bounds"] == {"min": [0.0, 1.0, 2.0], "max": [3.0, 4.0, 5.0]}
    assert state["unavailable"] == ["euler", "non_manifold"]
    assert state["partial"] is False


def test_export_model_state_uses_manifold_and_euler_evidence_when_available():
    module = _load_script()
    bounds = SimpleNamespace(minvec=lambda: (0, 0, 0), maxvec=lambda: (1, 1, 1))
    matrix = SimpleNamespace(
        extractTranslates=lambda: (1, 2, 3),
        extractRotates=lambda: (0.1, 0.2, 0.3),
    )
    parent = SimpleNamespace(
        path=lambda: "/obj/geo1",
        worldTransform=lambda: matrix,
        parm=lambda _: SimpleNamespace(evalAsString=lambda: ""),
    )
    geometry = SimpleNamespace(
        pointCount=lambda: 4,
        primCount=lambda: 2,
        vertexCount=lambda: 8,
        boundingBox=lambda: bounds,
        vertexAttribs=list,
        pointAttribs=list,
        primAttribs=list,
        globalAttribs=list,
        findPrimAttrib=lambda _: None,
        isManifold=lambda: True,
    )
    node = SimpleNamespace(
        path=lambda: "/obj/geo1/OUT",
        name=lambda: "OUT",
        parent=lambda: parent,
        geometry=lambda: geometry,
    )

    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: node)}):
        result = module.export_model_state("/obj/geo1/OUT")

    state = result["context"]["state"]
    assert result["success"] is True
    assert state["partial"] is False
    assert state["unavailable"] == []
    assert state["meshes"][0]["is_non_manifold"] is False
    assert state["objects"][0]["euler"] == [0.1, 0.2, 0.3]
    assert state["objects"][0]["transform"]["location"] == [1.0, 2.0, 3.0]


def test_export_model_state_counts_secondary_uv_sets():
    module = _load_script()
    geometry = SimpleNamespace(
        pointCount=lambda: 4,
        primCount=lambda: 2,
        vertexCount=lambda: 8,
        boundingBox=lambda: None,
        vertexAttribs=[SimpleNamespace(name=lambda name=name: name) for name in ("uv", "uv2", "uv3")],
        pointAttribs=list,
        primAttribs=list,
        globalAttribs=list,
        findPrimAttrib=lambda _: None,
        isManifold=lambda: True,
    )

    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: _node(geometry))}):
        result = module.export_model_state("/obj/geo1/OUT")

    assert result["context"]["state"]["meshes"][0]["uv_sets"] == 3


def test_export_model_state_discloses_multiple_material_bindings():
    module = _load_script()
    material = SimpleNamespace(name=lambda: "shop_materialpath")
    primitives = [SimpleNamespace(attribValue=lambda _, index=index: "/mat/{}".format(index)) for index in (1, 2)]
    geometry = SimpleNamespace(
        pointCount=lambda: 8,
        primCount=lambda: 2,
        vertexCount=lambda: 24,
        boundingBox=lambda: None,
        vertexAttribs=list,
        pointAttribs=list,
        primAttribs=list,
        globalAttribs=list,
        findPrimAttrib=lambda name: material if name == "shop_materialpath" else None,
        prim=primitives.__getitem__,
    )

    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: _node(geometry))}):
        result = module.export_model_state("/obj/geo1/OUT")

    state = result["context"]["state"]
    assert state["meshes"][0]["material"] is None
    assert state["meshes"][0]["material_bindings"] == ["/mat/1", "/mat/2"]
    assert "materials" in state["unavailable"]
    assert state["partial"] is False
    checks = {check["check"]: check["status"] for check in validate_scene_vs_spec(state, {}).checks}
    assert checks["materials"] == "unknown"
    assert checks["uv_coverage"] == "fail"


def test_export_model_state_finds_enclosing_obj_for_nested_sops():
    module = _load_script()
    matrix = SimpleNamespace(extractTranslates=lambda: (1, 2, 3), extractRotates=lambda: (0.1, 0.2, 0.3))
    obj = SimpleNamespace(
        type=lambda: SimpleNamespace(category=lambda: SimpleNamespace(name=lambda: "Object")),
        path=lambda: "/obj/geo1",
        worldTransform=lambda: matrix,
        parm=lambda _: SimpleNamespace(evalAsString=lambda: "/mat/object"),
    )
    subnet = SimpleNamespace(
        type=lambda: SimpleNamespace(category=lambda: SimpleNamespace(name=lambda: "Sop")),
        path=lambda: "/obj/geo1/subnet1",
        parent=lambda: obj,
    )
    node = SimpleNamespace(
        path=lambda: "/obj/geo1/subnet1/OUT",
        name=lambda: "OUT",
        parent=lambda: subnet,
        geometry=lambda: SimpleNamespace(
            pointCount=lambda: 4,
            primCount=lambda: 2,
            vertexCount=lambda: 8,
            boundingBox=lambda: None,
            vertexAttribs=list,
            pointAttribs=list,
            primAttribs=list,
            globalAttribs=list,
            findPrimAttrib=lambda _: None,
            isManifold=lambda: True,
        ),
    )

    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: node)}):
        result = module.export_model_state("/obj/geo1/subnet1/OUT")

    state = result["context"]["state"]
    assert state["objects"][0]["transform"]["object_path"] == "/obj/geo1"
    assert state["objects"][0]["euler"] == [0.1, 0.2, 0.3]
    assert state["objects"][0]["transform"]["location"] == [1.0, 2.0, 3.0]
    assert state["meshes"][0]["material"] == "/mat/object"
    assert "materials" not in state["unavailable"]


def _plain_geometry():
    return SimpleNamespace(
        pointCount=lambda: 4,
        primCount=lambda: 2,
        vertexCount=lambda: 8,
        boundingBox=lambda: None,
        vertexAttribs=list,
        pointAttribs=list,
        primAttribs=list,
        globalAttribs=list,
        findPrimAttrib=lambda _: None,
    )


def test_unavailable_checks_do_not_hide_missing_uvs_materials_or_parts():
    module = _load_script()
    state = module._build_state(_node(_plain_geometry()), _plain_geometry())

    verdict = validate_scene_vs_spec(state, {"required_parts": ["missing"]})

    assert state["partial"] is False
    assert verdict.status == "fail"
    assert {failure.check for failure in verdict.failures} == {"parts", "materials", "uv_coverage"}
    checks = {check["check"]: check["status"] for check in verdict.checks}
    assert checks["hierarchy"] == "pass"
    assert checks["euler"] == checks["non_manifold"] == "unknown"


@pytest.mark.parametrize("binding", ["/mat/object", ""])
def test_object_material_binding_is_observed_even_without_bounds(binding):
    module = _load_script()
    geometry = _plain_geometry()
    node = _node(geometry)
    node.parent().parm = lambda _: SimpleNamespace(evalAsString=lambda: binding)

    state = module._build_state(node, geometry)
    verdict = validate_scene_vs_spec(state, {})

    assert state["partial"] is False
    assert state["meshes"][0]["material"] == (binding or None)
    assert "materials" not in state["unavailable"]
    checks = {check["check"]: check["status"] for check in verdict.checks}
    assert checks["materials"] == ("pass" if binding else "fail")


@pytest.mark.parametrize("failure", ["missing_parameter", "read_error", "missing_object"])
def test_unreadable_object_material_only_disables_material_check(failure):
    module = _load_script()
    geometry = _plain_geometry()
    node = _node(geometry)
    if failure == "missing_object":
        node.parent = lambda: None
    elif failure == "missing_parameter":
        node.parent().parm = lambda _: None
    else:

        def read_error():
            raise RuntimeError("Parameter read failed")

        node.parent().parm = lambda _: SimpleNamespace(evalAsString=read_error)

    state = module._build_state(node, geometry)
    verdict = validate_scene_vs_spec(state, {})

    assert state["partial"] is False
    assert "materials" in state["unavailable"]
    checks = {check["check"]: check["status"] for check in verdict.checks}
    assert checks["materials"] == "unknown"
    assert checks["uv_coverage"] == "fail"


def test_object_parent_search_is_bounded_for_invalid_parent_chain():
    module = _load_script()
    subnet = SimpleNamespace()
    subnet.parent = lambda: subnet
    assert module._object_parent(SimpleNamespace(parent=lambda: subnet)) is None


@pytest.mark.parametrize("primitive_count", [2, 65])
def test_primitive_material_precedes_object_material_and_discloses_truncation(primitive_count):
    module = _load_script()
    geometry = _plain_geometry()
    attribute = SimpleNamespace(name=lambda: "shop_materialpath")
    geometry.findPrimAttrib = lambda _: attribute
    geometry.primCount = lambda: primitive_count
    geometry.prim = lambda _: SimpleNamespace(attribValue=lambda _: "/mat/primitive")
    node = _node(geometry)
    node.parent().parm = lambda _: SimpleNamespace(evalAsString=lambda: "/mat/object")

    state = module._build_state(node, geometry)
    checks = {check["check"]: check["status"] for check in validate_scene_vs_spec(state, {}).checks}

    assert state["meshes"][0]["material"] == "/mat/primitive"
    assert state["partial"] is False
    assert checks["materials"] == ("unknown" if primitive_count > 64 else "pass")
    assert checks["uv_coverage"] == "fail"


def test_export_model_state_rejects_missing_node_before_geometry_access():
    module = _load_script()
    with patch.dict(sys.modules, {"hou": SimpleNamespace(node=lambda _: None)}):
        result = module.export_model_state("/obj/missing/OUT")

    assert result["success"] is False
    assert "not found" in result["message"].lower()
