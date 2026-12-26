"""Assemble a runnable FLIP liquid DOP network and SOP filecache output chain."""

from __future__ import annotations

import math
from contextlib import ExitStack, contextmanager
from typing import Any, Dict, Optional, Sequence

from dcc_mcp_core.skill import skill_entry, skill_exception, skill_success

from dcc_mcp_houdini._domain_graph import (
    base_node_type,
    get_node,
    hou_missing_error,
    owned_node,
    parameter_edit,
    require_category,
    validate_identifier,
    validate_parameters,
)
from dcc_mcp_houdini._simulation_jobs import (
    _restore_parms,
    _snapshot_parm,
    apply_filecache_config,
    check_houdini_version,
    validate_frame_range,
    validate_output_pattern,
)

_FLIP_SOLVER_SOURCING_INPUT = 3


def _positive_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError("{} must be a finite positive number".format(label))
    return float(value)


def _vector3(value: Any, label: str, positive: bool = False) -> tuple:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("{} must contain exactly 3 finite numbers".format(label))
    result = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            raise ValueError("{} must contain finite numbers".format(label))
        if positive and item <= 0:
            raise ValueError("{} entries must be positive".format(label))
        result.append(float(item))
    return tuple(result)


def _norm_path(path: str) -> str:
    stripped = path.rstrip("/")
    return stripped or "/"


def _check_existing_child(parent: Any, name: str, expected_base: str) -> Optional[Any]:
    existing = parent.node(name)
    if existing is not None and base_node_type(existing.type().name()) != expected_base:
        raise ValueError(
            "Existing node {} has type '{}'; expected '{}'".format(
                existing.path(), existing.type().name(), expected_base
            )
        )
    return existing


@contextmanager
def _input_rollback(node: Any):
    """Restore a reused node's input connections if setup fails later."""
    original = [(conn.inputIndex(), conn.inputItem(), conn.inputItemOutputIndex()) for conn in node.inputConnections()]
    try:
        yield
    except BaseException:
        current_indices = {conn.inputIndex() for conn in node.inputConnections()}
        original_indices = {idx for idx, _, _ in original}
        for idx in current_indices - original_indices:
            node.setInput(idx, None)
        for idx, item, out_idx in original:
            try:
                node.setInput(idx, item, out_idx)
            except TypeError:
                node.setInput(idx, item)
        raise


@contextmanager
def _display_flag_rollback(node: Any):
    """Restore a reused node's display flag if setup fails later."""
    if not hasattr(node, "setDisplayFlag"):
        yield
        return
    previous = None
    if hasattr(node, "isDisplayFlagSet"):
        try:
            previous = bool(node.isDisplayFlagSet())
        except Exception:  # noqa: BLE001
            previous = None
    try:
        yield
    except BaseException:
        if previous is not None:
            node.setDisplayFlag(previous)
        raise


def _ensure_child(stack: ExitStack, parent: Any, node_type: str, name: str, expected_base: str) -> tuple:
    existing = _check_existing_child(parent, name, expected_base)
    if existing is None:
        node = stack.enter_context(owned_node(parent, node_type, name))
        return node, True
    stack.enter_context(_input_rollback(existing))
    stack.enter_context(_display_flag_rollback(existing))
    return existing, False


def _validate_volumesource(node: Any) -> tuple:
    init_parm = node.parm("initialize")
    if init_parm is None:
        raise ValueError("volumesource node {} does not expose 'initialize' parameter".format(node.path()))
    menu_items = ()
    if hasattr(init_parm, "menuItems"):
        try:
            menu_items = tuple(init_parm.menuItems())
        except Exception:  # noqa: BLE001
            menu_items = ()
    if "sourceflip" not in menu_items:
        raise ValueError(
            "volumesource node {} does not support 'sourceflip' initialization on this build".format(node.path())
        )
    sop_parm = node.parm("soppath")
    if sop_parm is None:
        raise ValueError("volumesource node {} does not expose 'soppath' parameter".format(node.path()))
    return init_parm, sop_parm


@contextmanager
def _configure_volumesource(node: Any, emission_sop_path: str):
    init_parm, sop_parm = _validate_volumesource(node)
    snapshots = [_snapshot_parm(init_parm), _snapshot_parm(sop_parm)]
    try:
        current_init = str(init_parm.evalAsString()) if hasattr(init_parm, "evalAsString") else str(init_parm.eval())
        init_parm.set("sourceflip", follow_parm_reference=False)
        if current_init != "sourceflip" and hasattr(init_parm, "pressButton"):
            init_parm.pressButton()
        sop_parm.set(emission_sop_path, follow_parm_reference=False)
        yield {
            "initialize": str(init_parm.evalAsString())
            if hasattr(init_parm, "evalAsString")
            else str(init_parm.eval()),
            "soppath": str(sop_parm.unexpandedString())
            if hasattr(sop_parm, "unexpandedString")
            else str(sop_parm.eval()),
        }
    except BaseException:
        _restore_parms(snapshots)
        raise


def _check_source_collisions(
    parent: Any,
    output_geo_name: str,
    source_sop_path: str,
    emission_sop_path: Optional[str],
) -> None:
    out_geo_path = _norm_path(parent.path()).rstrip("/") + "/" + output_geo_name
    writable_source = {
        _norm_path(out_geo_path + "/dopimport1"),
        _norm_path(out_geo_path + "/filecache1"),
    }
    writable_emission = set(writable_source)
    if emission_sop_path is None:
        writable_source.add(_norm_path(out_geo_path + "/source_merge1"))
        writable_source.add(_norm_path(out_geo_path + "/flipsource1"))
    norm_source = _norm_path(source_sop_path)
    if norm_source == _norm_path(out_geo_path) or norm_source in writable_source:
        raise ValueError(
            "source_sop_path ({}) collides with a writable node inside output geo {}".format(
                source_sop_path, out_geo_path
            )
        )
    if emission_sop_path is not None:
        norm_emission = _norm_path(emission_sop_path)
        if norm_emission == _norm_path(out_geo_path) or norm_emission in writable_emission:
            raise ValueError(
                "emission_sop_path ({}) collides with a writable node inside output geo {}".format(
                    emission_sop_path, out_geo_path
                )
            )


def _prevalidate_existing_nodes(
    parent: Any,
    network_name: str,
    object_name: str,
    solver_name: str,
    volume_source_name: str,
    output_geo_name: str,
    include_gravity: bool,
    auto_emission: bool,
) -> None:
    existing_dop = _check_existing_child(parent, network_name, "dopnet")
    if existing_dop is not None:
        require_category(existing_dop, "Dop", children=True)
        _check_existing_child(existing_dop, object_name, "flipobject")
        _check_existing_child(existing_dop, solver_name, "flipsolver")
        existing_vol_src = _check_existing_child(existing_dop, volume_source_name, "volumesource")
        if existing_vol_src is not None:
            _validate_volumesource(existing_vol_src)
        _check_existing_child(existing_dop, "output1", "output")
        if include_gravity:
            _check_existing_child(existing_dop, "gravity1", "gravity")

    existing_out_geo = _check_existing_child(parent, output_geo_name, "geo")
    if existing_out_geo is not None:
        require_category(existing_out_geo, "Sop", children=True)
        if auto_emission:
            existing_merge = _check_existing_child(existing_out_geo, "source_merge1", "object_merge")
            if existing_merge is not None and existing_merge.parm("objpath1") is None:
                raise ValueError("object_merge node {} does not expose 'objpath1'".format(existing_merge.path()))
            _check_existing_child(existing_out_geo, "flipsource1", "flipsource")
        _check_existing_child(existing_out_geo, "dopimport1", "dopimport")
        _check_existing_child(existing_out_geo, "filecache1", "filecache")


def setup_flip_simulation(
    source_sop_path: str,
    output_file_pattern: str,
    frame_range: Sequence[Any],
    parent_path: str = "/obj",
    emission_sop_path: Optional[str] = None,
    network_name: str = "flip_dop1",
    solver_name: str = "flipsolver1",
    object_name: str = "water",
    volume_source_name: str = "source1",
    output_geo_name: str = "flip_output1",
    include_gravity: bool = True,
    particle_sep: float = 0.15,
    voxel_size: float = 0.1,
    domain_size: Optional[Sequence[float]] = None,
    domain_center: Optional[Sequence[float]] = None,
    object_parameters: Optional[Dict[str, Any]] = None,
    solver_parameters: Optional[Dict[str, Any]] = None,
) -> dict:
    try:
        import hou  # noqa: PLC0415
    except ImportError:
        return hou_missing_error()
    try:
        version = check_houdini_version(hou)
        parsed_range = validate_frame_range(frame_range)
        normalized_pattern = validate_output_pattern(output_file_pattern, parsed_range["frame_count"])
        validate_identifier(network_name, "network_name")
        validate_identifier(solver_name, "solver_name")
        validate_identifier(object_name, "object_name")
        validate_identifier(volume_source_name, "volume_source_name")
        validate_identifier(output_geo_name, "output_geo_name")
        if not isinstance(include_gravity, bool):
            raise ValueError("include_gravity must be boolean")
        sep = _positive_float(particle_sep, "particle_sep")
        vox = _positive_float(voxel_size, "voxel_size")
        size_vec = _vector3(domain_size, "domain_size", positive=True) if domain_size is not None else None
        center_vec = _vector3(domain_center, "domain_center") if domain_center is not None else None
        validate_parameters(object_parameters)
        validate_parameters(solver_parameters)

        parent = get_node(hou, parent_path)
        source_sop = require_category(get_node(hou, source_sop_path), "Sop")
        if emission_sop_path is not None:
            emission_sop = require_category(get_node(hou, emission_sop_path), "Sop")
        else:
            emission_sop = None

        _check_source_collisions(
            parent,
            output_geo_name,
            source_sop.path(),
            emission_sop.path() if emission_sop is not None else None,
        )
        _prevalidate_existing_nodes(
            parent,
            network_name,
            object_name,
            solver_name,
            volume_source_name,
            output_geo_name,
            include_gravity,
            auto_emission=(emission_sop is None),
        )

        with ExitStack() as stack:
            dopnet, created_network = _ensure_child(stack, parent, "dopnet", network_name, "dopnet")
            require_category(dopnet, "Dop", children=True)

            flip_obj, created_object = _ensure_child(stack, dopnet, "flipobject", object_name, "flipobject")
            solver, created_solver = _ensure_child(stack, dopnet, "flipsolver", solver_name, "flipsolver")
            vol_src, created_source = _ensure_child(stack, dopnet, "volumesource", volume_source_name, "volumesource")
            out_dop, _ = _ensure_child(stack, dopnet, "output", "output1", "output")
            gravity = None
            if include_gravity:
                gravity, _ = _ensure_child(stack, dopnet, "gravity", "gravity1", "gravity")

            out_geo, created_out_geo = _ensure_child(stack, parent, "geo", output_geo_name, "geo")
            require_category(out_geo, "Sop", children=True)

            if emission_sop is None:
                merge_node, _ = _ensure_child(stack, out_geo, "object_merge", "source_merge1", "object_merge")
                if merge_node.parm("objpath1") is None:
                    raise ValueError("object_merge node {} does not expose 'objpath1'".format(merge_node.path()))
                stack.enter_context(parameter_edit(merge_node, {"objpath1": source_sop.path()}))
                flipsource_node, _ = _ensure_child(stack, out_geo, "flipsource", "flipsource1", "flipsource")
                flipsource_node.setInput(0, merge_node)
                flipsource_overrides = {}
                if flipsource_node.parm("voxelsize") is not None:
                    flipsource_overrides["voxelsize"] = vox
                if flipsource_node.parm("particlesep") is not None:
                    flipsource_overrides["particlesep"] = sep
                if flipsource_overrides:
                    stack.enter_context(parameter_edit(flipsource_node, flipsource_overrides))
                emission_sop = flipsource_node

            obj_overrides = {"particlesep": sep, "soppath": source_sop.path()}
            if object_parameters:
                obj_overrides.update(object_parameters)
            applied_obj = stack.enter_context(parameter_edit(flip_obj, obj_overrides))

            solv_overrides: Dict[str, Any] = {}
            if size_vec is not None:
                solv_overrides["limit_size"] = size_vec
            if center_vec is not None:
                solv_overrides["limit_t"] = center_vec
            if solver_parameters:
                solv_overrides.update(solver_parameters)
            applied_solver = stack.enter_context(parameter_edit(solver, solv_overrides))

            vol_src_readback = stack.enter_context(_configure_volumesource(vol_src, emission_sop.path()))

            solver.setInput(0, flip_obj)
            solver.setInput(_FLIP_SOLVER_SOURCING_INPUT, vol_src)
            if gravity is not None:
                gravity.setInput(0, solver)
                out_dop.setInput(0, gravity)
            else:
                out_dop.setInput(0, solver)
            if hasattr(out_dop, "setDisplayFlag"):
                out_dop.setDisplayFlag(True)

            dopimport, _ = _ensure_child(stack, out_geo, "dopimport", "dopimport1", "dopimport")
            dopimport_overrides: Dict[str, Any] = {"doppath": dopnet.path(), "objpattern": flip_obj.name()}
            if dopimport.parm("importstyle") is not None:
                dopimport_overrides["importstyle"] = "fetch"
            if dopimport.parm("geodatapath") is not None:
                dopimport_overrides["geodatapath"] = "Geometry"
            applied_dopimport = stack.enter_context(parameter_edit(dopimport, dopimport_overrides))

            filecache, _ = _ensure_child(stack, out_geo, "filecache", "filecache1", "filecache")
            filecache.setInput(0, dopimport)
            cache_readback = stack.enter_context(apply_filecache_config(filecache, normalized_pattern, frame_range))
            if hasattr(filecache, "setDisplayFlag"):
                filecache.setDisplayFlag(True)

            return skill_success(
                "Assembled FLIP liquid simulation pipeline",
                simulation_type="flip",
                houdini_version=".".join(str(part) for part in version),
                network_path=dopnet.path(),
                solver_path=solver.path(),
                solver_type=solver.type().name(),
                object_path=flip_obj.path(),
                object_name=flip_obj.name(),
                volume_source_path=vol_src.path(),
                emission_sop_path=emission_sop.path(),
                output_dop_path=out_dop.path(),
                gravity_path=gravity.path() if gravity is not None else None,
                output_geo_path=out_geo.path(),
                dopimport_path=dopimport.path(),
                cache_node_path=filecache.path(),
                output_file_pattern=cache_readback["file"],
                frame_range=[parsed_range["start"], parsed_range["end"], parsed_range["step"]],
                expected_frame_count=parsed_range["frame_count"],
                created={
                    "network": created_network,
                    "object": created_object,
                    "solver": created_solver,
                    "volume_source": created_source,
                    "output_geo": created_out_geo,
                },
                readback={
                    "object": applied_obj,
                    "solver": applied_solver,
                    "volume_source": vol_src_readback,
                    "dopimport": applied_dopimport,
                    "filecache": cache_readback,
                },
                setup_state="ready_to_cook",
                simulation_verified=False,
            )
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to assemble FLIP simulation")


@skill_entry
def main(**kwargs) -> dict:
    return setup_flip_simulation(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
