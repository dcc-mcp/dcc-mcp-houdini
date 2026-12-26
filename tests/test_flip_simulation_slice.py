"""Unit tests for the FLIP liquid vertical slice and simulation cache jobs."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from domain_graph_fakes import Node, Parm
from skill_error_assertions import skill_error_detail
from skill_loader import skill_script_import_context

from dcc_mcp_houdini import _isolated_jobs, _simulation_jobs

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
