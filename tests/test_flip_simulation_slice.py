"""Unit tests for the FLIP liquid vertical slice and simulation cache jobs."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from domain_graph_fakes import Node, Parm
from skill_error_assertions import skill_error_detail
from skill_loader import skill_script_import_context

from dcc_mcp_houdini import _isolated_jobs, _simulation_jobs, _simulation_worker

_SIM_ROOT = Path(__file__).parents[1] / "src" / "dcc_mcp_houdini" / "skills" / "houdini-simulation"


def _load(name):
    spec = importlib.util.spec_from_file_location("flip_slice_" + name[:-3], _SIM_ROOT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with skill_script_import_context(spec):
        spec.loader.exec_module(module)
    return module


class _MenuParm(Parm):
    def __init__(self, name, value=0, menu_items=()):
        super().__init__(name, value)
        self._menu_items = tuple(menu_items)
        self.pressed = 0

    def menuItems(self):
        return self._menu_items

    def evalAsString(self):
        return str(self.value)

    def pressButton(self):
        self.pressed += 1


class _FlipNode(Node):
    def __init__(
        self, path, type_name="geo", parent=None, child_category=None, node_category="Object", version_ok=True
    ):
        super().__init__(path, type_name, parent, child_category, node_category)
        self.display_flag = False
        self.version_ok = version_ok
        self.on_execute = None
        self._configure_default_parms(type_name)

    def _configure_default_parms(self, type_name):
        base = type_name.split("::", 1)[0]
        if base == "flipobject":
            self.parms["particlesep"] = Parm("particlesep", 0.1)
            self.parms["soppath"] = Parm("soppath", "")
        elif base == "flipsolver":
            self._tuples = {
                "limit_size": (Parm("limit_sizex", 10.0), Parm("limit_sizey", 10.0), Parm("limit_sizez", 10.0)),
                "limit_t": (Parm("limit_tx", 0.0), Parm("limit_ty", 0.0), Parm("limit_tz", 0.0)),
            }
        elif base == "volumesource":
            menu = ("menu", "sourceflip", "sinkflip") if self.version_ok else ("menu", "sourcing")
            self.parms["initialize"] = _MenuParm("initialize", "menu", menu)
            self.parms["soppath"] = Parm("soppath", "")
        elif base == "object_merge":
            self.parms["objpath1"] = Parm("objpath1", "")
        elif base == "flipsource":
            self.parms["voxelsize"] = Parm("voxelsize", 0.1)
            self.parms["particlesep"] = Parm("particlesep", 0.1)
        elif base == "dopimport":
            self.parms["doppath"] = Parm("doppath", "")
            self.parms["objpattern"] = Parm("objpattern", "")
            self.parms["importstyle"] = _MenuParm("importstyle", "fetch", ("fetch", "points"))
            self.parms["geodatapath"] = Parm("geodatapath", "Geometry")
        elif base == "filecache":
            self.parms["filemethod"] = _MenuParm("filemethod", "constructed", ("constructed", "explicit"))
            self.parms["file"] = Parm("file", "")
            self.parms["trange"] = _MenuParm("trange", "off", ("off", "normal"))
            f1 = Parm("f1", 1.0)
            f1.keys = ("$FSTART",)
            f2 = Parm("f2", 240.0)
            f2.keys = ("$FEND",)
            f3 = Parm("f3", 1.0)
            self.parms["f1"] = f1
            self.parms["f2"] = f2
            self.parms["f3"] = f3
            exec_parm = _MenuParm("execute", 0)
            owner = self

            def _press():
                exec_parm.pressed += 1
                if callable(owner.on_execute):
                    owner.on_execute(owner)

            exec_parm.pressButton = _press
            self.parms["execute"] = exec_parm

    def parmTuple(self, name):
        return getattr(self, "_tuples", {}).get(name)

    def setDisplayFlag(self, value):
        self.display_flag = bool(value)

    def isDisplayFlagSet(self):
        return self.display_flag

    def createNode(self, node_type, node_name=None):
        if self.reject_create:
            raise RuntimeError("type unavailable")
        name = node_name or node_type.replace("::", "_") + "1"
        child_category = {
            "copnet": "Cop",
            "topnet": "Top",
            "dopnet": "Dop",
            "geo": "Sop",
        }.get(node_type)
        actual_type = (
            "filecache::2.0"
            if node_type == "filecache"
            else ("flipsolver::2.0" if node_type == "flipsolver" else node_type)
        )
        return _FlipNode(
            self.path() + "/" + name, actual_type, self, child_category, self.child_category, self.version_ok
        )


class _FakeGeometry:
    registry = {}

    def __init__(self):
        self._data = None

    def loadFromFile(self, path):
        if path not in self.registry:
            raise RuntimeError("unreadable geometry: {}".format(path))
        entry = self.registry[path]
        if isinstance(entry, Exception):
            raise entry
        self._data = entry

    def intrinsicValue(self, name):
        if name == "pointcount":
            return self._data["points"]
        if name == "primitivecount":
            return self._data["prims"]
        raise KeyError(name)

    def boundingBox(self):
        bmin, bmax = self._data["bbox"]
        return SimpleNamespace(minvec=lambda: bmin, maxvec=lambda: bmax)


def _flip_scene(version=(22, 0, 368), sourceflip_supported=True, is_ui=False):
    _FakeGeometry.registry = {}
    root = _FlipNode("/obj", "obj", child_category="Object", version_ok=sourceflip_supported)
    geo = _FlipNode("/obj/src_geo", "geo", root, "Sop", "Object", version_ok=sourceflip_supported)
    sphere = _FlipNode("/obj/src_geo/sphere1", "sphere", geo, None, "Sop", version_ok=sourceflip_supported)
    hou = SimpleNamespace(
        node=lambda path: root.registry.get(path),
        applicationVersion=lambda: version,
        applicationVersionString=lambda: ".".join(str(p) for p in version),
        isUIAvailable=lambda: is_ui,
        Geometry=_FakeGeometry,
        hipFile=SimpleNamespace(
            path=lambda: "untitled.hip",
            name=lambda: "untitled.hip",
            setName=lambda name: None,
            save=lambda file_name, save_to_recent_files=False: Path(file_name).write_bytes(b"hip"),
        ),
    )
    return root, geo, sphere, hou


# --- Validation & version gate ---


@pytest.mark.parametrize("version", [(20, 0, 0), (20, 5, 550), (22, 0, 368)])
def test_check_houdini_version_accepts_supported(version):
    hou = SimpleNamespace(applicationVersion=lambda: version)
    assert _simulation_jobs.check_houdini_version(hou) == version


@pytest.mark.parametrize("version", [(19, 5, 805), (18, 0), "22.0"])
def test_check_houdini_version_rejects_unsupported(version):
    hou = SimpleNamespace(applicationVersion=lambda: version)
    with pytest.raises(ValueError):
        _simulation_jobs.check_houdini_version(hou)


def test_frame_range_validation_positive_and_negative():
    assert _simulation_jobs.validate_frame_range([1, 5]) == {
        "start": 1,
        "end": 5,
        "step": 1,
        "frames": [1, 2, 3, 4, 5],
        "frame_count": 5,
    }
    assert _simulation_jobs.validate_frame_range([1, 5, 2])["frames"] == [1, 3, 5]
    for bad in ([5, 1], [1, 5, 0], [1, 5, -1], [1, 121], [1.5, 3], [True, 3], [1]):
        with pytest.raises(ValueError):
            _simulation_jobs.validate_frame_range(bad)


def test_output_pattern_validation_and_expansion():
    assert _simulation_jobs.validate_output_pattern(r"cache\flip.$F4.bgeo.sc", 3) == "cache/flip.$F4.bgeo.sc"
    assert _simulation_jobs.validate_output_pattern("cache/single.bgeo.sc", 1) == "cache/single.bgeo.sc"
    with pytest.raises(ValueError, match="frame token"):
        _simulation_jobs.validate_output_pattern("cache/static.bgeo.sc", 3)
    with pytest.raises(ValueError):
        _simulation_jobs.validate_output_pattern("", 1)
    assert _simulation_jobs.expand_frame_path("a.$F4.bgeo.sc", 7) == "a.0007.bgeo.sc"
    assert _simulation_jobs.expand_frame_path("a.$F2.bgeo.sc", 7) == "a.07.bgeo.sc"
    assert _simulation_jobs.expand_frame_path("a.$F.bgeo.sc", 7) == "a.7.bgeo.sc"


def test_apply_filecache_config_clears_expressions_and_rolls_back():
    root, geo, _, _ = _flip_scene()
    fc = geo.createNode("filecache", "filecache1")
    with _simulation_jobs.apply_filecache_config(fc, "out/sim.$F4.bgeo.sc", [1, 5]) as rb:
        assert rb == {
            "filemethod": "explicit",
            "file": "out/sim.$F4.bgeo.sc",
            "trange": "normal",
            "frame_range": [1.0, 5.0, 1.0],
        }
        assert fc.parm("f1").keyframes() == ()
        assert fc.parm("f2").keyframes() == ()

    fc2 = geo.createNode("filecache", "filecache2")
    with pytest.raises(RuntimeError, match="boom"):
        with _simulation_jobs.apply_filecache_config(fc2, "out/sim.$F4.bgeo.sc", [1, 5]):
            raise RuntimeError("boom")
    assert fc2.parm("f1").keyframes() == ("$FSTART",)
    assert fc2.parm("f2").keyframes() == ("$FEND",)
    assert fc2.parm("filemethod").eval() == "constructed"


# --- setup_flip_simulation ---


def test_setup_flip_simulation_assembles_full_pipeline_without_mutating_source(tmp_path):
    root, geo, sphere, hou = _flip_scene()
    pattern = str(tmp_path / "flip.$F4.bgeo.sc")
    mod = _load("setup_flip_simulation.py")
    with patch.dict(sys.modules, {"hou": hou}):
        result = mod.setup_flip_simulation(
            source_sop_path=sphere.path(),
            output_file_pattern=pattern,
            frame_range=[1, 5],
            domain_size=[4.0, 4.0, 4.0],
            domain_center=[0.0, 1.0, 0.0],
            particle_sep=0.15,
            voxel_size=0.1,
        )
    assert result["success"], result
    ctx = result["context"]
    assert ctx["setup_state"] == "ready_to_cook"
    assert ctx["simulation_verified"] is False
    assert ctx["frame_range"] == [1, 5, 1]
    assert ctx["expected_frame_count"] == 5
    # Source geo must never be mutated.
    assert geo.children() == (sphere,)

    solver = hou.node(ctx["solver_path"])
    inputs = {c.inputIndex(): c.inputItem().path() for c in solver.inputConnections()}
    assert inputs == {0: ctx["object_path"], 3: ctx["volume_source_path"]}
    assert hou.node(ctx["volume_source_path"]).parm("initialize").evalAsString() == "sourceflip"
    assert hou.node(ctx["volume_source_path"]).parm("initialize").pressed == 1
    assert hou.node(ctx["output_dop_path"]).display_flag is True
    assert hou.node(ctx["cache_node_path"]).display_flag is True
    assert ctx["readback"]["filecache"]["frame_range"] == [1.0, 5.0, 1.0]
    assert ctx["readback"]["dopimport"]["doppath"] == ctx["network_path"]
    assert ctx["readback"]["dopimport"]["objpattern"] == "water"
    assert ctx["readback"]["solver"]["limit_sizex"] == 4.0


def test_setup_flip_simulation_reuses_existing_network_and_explicit_emission(tmp_path):
    root, geo, sphere, hou = _flip_scene()
    existing_dop = root.createNode("dopnet", "flip_dop1")
    existing_solver = existing_dop.createNode("flipsolver", "flipsolver1")
    emission = geo.createNode("flipsource", "custom_emission")
    mod = _load("setup_flip_simulation.py")
    with patch.dict(sys.modules, {"hou": hou}):
        result = mod.setup_flip_simulation(
            source_sop_path=sphere.path(),
            emission_sop_path=emission.path(),
            output_file_pattern=str(tmp_path / "flip.$F4.bgeo.sc"),
            frame_range=[1, 3],
            include_gravity=False,
        )
    assert result["success"], result
    ctx = result["context"]
    assert ctx["created"]["network"] is False
    assert ctx["created"]["solver"] is False
    assert ctx["solver_path"] == existing_solver.path()
    assert ctx["emission_sop_path"] == emission.path()
    assert ctx["gravity_path"] is None
    assert hou.node(ctx["output_geo_path"]).node("flipsource1") is None


def test_setup_flip_simulation_rejects_old_houdini_and_missing_sourceflip(tmp_path):
    _, _, sphere, old_hou = _flip_scene(version=(19, 5, 805))
    mod = _load("setup_flip_simulation.py")
    with patch.dict(sys.modules, {"hou": old_hou}):
        res_old = mod.setup_flip_simulation(sphere.path(), str(tmp_path / "f.$F4.bgeo.sc"), [1, 3])
    assert not res_old["success"]
    assert "Houdini 20.0.0+" in skill_error_detail(res_old)

    root, _, sphere2, no_sf_hou = _flip_scene(sourceflip_supported=False)
    with patch.dict(sys.modules, {"hou": no_sf_hou}):
        res_sf = mod.setup_flip_simulation(sphere2.path(), str(tmp_path / "f.$F4.bgeo.sc"), [1, 3])
    assert not res_sf["success"]
    assert "sourceflip" in skill_error_detail(res_sf)
    # Rolled back cleanly: no leftover flip_dop1 / flip_output1.
    assert root.node("flip_dop1") is None
    assert root.node("flip_output1") is None


def test_setup_flip_simulation_rolls_back_on_bad_solver_parameter(tmp_path):
    root, geo, sphere, hou = _flip_scene()
    mod = _load("setup_flip_simulation.py")
    with patch.dict(sys.modules, {"hou": hou}):
        result = mod.setup_flip_simulation(
            source_sop_path=sphere.path(),
            output_file_pattern=str(tmp_path / "f.$F4.bgeo.sc"),
            frame_range=[1, 3],
            solver_parameters={"nonexistent_parm": 1},
        )
    assert not result["success"]
    assert root.node("flip_dop1") is None
    assert root.node("flip_output1") is None
    assert geo.children() == (sphere,)


# --- inspect_simulation_cache ---


def test_inspect_simulation_cache_verified_and_failure_modes(tmp_path):
    _, _, _, hou = _flip_scene()
    pattern = str(tmp_path / "flip.$F4.bgeo.sc")
    for frame in (1, 2, 3):
        fp = tmp_path / "flip.{:04d}.bgeo.sc".format(frame)
        fp.write_bytes(b"bgeo" * 10)
        _FakeGeometry.registry[str(fp).replace("\\", "/")] = {
            "points": 100 + frame,
            "prims": 0,
            "bbox": ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
        }
    mod = _load("inspect_simulation_cache.py")
    with patch.dict(sys.modules, {"hou": hou}):
        ok = mod.inspect_simulation_cache(pattern, [1, 3])
    assert ok["success"]
    assert ok["context"]["simulation_verified"] is True
    assert ok["context"]["frame_count"] == 3
    assert len(ok["context"]["geometry_samples"]) == 3

    # Files-only check must not claim simulation_verified=True.
    files_only = mod.inspect_simulation_cache(pattern, [1, 3], inspect_geometry=False)
    assert files_only["context"]["files_valid"] is True
    assert files_only["context"]["geometry_inspected"] is False
    assert files_only["context"]["simulation_verified"] is False

    # Empty file fails verification.
    (tmp_path / "flip.0002.bgeo.sc").write_bytes(b"")
    with patch.dict(sys.modules, {"hou": hou}):
        empty = mod.inspect_simulation_cache(pattern, [1, 3])
    assert empty["context"]["simulation_verified"] is False
    assert len(empty["context"]["empty_frames"]) == 1

    # Missing file fails verification.
    (tmp_path / "flip.0003.bgeo.sc").unlink()
    with patch.dict(sys.modules, {"hou": hou}):
        missing = mod.inspect_simulation_cache(pattern, [1, 3])
    assert missing["context"]["simulation_verified"] is False
    assert len(missing["context"]["missing_frames"]) == 1

    # Zero-point geometry fails verification.
    (tmp_path / "flip.0002.bgeo.sc").write_bytes(b"bgeo")
    (tmp_path / "flip.0003.bgeo.sc").write_bytes(b"bgeo")
    _FakeGeometry.registry[str(tmp_path / "flip.0002.bgeo.sc").replace("\\", "/")] = {
        "points": 0,
        "prims": 0,
        "bbox": ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
    }
    with patch.dict(sys.modules, {"hou": hou}):
        zero_pts = mod.inspect_simulation_cache(pattern, [1, 3])
    assert zero_pts["context"]["simulation_verified"] is False
    assert zero_pts["context"]["empty_geometry_frames"] == [2]


# --- run_simulation_cache / get_simulation_job / cancel_simulation_job ---


def test_run_simulation_cache_sync_executes_and_verifies(tmp_path):
    _, geo, _, hou = _flip_scene()
    fc = geo.createNode("filecache", "filecache1")
    pattern = str(tmp_path / "flip.$F4.bgeo.sc").replace("\\", "/")

    def _write_cache(node):
        start = int(node.parm("f1").eval())
        end = int(node.parm("f2").eval())
        for frame in range(start, end + 1):
            fp = tmp_path / "flip.{:04d}.bgeo.sc".format(frame)
            fp.write_bytes(b"data" * 8)
            _FakeGeometry.registry[str(fp).replace("\\", "/")] = {
                "points": 50 + frame,
                "prims": 0,
                "bbox": ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            }

    fc.on_execute = _write_cache
    mod = _load("run_simulation_cache.py")
    with patch.dict(sys.modules, {"hou": hou}):
        res = mod.run_simulation_cache(fc.path(), [1, 3], output_file_pattern=pattern, background=False)
    assert res["success"], res
    assert res["context"]["simulation_verified"] is True
    assert res["context"]["verification"]["frame_count"] == 3
    assert res["context"]["trigger"] == "execute_button"


def test_run_simulation_cache_sync_flags_node_errors(tmp_path):
    _, geo, _, hou = _flip_scene()
    fc = geo.createNode("filecache", "filecache1")
    fc.error_messages = ["dop solve failed"]
    mod = _load("run_simulation_cache.py")
    with patch.dict(sys.modules, {"hou": hou}):
        res = mod.run_simulation_cache(
            fc.path(), [1, 2], output_file_pattern=str(tmp_path / "f.$F4.bgeo.sc"), background=False
        )
    assert res["success"]
    assert res["context"]["simulation_verified"] is False
    assert res["context"]["node_errors"] == ["dop solve failed"]


def test_run_simulation_cache_background_headless_and_job_lifecycle(tmp_path):
    _, geo, _, hou = _flip_scene(is_ui=False)
    fc = geo.createNode("filecache", "filecache1")
    pattern = str(tmp_path / "flip.$F4.bgeo.sc").replace("\\", "/")
    snap = tmp_path / "snapshot.hip"
    snap.write_bytes(b"hip")
    fake_status = tmp_path / "status.json"
    fake_job = {"job_id": "a" * 32, "job_kind": "simulation_cache", "state": "queued"}

    run_mod = _load("run_simulation_cache.py")
    saved_hip = tmp_path / "existing.hip"
    saved_hip.write_bytes(b"hip")
    hou.hipFile.path = lambda: str(saved_hip)
    with patch.dict(sys.modules, {"hou": hou}), patch.object(
        _simulation_jobs._rop_jobs, "_hython_executable", return_value=Path("hython")
    ), patch.object(_simulation_jobs._rop_jobs, "_save_owned_hip_snapshot", return_value=snap), patch.object(
        _isolated_jobs, "create_job", return_value=(fake_job, fake_status)
    ), patch.object(_isolated_jobs, "_read_status", return_value=dict(fake_job)), patch.object(
        _isolated_jobs, "write_status"
    ), patch.object(_isolated_jobs, "launch_job", return_value=dict(fake_job, pid=1234)) as mock_launch:
        res = run_mod.run_simulation_cache(fc.path(), [1, 4], output_file_pattern=pattern, background=True)
    assert res["success"], res
    assert res["context"]["job_id"] == "a" * 32
    assert res["context"]["recovery"]["poll_tool"] == "houdini_simulation__get_simulation_job"
    mock_launch.assert_called_once()

    # Unsaved headless scene falls back to hipFile.save snapshot and restores original name.
    restored = []
    hou.hipFile.path = lambda: "untitled.hip"
    hou.hipFile.setName = lambda name: restored.append(name)
    with patch.dict(sys.modules, {"hou": hou}), patch.object(
        _simulation_jobs._rop_jobs, "_hython_executable", return_value=Path("hython")
    ), patch.object(_isolated_jobs, "create_job", return_value=(fake_job, fake_status)), patch.object(
        _isolated_jobs, "_read_status", return_value=dict(fake_job)
    ), patch.object(_isolated_jobs, "write_status"), patch.object(
        _isolated_jobs, "launch_job", return_value=dict(fake_job, pid=1235)
    ):
        res_unsaved = run_mod.run_simulation_cache(fc.path(), [1, 2], output_file_pattern=pattern, background=True)
    assert res_unsaved["success"], res_unsaved
    assert (tmp_path / "snapshot.hip").is_file()
    assert restored == ["untitled.hip"]

    # Wrong job kind rejected.
    get_mod = _load("get_simulation_job.py")
    with patch.object(_isolated_jobs, "read_job", return_value={"job_id": "b" * 32, "job_kind": "node_cook"}):
        bad = get_mod.get_simulation_job("b" * 32)
    assert not bad["success"]

    # Cancel active job delegates to _isolated_jobs.cancel_job.
    cancel_mod = _load("cancel_simulation_job.py")
    with patch.object(
        _isolated_jobs,
        "read_job",
        return_value={"job_id": "a" * 32, "job_kind": "simulation_cache", "state": "running"},
    ), patch.object(
        _isolated_jobs,
        "cancel_job",
        return_value={
            "job_id": "a" * 32,
            "job_kind": "simulation_cache",
            "state": "cancelled",
            "cancel_requested": True,
        },
    ) as mock_cancel, patch.object(_simulation_jobs._rop_jobs, "_remove_owned_hip_snapshot"):
        cancelled = cancel_mod.cancel_simulation_job("a" * 32)
    assert cancelled["success"]
    assert cancelled["context"]["state"] == "cancelled"
    mock_cancel.assert_called_once_with("a" * 32)


def test_run_simulation_cache_background_rejects_dirty_ui_scene(tmp_path):
    _, geo, _, hou = _flip_scene(is_ui=True)
    fc = geo.createNode("filecache", "filecache1")
    run_mod = _load("run_simulation_cache.py")
    with patch.dict(sys.modules, {"hou": hou}), patch.object(
        _simulation_jobs._rop_jobs, "_hython_executable", return_value=Path("hython")
    ), patch.object(
        _simulation_jobs._rop_jobs,
        "_validate_saved_hip",
        side_effect=ValueError("Background rendering rejects unsaved changes"),
    ):
        res = run_mod.run_simulation_cache(
            fc.path(), [1, 3], output_file_pattern=str(tmp_path / "f.$F4.bgeo.sc"), background=True
        )
    assert not res["success"]
    assert "unsaved changes" in skill_error_detail(res)


def test_setup_flip_simulation_rejects_invalid_bounds_and_non_sop(tmp_path):
    root, geo, sphere, hou = _flip_scene()
    mod = _load("setup_flip_simulation.py")
    with patch.dict(sys.modules, {"hou": hou}):
        bad_parent = mod.setup_flip_simulation(root.path(), str(tmp_path / "f.$F4.bgeo.sc"), [1, 3])
        bad_domain = mod.setup_flip_simulation(
            sphere.path(), str(tmp_path / "f.$F4.bgeo.sc"), [1, 3], domain_size=[1.0, 0.0, 1.0]
        )
        bad_sep = mod.setup_flip_simulation(sphere.path(), str(tmp_path / "f.$F4.bgeo.sc"), [1, 3], particle_sep=-0.1)
    assert not bad_parent["success"]
    assert not bad_domain["success"]
    assert not bad_sep["success"]


def test_setup_flip_simulation_skill_entry_sanity():
    mod = _load("setup_flip_simulation.py")
    assert callable(mod.main)


# --- Regression tests for PR #403 review findings ---


def test_frame_range_rejects_huge_range_without_allocating():
    for huge in ([1, 10**9], [1, 10**9, 2], [0, 10**12]):
        with pytest.raises(ValueError, match="maximum allowed"):
            _simulation_jobs.validate_frame_range(huge)


@pytest.mark.parametrize(
    "pattern",
    [
        "cache/flip.$FSTART.bgeo.sc",
        "cache/flip.$FEND.bgeo.sc",
        "cache/flip.$FOO.bgeo.sc",
        "cache/flip.$F5.bgeo.sc",
        "cache/flip.$F04.bgeo.sc",
        "cache/flip.$F1.bgeo.sc",
        "cache/flip_$F_test.bgeo.sc",
    ],
)
def test_output_pattern_rejects_variable_prefixes_and_unsupported_padding(pattern):
    with pytest.raises(ValueError, match="frame token"):
        _simulation_jobs.validate_output_pattern(pattern, 3)
    assert _simulation_jobs.expand_frame_path(pattern, 7) == pattern


def test_houdini_path_var_expansion_and_missing_hou_error(tmp_path):
    hip_dir = tmp_path / "hip_root"
    job_dir = tmp_path / "job_root"
    (hip_dir / "cache").mkdir(parents=True)
    (job_dir / "cache").mkdir(parents=True)
    for frame in (1, 2):
        (hip_dir / "cache" / "flip.{:04d}.bgeo.sc".format(frame)).write_bytes(b"bgeo" * 4)
        (job_dir / "cache" / "sim.{:04d}.bgeo.sc".format(frame)).write_bytes(b"bgeo" * 4)

    def _expand(text, frame):
        expanded = text.replace("$HIP", str(hip_dir)).replace("$JOB", str(job_dir))
        return _simulation_jobs.expand_frame_path(expanded, int(frame))

    _, _, _, hou = _flip_scene()
    hou.text = SimpleNamespace(expandStringAtFrame=_expand)

    for pattern, root in (("$HIP/cache/flip.$F4.bgeo.sc", hip_dir), ("$JOB/cache/sim.$F4.bgeo.sc", job_dir)):
        res = _simulation_jobs.verify_cache_files(pattern, [1, 2], hou=hou, inspect_geometry=False)
        assert res["files_valid"] is True
        assert res["output_file_pattern"] == pattern
        assert res["matched_frames"][0]["path"].startswith(str(root).replace("\\", "/"))

        # Without hou.text.expandStringAtFrame, unexpanded $HIP/$JOB must fail explicitly.
        with pytest.raises(ValueError, match=r"\$HIP/\$JOB"):
            _simulation_jobs.verify_cache_files(pattern, [1, 2], hou=None, inspect_geometry=False)

    # inspect_simulation_cache with inspect_geometry=False must still expand $HIP when hou is available.
    mod = _load("inspect_simulation_cache.py")
    with patch.dict(sys.modules, {"hou": hou}):
        ok = mod.inspect_simulation_cache("$HIP/cache/flip.$F4.bgeo.sc", [1, 2], inspect_geometry=False)
    assert ok["success"], ok
    assert ok["context"]["files_valid"] is True
    assert ok["context"]["simulation_verified"] is False


def test_execute_filecache_sync_validates_type_and_options_before_cook(tmp_path):
    _, geo, sphere, hou = _flip_scene()
    fc = geo.createNode("filecache", "filecache1")
    pattern = str(tmp_path / "flip.$F4.bgeo.sc").replace("\\", "/")

    # Non-filecache SOP rejected.
    with pytest.raises(ValueError, match="expected 'filecache'"):
        _simulation_jobs.execute_filecache_sync(hou, sphere.path(), [1, 2], output_pattern=pattern)
    # Non-SOP node rejected.
    with pytest.raises(ValueError, match="SOP filecache"):
        _simulation_jobs.execute_filecache_sync(hou, geo.path(), [1, 2], output_pattern=pattern)
    # Invalid inspection options fail BEFORE triggering cache execution.
    with pytest.raises(ValueError, match="inspect_geometry"):
        _simulation_jobs.execute_filecache_sync(hou, fc.path(), [1, 2], output_pattern=pattern, inspect_geometry="yes")
    with pytest.raises(ValueError, match="max_sample_frames"):
        _simulation_jobs.execute_filecache_sync(hou, fc.path(), [1, 2], output_pattern=pattern, max_sample_frames=0)
    assert fc.parm("execute").pressed == 0


def test_execute_filecache_sync_rejects_stale_unchanged_cache_files(tmp_path):
    _, geo, _, hou = _flip_scene()
    fc = geo.createNode("filecache", "filecache1")
    pattern = str(tmp_path / "flip.$F4.bgeo.sc").replace("\\", "/")
    for frame in (1, 2):
        fp = tmp_path / "flip.{:04d}.bgeo.sc".format(frame)
        fp.write_bytes(b"stale" * 4)
        _FakeGeometry.registry[str(fp).replace("\\", "/")] = {
            "points": 100,
            "prims": 0,
            "bbox": ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
        }
    # on_execute leaves pre-existing files untouched.
    fc.on_execute = lambda node: None
    res = _simulation_jobs.execute_filecache_sync(hou, fc.path(), [1, 2], output_pattern=pattern)
    assert res["simulation_verified"] is False
    assert res["verification"]["files_valid"] is False
    assert len(res["verification"]["stale_frames"]) == 2

    # When the cook actually rewrites the files with fresh content/mtime, verification passes.
    def _rewrite(node):
        for frame in (1, 2):
            fp = tmp_path / "flip.{:04d}.bgeo.sc".format(frame)
            fp.write_bytes(b"fresh_data" * 5)
            os.utime(fp, (fp.stat().st_atime + 2, fp.stat().st_mtime + 2))

    fc.on_execute = _rewrite
    res_fresh = _simulation_jobs.execute_filecache_sync(hou, fc.path(), [1, 2], output_pattern=pattern)
    assert res_fresh["simulation_verified"] is True
    assert res_fresh["verification"]["stale_frames"] == []


def test_launch_simulation_job_cleans_orphan_dir_and_records_source_hip(tmp_path):
    _, geo, _, hou = _flip_scene(is_ui=False)
    fc = geo.createNode("filecache", "filecache1")
    pattern = str(tmp_path / "flip.$F4.bgeo.sc").replace("\\", "/")
    saved_hip = tmp_path / "scene.hip"
    saved_hip.write_bytes(b"hip")
    hou.hipFile.path = lambda: str(saved_hip)

    # Reject non-filecache node in launch_simulation_job too.
    with pytest.raises(ValueError, match="SOP filecache"):
        _simulation_jobs.launch_simulation_job(hou, geo.path(), [1, 2], output_pattern=pattern)

    # Orphan queued job dir removed when _save_owned_hip_snapshot raises.
    job_dir_saved = tmp_path / "job_saved_fail"
    job_dir_saved.mkdir()
    status_saved = job_dir_saved / "status.json"
    status_saved.write_text("{}", encoding="utf-8")
    with patch.object(_simulation_jobs._rop_jobs, "_hython_executable", return_value=Path("hython")), patch.object(
        _isolated_jobs, "create_job", return_value=({"job_id": "c" * 32, "state": "queued"}, status_saved)
    ), patch.object(_simulation_jobs._rop_jobs, "_save_owned_hip_snapshot", side_effect=ValueError("backup failed")):
        with pytest.raises(ValueError, match="backup failed"):
            _simulation_jobs.launch_simulation_job(hou, fc.path(), [1, 2], output_pattern=pattern)
    assert not job_dir_saved.exists()

    # Orphan queued job dir removed when unsaved hipFile.save raises.
    hou.hipFile.path = lambda: "untitled.hip"
    hou.hipFile.save = lambda file_name, save_to_recent_files=False: (_ for _ in ()).throw(RuntimeError("disk full"))
    job_dir_unsaved = tmp_path / "job_unsaved_fail"
    job_dir_unsaved.mkdir()
    status_unsaved = job_dir_unsaved / "status.json"
    status_unsaved.write_text("{}", encoding="utf-8")
    with patch.object(_simulation_jobs._rop_jobs, "_hython_executable", return_value=Path("hython")), patch.object(
        _isolated_jobs, "create_job", return_value=({"job_id": "d" * 32, "state": "queued"}, status_unsaved)
    ):
        with pytest.raises(RuntimeError, match="disk full"):
            _simulation_jobs.launch_simulation_job(hou, fc.path(), [1, 2], output_pattern=pattern)
    assert not job_dir_unsaved.exists()

    # Successful headless launch stores source_hip_path alongside hip_path snapshot.
    hou.hipFile.path = lambda: str(saved_hip)
    job_dir_ok = tmp_path / "job_ok"
    job_dir_ok.mkdir()
    status_ok = job_dir_ok / "status.json"
    snap_ok = job_dir_ok / "snapshot.hip"
    snap_ok.write_bytes(b"hip")
    written = {}

    def _capture_status(path, data):
        written.update(data)

    with patch.object(_simulation_jobs._rop_jobs, "_hython_executable", return_value=Path("hython")), patch.object(
        _isolated_jobs, "create_job", return_value=({"job_id": "e" * 32, "state": "queued"}, status_ok)
    ), patch.object(_simulation_jobs._rop_jobs, "_save_owned_hip_snapshot", return_value=snap_ok), patch.object(
        _isolated_jobs, "_read_status", return_value={"job_id": "e" * 32, "state": "queued"}
    ), patch.object(_isolated_jobs, "write_status", side_effect=_capture_status), patch.object(
        _isolated_jobs, "launch_job", return_value={"job_id": "e" * 32, "state": "queued", "pid": 99}
    ):
        _simulation_jobs.launch_simulation_job(hou, fc.path(), [1, 2], output_pattern=pattern)
    assert written["hip_path"] == str(snap_ok)
    assert written["source_hip_path"] == str(saved_hip)


def _run_worker(tmp_path, hou, status_payload):
    job_dir = tmp_path / "worker_job_{}".format(status_payload["job_id"])
    job_dir.mkdir(parents=True, exist_ok=True)
    snap = job_dir / "snapshot.hip"
    snap.write_bytes(b"hip")
    status_path = job_dir / "status.json"
    payload = dict(status_payload, hip_path=str(snap))
    status_path.write_text(json.dumps(payload), encoding="utf-8")
    with patch.dict(sys.modules, {"hou": hou}), patch.object(sys, "argv", ["_simulation_worker.py", str(status_path)]):
        _simulation_worker.main()
    return json.loads(status_path.read_text(encoding="utf-8")), snap


def test_simulation_worker_completed_files_only_and_cleanup(tmp_path):
    _, geo, _, hou = _flip_scene(is_ui=False)
    fc = geo.createNode("filecache", "filecache1")
    source_hip = str(tmp_path / "orig.hip")
    loaded = []
    renamed = []
    hou.hipFile.load = lambda path, suppress_save_prompt=True, ignore_load_warnings=True: loaded.append(path)
    hou.hipFile.setName = lambda name: renamed.append(name)

    pattern = str(tmp_path / "out" / "flip.$F4.bgeo.sc").replace("\\", "/")

    def _write_cache(node):
        start = int(node.parm("f1").eval())
        end = int(node.parm("f2").eval())
        for frame in range(start, end + 1):
            fp = tmp_path / "out" / "flip.{:04d}.bgeo.sc".format(frame)
            fp.write_bytes(b"bgeo" * 10)
            _FakeGeometry.registry[str(fp).replace("\\", "/")] = {
                "points": 42,
                "prims": 0,
                "bbox": ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            }

    fc.on_execute = _write_cache

    # 1. inspect_geometry=True -> completed, simulation_verified=True, source_hip_path restored, snapshot removed.
    st_ok, snap_ok = _run_worker(
        tmp_path,
        hou,
        {
            "job_id": "1" * 32,
            "cache_node_path": fc.path(),
            "frame_range": [1, 2],
            "output_file_pattern": pattern,
            "inspect_geometry": True,
            "hip_snapshot_owned": True,
            "source_hip_path": source_hip,
        },
    )
    assert st_ok["state"] == "completed"
    assert st_ok["simulation_verified"] is True
    assert loaded == [str(snap_ok)]
    assert renamed == [source_hip]
    assert not snap_ok.exists()

    # 2. inspect_geometry=False with valid files -> completed, simulation_verified=False, snapshot removed.
    renamed.clear()
    fc.on_execute = lambda node: [
        (tmp_path / "out" / "flip.{:04d}.bgeo.sc".format(f)).write_bytes(b"bgeo_new" * 10)
        and os.utime(
            tmp_path / "out" / "flip.{:04d}.bgeo.sc".format(f),
            (
                (tmp_path / "out" / "flip.{:04d}.bgeo.sc".format(f)).stat().st_atime + 2,
                (tmp_path / "out" / "flip.{:04d}.bgeo.sc".format(f)).stat().st_mtime + 2,
            ),
        )
        for f in (1, 2)
    ]
    st_files_only, snap_fo = _run_worker(
        tmp_path,
        hou,
        {
            "job_id": "2" * 32,
            "cache_node_path": fc.path(),
            "frame_range": [1, 2],
            "output_file_pattern": pattern,
            "inspect_geometry": False,
            "hip_snapshot_owned": True,
            "source_hip_path": source_hip,
        },
    )
    assert st_files_only["state"] == "completed"
    assert st_files_only["simulation_verified"] is False
    assert st_files_only["verification"]["files_valid"] is True
    assert st_files_only["verification"]["geometry_inspected"] is False
    assert not snap_fo.exists()

    # 3. inspect_geometry=False with stale/unchanged files -> failed, snapshot removed.
    fc.on_execute = lambda node: None
    st_stale, snap_stale = _run_worker(
        tmp_path,
        hou,
        {
            "job_id": "3" * 32,
            "cache_node_path": fc.path(),
            "frame_range": [1, 2],
            "output_file_pattern": pattern,
            "inspect_geometry": False,
            "hip_snapshot_owned": True,
            "source_hip_path": source_hip,
        },
    )
    assert st_stale["state"] == "failed"
    assert "stale=2" in st_stale["error"]
    assert not snap_stale.exists()

    # 4. Exception during hipFile.load -> failed with traceback, snapshot still removed.
    def _boom(*args, **kwargs):
        raise RuntimeError("corrupt hip")

    hou.hipFile.load = _boom
    st_err, snap_err = _run_worker(
        tmp_path,
        hou,
        {
            "job_id": "4" * 32,
            "cache_node_path": fc.path(),
            "frame_range": [1, 2],
            "output_file_pattern": pattern,
            "inspect_geometry": True,
            "hip_snapshot_owned": True,
            "source_hip_path": source_hip,
        },
    )
    assert st_err["state"] == "failed"
    assert "corrupt hip" in st_err["error"]
    assert "traceback" in st_err
    assert not snap_err.exists()


def test_setup_flip_simulation_rejects_source_and_emission_collisions(tmp_path):
    root, _, _, hou = _flip_scene()
    out_geo = root.createNode("geo", "flip_output1")
    src_merge = out_geo.createNode("object_merge", "source_merge1")
    flip_src = out_geo.createNode("flipsource", "flipsource1")
    dop_imp = out_geo.createNode("dopimport", "dopimport1")
    fc = out_geo.createNode("filecache", "filecache1")
    other_sop = out_geo.createNode("sphere", "other_sphere")
    pattern = str(tmp_path / "flip.$F4.bgeo.sc")
    mod = _load("setup_flip_simulation.py")

    with patch.dict(sys.modules, {"hou": hou}):
        for colliding in (src_merge, flip_src, dop_imp, fc):
            res = mod.setup_flip_simulation(colliding.path(), pattern, [1, 2])
            assert not res["success"], colliding.path()
            assert "collides" in skill_error_detail(res)
        for colliding in (dop_imp, fc):
            res = mod.setup_flip_simulation(other_sop.path(), pattern, [1, 2], emission_sop_path=colliding.path())
            assert not res["success"], colliding.path()
            assert "collides" in skill_error_detail(res)
    # No dopnet created and source_merge1 was not mutated.
    assert root.node("flip_dop1") is None
    assert src_merge.parm("objpath1").eval() == ""


def test_setup_flip_simulation_reused_node_prevalidation_and_rollback(tmp_path):
    root, _, sphere, hou = _flip_scene()
    dopnet = root.createNode("dopnet", "flip_dop1")
    old_water = dopnet.createNode("flipobject", "old_water")
    solver = dopnet.createNode("flipsolver", "flipsolver1")
    solver.setInput(0, old_water)
    vol_src = dopnet.createNode("volumesource", "source1")
    vol_src.parm("initialize").set("sourcing", follow_parm_reference=False)
    vol_src.parm("soppath").set("/obj/old_emission", follow_parm_reference=False)
    out_dop = dopnet.createNode("output", "output1")
    out_dop.setDisplayFlag(False)
    out_geo = root.createNode("geo", "flip_output1")
    bad_fc = out_geo.createNode("null", "filecache1")  # wrong node type!
    pattern = str(tmp_path / "flip.$F4.bgeo.sc")
    mod = _load("setup_flip_simulation.py")

    # 1. Prevalidation rejects incompatible filecache1 before creating water or rewiring solver.
    with patch.dict(sys.modules, {"hou": hou}):
        res_pre = mod.setup_flip_simulation(sphere.path(), pattern, [1, 2])
    assert not res_pre["success"]
    assert dopnet.node("water") is None
    assert {c.inputIndex(): c.inputItem().path() for c in solver.inputConnections()} == {0: old_water.path()}
    assert out_dop.isDisplayFlagSet() is False
    assert vol_src.parm("initialize").eval() == "sourcing"
    assert vol_src.parm("soppath").eval() == "/obj/old_emission"

    # 2. Mid-setup failure after rewiring solver/volumesource/display flag rolls back ALL reused state.
    bad_fc.destroy()
    fc = out_geo.createNode("filecache", "filecache1")
    fc.setDisplayFlag(False)
    fc.parm("file").fail_next_set = True
    with patch.dict(sys.modules, {"hou": hou}):
        res_mid = mod.setup_flip_simulation(sphere.path(), pattern, [1, 2])
    assert not res_mid["success"]
    assert dopnet.node("water") is None
    assert {c.inputIndex(): c.inputItem().path() for c in solver.inputConnections()} == {0: old_water.path()}
    assert out_dop.isDisplayFlagSet() is False
    assert fc.isDisplayFlagSet() is False
    assert vol_src.parm("initialize").eval() == "sourcing"
    assert vol_src.parm("soppath").eval() == "/obj/old_emission"
