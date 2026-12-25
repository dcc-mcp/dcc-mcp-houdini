"""Production-contract tests for the bundled Houdini modeling recipe pack."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from unittest.mock import MagicMock

import pytest
from dcc_mcp_core import scan_and_load_strict, yaml_loads
from dcc_mcp_core.recipes import load_recipe_pack, register_recipes_tools, validate_recipe_inputs
from jsonschema import Draft202012Validator, ValidationError

SKILL_DIR = Path(__file__).parents[1] / "src" / "dcc_mcp_houdini" / "skills" / "houdini-mesh-ops"
TOOLS_PATH = SKILL_DIR / "tools.yaml"
RECIPES_PATH = SKILL_DIR / "references" / "RECIPES.yaml"

EXPECTED_RECIPES: Set[str] = {
    "loft_sections",
    "lathe_profile",
    "bevel_edges",
    "extrude_faces",
    "inset",
    "bridge_edges",
    "boolean_op",
    "add_edge_loop",
    "mirror",
    "radial_array",
    "auto_uv",
    "uv_project",
    "combine_meshes",
    "triangulate_mesh",
}

VALID_INPUTS: Dict[str, Dict[str, Any]] = {
    "loft_sections": {"sections": ["/obj/geo1/sec0", "/obj/geo1/sec1"]},
    "lathe_profile": {"profile": "/obj/geo1/profile1"},
    "bevel_edges": {"input_path": "/obj/geo1/box1", "group": "0-3", "distance": 0.05},
    "extrude_faces": {"input_path": "/obj/geo1/box1", "distance": 0.5},
    "inset": {"input_path": "/obj/geo1/box1", "amount": 0.1},
    "bridge_edges": {
        "input_path": "/obj/geo1/box1",
        "source_group": "loop_a",
        "destination_group": "loop_b",
    },
    "boolean_op": {
        "input_a": "/obj/geo1/box1",
        "input_b": "/obj/geo1/sphere1",
        "operation": "subtract",
    },
    "add_edge_loop": {"input_path": "/obj/geo1/box1", "split_locations": "0e0:0.5"},
    "mirror": {"input_path": "/obj/geo1/box1"},
    "radial_array": {"input_path": "/obj/geo1/box1", "count": 4, "radius": 3.5},
    "auto_uv": {"input_path": "/obj/geo1/box1"},
    "uv_project": {"input_path": "/obj/geo1/box1", "projection": "cylindrical"},
    "combine_meshes": {"input_paths": ["/obj/geo1/box1", "/obj/geo1/sphere1"]},
    "triangulate_mesh": {"input_path": "/obj/geo1/box1"},
}

INVALID_CASES: List[Tuple[str, Dict[str, Any], str]] = [
    ("loft_sections", {"sections": ["/obj/geo1/only_one"]}, "fewer than the minimum"),
    ("loft_sections", {"sections": ["/obj/geo1/a", "/obj/geo1/a"]}, "unique"),
    ("lathe_profile", {"profile": "/obj/geo1/p1", "segments": 2}, "below the minimum"),
    ("lathe_profile", {"profile": "/obj/geo1/p1", "axis": "w"}, "not one of the allowed options"),
    ("bevel_edges", {"input_path": "/obj/geo1/box1", "group": "0-3", "distance": 0}, "exclusive minimum"),
    ("bevel_edges", {"input_path": "/obj/geo1/box1", "distance": 0.1}, "Missing required input: group"),
    ("extrude_faces", {"input_path": "/obj/geo1/box1"}, "Missing required input: distance"),
    ("inset", {"input_path": "/obj/geo1/box1"}, "Missing required input: amount"),
    (
        "bridge_edges",
        {"input_path": "/obj/geo1/box1", "source_group": "a"},
        "Missing required input: destination_group",
    ),
    (
        "boolean_op",
        {"input_a": "/obj/geo1/a", "input_b": "/obj/geo1/b", "operation": "xor"},
        "not one of the allowed options",
    ),
    ("add_edge_loop", {"input_path": "/obj/geo1/box1", "split_locations": ""}, "shorter than the minimum length"),
    ("mirror", {"input_path": "/obj/geo1/box1", "axis": "x"}, "Additional properties are not allowed"),
    ("mirror", {"input_path": "/obj/geo1/box1", "origin": [0.0, 0.0]}, "fewer than the minimum"),
    ("radial_array", {"input_path": "/obj/geo1/box1", "count": 1, "radius": 2.0}, "below the minimum"),
    ("radial_array", {"input_path": "/obj/geo1/box1", "count": 4, "radius": 0}, "exclusive minimum"),
    ("auto_uv", {"input_path": "/obj/geo1/box1", "uv_attribute": "1bad"}, "pattern"),
    ("uv_project", {"input_path": "/obj/geo1/box1", "projection": "cube"}, "not one of the allowed options"),
    ("combine_meshes", {"input_paths": ["/obj/geo1/only_one"]}, "fewer than the minimum"),
    ("triangulate_mesh", {"object_name": "Cube"}, "Missing required input: input_path"),
]


def _published_tools() -> Dict[str, Dict[str, Any]]:
    manifest = yaml_loads(TOOLS_PATH.read_text(encoding="utf-8"))
    return {"houdini_mesh_ops__{}".format(tool["name"]): tool for tool in manifest.get("tools", [])}


def _recipe_handlers() -> Dict[str, Any]:
    loaded, skipped = scan_and_load_strict(extra_paths=[str(SKILL_DIR.parent)], dcc_name="houdini")
    assert skipped == []

    server = MagicMock()
    handlers: Dict[str, Any] = {}
    server.register_handler.side_effect = lambda name, handler: handlers.__setitem__(name, handler)
    register_recipes_tools(server, skills=loaded, dcc_name="houdini")
    return handlers


def _materialize_arguments(
    arguments: Dict[str, Any],
    inputs: Dict[str, Any],
    inputs_schema: Dict[str, Any],
) -> Dict[str, Any]:
    properties = inputs_schema.get("properties", {})
    materialized: Dict[str, Any] = {}
    for name, value in arguments.items():
        if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
            param = value[2:-1]
            if param in inputs:
                materialized[name] = inputs[param]
            else:
                materialized[name] = properties[param]["default"]
        else:
            materialized[name] = value
    return materialized


def _sample_readback(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    readback: Dict[str, Any] = {
        "verified": True,
        "point_count": 8,
        "primitive_count": 6,
        "vertex_count": 24,
    }
    if extra:
        readback.update(extra)
    return readback


def _sample_receipt(recipe_name: str) -> Dict[str, Any]:
    node = {"path": "/obj/geo1/op1", "name": "op1", "type": "sop"}
    if recipe_name == "loft_sections":
        return {
            "sections": ["/obj/geo1/sec0", "/obj/geo1/sec1"],
            "merge_node": node,
            "node": node,
            "readback": _sample_readback(),
        }
    if recipe_name == "lathe_profile":
        return {
            "profile": "/obj/geo1/profile1",
            "node": node,
            "parameters": {"axis": "y", "segments": 32},
            "readback": _sample_readback(),
        }
    if recipe_name == "boolean_op":
        return {
            "inputs": ["/obj/geo1/box1", "/obj/geo1/sphere1"],
            "node": node,
            "parameters": {"operation": "subtract"},
            "readback": _sample_readback(),
        }
    if recipe_name == "radial_array":
        return {
            "input_path": "/obj/geo1/box1",
            "node": node,
            "points_node": node,
            "orientation_node": node,
            "parameters": {"count": 4, "radius": 3.5},
            "readback": _sample_readback(),
        }
    if recipe_name in {"auto_uv", "uv_project"}:
        return {
            "input_path": "/obj/geo1/box1",
            "node": node,
            "parameters": {"uv_attribute": "uv"},
            "readback": _sample_readback({"uv_attribute": "uv"}),
        }
    if recipe_name == "combine_meshes":
        return {
            "input_paths": ["/obj/geo1/box1", "/obj/geo1/sphere1"],
            "node": node,
            "input_count": 2,
        }
    if recipe_name == "triangulate_mesh":
        return {"input_path": "/obj/geo1/box1", "node": node}
    return {
        "input_path": "/obj/geo1/box1",
        "node": node,
        "parameters": {},
        "readback": _sample_readback(),
    }


def test_recipe_pack_loads_with_expected_metadata() -> None:
    pack = load_recipe_pack(str(RECIPES_PATH), skill_name="houdini-mesh-ops")
    assert {item.name for item in pack} == EXPECTED_RECIPES
    for item in pack:
        assert item.dcc == "houdini"
        assert item.toolset_profiles == ["mesh-ops"]
        assert item.steps


def test_all_routed_tools_are_published_in_houdini_mesh_ops_and_schemas_match() -> None:
    published = _published_tools()
    pack = load_recipe_pack(str(RECIPES_PATH), skill_name="houdini-mesh-ops")

    routed: Set[str] = set()
    for recipe in pack:
        Draft202012Validator.check_schema(recipe.inputs_schema)
        Draft202012Validator.check_schema(recipe.output_contract)

        required_inputs = set(recipe.inputs_schema.get("required", []))
        properties = recipe.inputs_schema.get("properties", {})

        for step in recipe.steps or []:
            tool_name = step["tool"]
            routed.add(tool_name)
            assert tool_name in published, "Routed tool not published in houdini-mesh-ops: {}".format(tool_name)

            tool_contract = published[tool_name]
            for value in (step.get("arguments") or {}).values():
                if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
                    param = value[2:-1]
                    assert param in properties, "Unregistered placeholder ${{{}}} in {}".format(param, recipe.name)
                    assert param in required_inputs or "default" in properties[param], (
                        "Placeholder ${{{}}} in {} is neither required nor defaulted".format(param, recipe.name)
                    )

            materialized = _materialize_arguments(
                step.get("arguments") or {},
                VALID_INPUTS[recipe.name],
                recipe.inputs_schema,
            )
            Draft202012Validator(tool_contract["input_schema"]).validate(materialized)

        receipt = _sample_receipt(recipe.name)
        Draft202012Validator(recipe.output_contract).validate(receipt)
        if len(recipe.steps or []) == 1:
            final_tool = published[recipe.steps[0]["tool"]]
            if "output_schema" in final_tool:
                Draft202012Validator(final_tool["output_schema"]).validate(receipt)

    assert routed <= set(published)


def test_recipes_are_discoverable_and_applicable_through_core_handlers() -> None:
    handlers = _recipe_handlers()

    listed = handlers["recipes__list"](json.dumps({"skill": "houdini-mesh-ops"}))
    assert listed["success"] is True
    assert {recipe["name"] for recipe in listed["context"]["recipes"]} == EXPECTED_RECIPES

    search = handlers["recipes__search"](json.dumps({"query": "loft", "dcc": "houdini"}))
    assert search["success"] is True
    assert [recipe["name"] for recipe in search["context"]["recipes"]] == ["loft_sections"]

    fetched = handlers["recipes__get"](json.dumps({"skill": "houdini-mesh-ops", "anchor": "auto_uv"}))
    assert fetched["success"] is True
    assert fetched["context"]["recipe"]["name"] == "auto_uv"

    for recipe_name, payload in VALID_INPUTS.items():
        validated = handlers["recipes__validate"](
            json.dumps({"skill": "houdini-mesh-ops", "recipe": recipe_name, "inputs": payload})
        )
        assert validated["success"] is True, recipe_name
        assert validated["context"]["valid"] is True, (recipe_name, validated["context"]["errors"])

        applied = handlers["recipes__apply"](
            json.dumps({"skill": "houdini-mesh-ops", "recipe": recipe_name, "inputs": payload})
        )
        assert applied["success"] is True, recipe_name
        assert applied["context"]["inputs"] == payload
        assert applied["context"]["steps"]


@pytest.mark.parametrize(("recipe_name", "payload", "expected_fragment"), INVALID_CASES)
def test_invalid_inputs_are_rejected(recipe_name: str, payload: Dict[str, Any], expected_fragment: str) -> None:
    handlers = _recipe_handlers()
    pack = {item.name: item.to_dict() for item in load_recipe_pack(str(RECIPES_PATH), skill_name="houdini-mesh-ops")}

    direct_errors = validate_recipe_inputs(pack[recipe_name], payload)
    assert direct_errors, "Expected validation errors for {}: {}".format(recipe_name, payload)
    assert any(expected_fragment in error for error in direct_errors), direct_errors

    applied = handlers["recipes__apply"](
        json.dumps({"skill": "houdini-mesh-ops", "recipe": recipe_name, "inputs": payload})
    )
    assert applied["success"] is False
    assert applied["message"] == "Recipe inputs are invalid."


def test_invalid_input_values_are_not_echoed() -> None:
    handlers = _recipe_handlers()
    sentinel = "do-not-echo-this-value"

    invalid = handlers["recipes__apply"](
        json.dumps(
            {
                "skill": "houdini-mesh-ops",
                "recipe": "radial_array",
                "inputs": {"input_path": "/obj/geo1/box1", "count": sentinel, "radius": 2.0},
            }
        )
    )
    assert invalid["success"] is False
    assert sentinel not in json.dumps(invalid)


@pytest.mark.parametrize("recipe_name", ["auto_uv", "uv_project"])
def test_uv_output_contract_rejects_unverified_or_empty_readback(recipe_name: str) -> None:
    pack = {item.name: item for item in load_recipe_pack(str(RECIPES_PATH), skill_name="houdini-mesh-ops")}
    validator = Draft202012Validator(pack[recipe_name].output_contract)
    valid = _sample_receipt(recipe_name)
    validator.validate(valid)

    no_uv_attr = dict(valid, readback={k: v for k, v in valid["readback"].items() if k != "uv_attribute"})
    with pytest.raises(ValidationError):
        validator.validate(no_uv_attr)

    empty_prims = dict(valid, readback=dict(valid["readback"], primitive_count=0))
    with pytest.raises(ValidationError):
        validator.validate(empty_prims)

    unverified = dict(valid, readback=dict(valid["readback"], verified=False))
    with pytest.raises(ValidationError):
        validator.validate(unverified)
