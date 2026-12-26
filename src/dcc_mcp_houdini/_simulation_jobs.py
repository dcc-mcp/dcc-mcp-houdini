"""Bounded simulation cache execution, verification, and durable jobs.

No ``hou`` import at module load time so unit tests and job queries work
outside Houdini. Reuses :mod:`dcc_mcp_houdini._isolated_jobs` and the
HIP/hython helpers in :mod:`dcc_mcp_houdini._rop_jobs`.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from dcc_mcp_houdini import _isolated_jobs, _rop_jobs
from dcc_mcp_houdini._domain_graph import base_node_type

MIN_HOUDINI_FLIP_VERSION = (20, 0, 0)
MAX_SIMULATION_FRAMES = 120
MAX_SAMPLE_FRAMES = 16
_FRAME_TOKEN_RE = re.compile(r"\$F([234])?(?![A-Za-z0-9_])")
_HOUDINI_PATH_VAR_RE = re.compile(r"\$(?:HIP|JOB)(?![A-Za-z0-9_])|\$\{(?:HIP|JOB)\}")
_JOB_KIND = "simulation_cache"


def check_houdini_version(hou: Any, min_version: Tuple[int, ...] = MIN_HOUDINI_FLIP_VERSION) -> Tuple[int, ...]:
    """Validate that the active Houdini build meets ``min_version``."""
    raw = hou.applicationVersion()
    if not isinstance(raw, (tuple, list)) or len(raw) < 2 or not all(isinstance(part, int) for part in raw):
        raise ValueError("Houdini applicationVersion() returned an invalid value: {!r}".format(raw))
    version = tuple(int(part) for part in raw)
    if version < tuple(min_version):
        raise ValueError(
            "FLIP simulation workflow requires Houdini {}+; found {}".format(
                ".".join(str(part) for part in min_version),
                ".".join(str(part) for part in version),
            )
        )
    return version


def _require_whole_number(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("{} must be an integer".format(label))
    if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
        raise ValueError("{} must be a finite integer".format(label))
    return int(value)


def validate_frame_range(
    frame_range: Sequence[Any],
    max_frames: int = MAX_SIMULATION_FRAMES,
) -> Dict[str, Any]:
    """Validate a bounded integer frame range ``[start, end]`` or ``[start, end, step]``."""
    if not isinstance(frame_range, (list, tuple)) or len(frame_range) not in (2, 3):
        raise ValueError("frame_range must contain [start, end] or [start, end, step]")
    start = _require_whole_number(frame_range[0], "start_frame")
    end = _require_whole_number(frame_range[1], "end_frame")
    step = _require_whole_number(frame_range[2], "step") if len(frame_range) == 3 else 1
    if end < start:
        raise ValueError("frame_range end ({}) must be >= start ({})".format(end, start))
    if step <= 0:
        raise ValueError("frame_range step ({}) must be positive".format(step))
    frame_count = ((end - start) // step) + 1
    if frame_count < 1 or frame_count > max_frames:
        raise ValueError("frame_range produces {} frames; maximum allowed is {}".format(frame_count, max_frames))
    frames = list(range(start, end + 1, step))
    return {
        "start": start,
        "end": end,
        "step": step,
        "frames": frames,
        "frame_count": frame_count,
    }


def validate_output_pattern(pattern: Any, frame_count: int) -> str:
    """Validate a cache output path pattern and frame-token presence."""
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("output_file_pattern must be a non-empty string")
    if len(pattern) > 1024 or any(ord(ch) < 32 or ord(ch) == 127 for ch in pattern):
        raise ValueError("output_file_pattern contains invalid control characters or exceeds 1024 chars")
    normalized = pattern.strip().replace("\\", "/")
    if frame_count > 1 and _FRAME_TOKEN_RE.search(normalized) is None:
        raise ValueError("output_file_pattern must include a frame token ($F, $F2, $F3, or $F4) for multi-frame caches")
    return normalized


def expand_frame_path(pattern: str, frame: int) -> str:
    """Expand Houdini ``$F``/``$F2``/``$F3``/``$F4`` tokens for one integer frame."""

    def _replace(match):
        width = match.group(1)
        if width:
            return str(frame).zfill(int(width))
        return str(frame)

    return _FRAME_TOKEN_RE.sub(_replace, pattern)


def has_houdini_path_var(pattern: str) -> bool:
    """Return True when ``pattern`` references ``$HIP`` or ``$JOB``."""
    return bool(isinstance(pattern, str) and _HOUDINI_PATH_VAR_RE.search(pattern))


def _validate_inspection_options(inspect_geometry: Any, max_sample_frames: Any) -> int:
    if not isinstance(inspect_geometry, bool):
        raise ValueError("inspect_geometry must be boolean")
    sample_limit = _require_whole_number(max_sample_frames, "max_sample_frames")
    if not 1 <= sample_limit <= MAX_SAMPLE_FRAMES:
        raise ValueError("max_sample_frames must be between 1 and {}".format(MAX_SAMPLE_FRAMES))
    return sample_limit


def _require_filecache_node(hou: Any, cache_node_path: str) -> Any:
    if not isinstance(cache_node_path, str) or not cache_node_path.startswith("/"):
        raise ValueError("cache_node_path must be an absolute node path")
    node = hou.node(cache_node_path)
    if node is None:
        raise ValueError("Houdini cache node not found: {}".format(cache_node_path))
    node_type = node.type()
    category = node_type.category()
    if category is None or category.name() != "Sop":
        raise ValueError("cache_node_path must be a SOP filecache node: {}".format(cache_node_path))
    if base_node_type(node_type.name()) != "filecache":
        raise ValueError(
            "cache_node_path {} has type '{}'; expected 'filecache'".format(cache_node_path, node_type.name())
        )
    return node


def resolve_frame_path(pattern: str, frame: int, hou: Any = None) -> str:
    """Resolve Houdini path variables and frame tokens for one integer frame."""
    hou_text = getattr(hou, "text", None) if hou is not None else None
    expand_at_frame = getattr(hou_text, "expandStringAtFrame", None)
    if callable(expand_at_frame):
        return str(expand_at_frame(pattern, frame)).replace("\\", "/")
    expanded = expand_frame_path(pattern, frame)
    if has_houdini_path_var(expanded):
        raise ValueError(
            "Cannot expand Houdini path variable ($HIP/$JOB) without hou.text.expandStringAtFrame: {}".format(pattern)
        )
    return expanded


def expected_frame_files(pattern: str, frame_range: Dict[str, Any], hou: Any = None) -> List[Tuple[int, str]]:
    """Return ``[(frame, path), ...]`` for every frame in a validated range."""
    return [(frame, resolve_frame_path(pattern, frame, hou=hou)) for frame in frame_range["frames"]]


def _sample_indices(count: int, max_samples: int) -> List[int]:
    if count <= max_samples:
        return list(range(count))
    if max_samples <= 1:
        return [0]
    step = float(count - 1) / float(max_samples - 1)
    indices = []
    for slot in range(max_samples):
        idx = int(round(slot * step))
        if idx not in indices:
            indices.append(idx)
    if indices[-1] != count - 1:
        indices.append(count - 1)
    return indices


def _inspect_geometry_file(hou: Any, path: str) -> Dict[str, Any]:
    geometry = hou.Geometry()
    geometry.loadFromFile(path)
    point_count = int(geometry.intrinsicValue("pointcount"))
    prim_count = int(geometry.intrinsicValue("primitivecount"))
    bbox = None
    try:
        box = geometry.boundingBox()
        if box is not None:
            bbox = {
                "min": [round(float(v), 6) for v in box.minvec()],
                "max": [round(float(v), 6) for v in box.maxvec()],
            }
    except Exception:  # noqa: BLE001
        bbox = None
    return {
        "point_count": point_count,
        "prim_count": prim_count,
        "bounding_box": bbox,
    }


def verify_cache_files(
    pattern: str,
    frame_range: Sequence[Any],
    hou: Any = None,
    inspect_geometry: bool = True,
    max_sample_frames: int = 8,
    expected_before: Optional[Mapping[str, Optional[Dict[str, int]]]] = None,
) -> Dict[str, Any]:
    """Check frame completeness, non-empty size, freshness, and optional geometry readability."""
    sample_limit = _validate_inspection_options(inspect_geometry, max_sample_frames)
    parsed_range = validate_frame_range(frame_range)
    normalized = validate_output_pattern(pattern, parsed_range["frame_count"])
    expected = expected_frame_files(normalized, parsed_range, hou=hou)

    matched_frames: List[Dict[str, Any]] = []
    missing_frames: List[Dict[str, Any]] = []
    empty_frames: List[Dict[str, Any]] = []
    stale_frames: List[Dict[str, Any]] = []
    total_bytes = 0
    for frame, path in expected:
        if not os.path.isfile(path):
            missing_frames.append({"frame": frame, "path": path})
            continue
        size_bytes = int(os.path.getsize(path))
        entry = {"frame": frame, "path": path, "size_bytes": size_bytes}
        if size_bytes <= 0:
            empty_frames.append(entry)
            continue
        if expected_before is not None:
            prior = expected_before.get(path)
            if prior is not None and _rop_jobs._file_signature(path) == prior:
                stale_frames.append(entry)
                continue
        total_bytes += size_bytes
        matched_frames.append(entry)

    files_valid = (
        not missing_frames
        and not empty_frames
        and not stale_frames
        and len(matched_frames) == parsed_range["frame_count"]
    )

    geometry_samples: List[Dict[str, Any]] = []
    geometry_errors: List[Dict[str, Any]] = []
    empty_geometry_frames: List[int] = []
    geometry_inspected = False
    geometry_verified = False

    if inspect_geometry and hou is not None and matched_frames:
        geometry_inspected = True
        for idx in _sample_indices(len(matched_frames), sample_limit):
            item = matched_frames[idx]
            try:
                stats = _inspect_geometry_file(hou, item["path"])
                sample = dict(item, **stats)
                geometry_samples.append(sample)
                if stats["point_count"] <= 0:
                    empty_geometry_frames.append(item["frame"])
            except Exception as exc:  # noqa: BLE001
                geometry_errors.append({"frame": item["frame"], "path": item["path"], "error": str(exc)})
        geometry_verified = bool(geometry_samples) and not geometry_errors and not empty_geometry_frames

    simulation_verified = files_valid and geometry_verified
    return {
        "output_file_pattern": normalized,
        "frame_range": [parsed_range["start"], parsed_range["end"], parsed_range["step"]],
        "expected_frame_count": parsed_range["frame_count"],
        "frame_count": len(matched_frames),
        "total_bytes": total_bytes,
        "matched_frames": matched_frames,
        "missing_frames": missing_frames,
        "empty_frames": empty_frames,
        "stale_frames": stale_frames,
        "files_valid": files_valid,
        "geometry_inspected": geometry_inspected,
        "geometry_verified": geometry_verified,
        "geometry_samples": geometry_samples,
        "geometry_errors": geometry_errors,
        "empty_geometry_frames": empty_geometry_frames,
        "simulation_verified": simulation_verified,
    }


def _snapshot_parm(parm: Any) -> Tuple[Any, Tuple[Any, ...], Any]:
    keys = ()
    try:
        keys = tuple(parm.keyframes())
    except Exception:  # noqa: BLE001
        keys = ()
    raw = parm.eval()
    if not keys and isinstance(raw, str):
        try:
            raw = parm.unexpandedString()
        except Exception:  # noqa: BLE001
            pass
    return parm, keys, raw


def _restore_parms(snapshots: Sequence[Tuple[Any, Tuple[Any, ...], Any]]) -> None:
    failures: List[str] = []
    for parm, keys, value in reversed(snapshots):
        try:
            if hasattr(parm, "deleteAllKeyframes"):
                parm.deleteAllKeyframes()
            if keys and hasattr(parm, "setKeyframes"):
                parm.setKeyframes(keys)
            else:
                parm.set(value, follow_parm_reference=False)
        except Exception:  # noqa: BLE001
            failures.append(parm.name())
    if failures:
        raise RuntimeError("File cache parameter rollback failed: {}".format(", ".join(failures)))


def _set_trange_parm(trange_parm: Any) -> Any:
    menu_items = ()
    if hasattr(trange_parm, "menuItems"):
        try:
            menu_items = tuple(trange_parm.menuItems())
        except Exception:  # noqa: BLE001
            menu_items = ()
    if "normal" in menu_items:
        trange_parm.set("normal", follow_parm_reference=False)
        return "normal"
    trange_parm.set(1, follow_parm_reference=False)
    return 1


def _set_filemethod_parm(node: Any) -> Optional[str]:
    filemethod_parm = node.parm("filemethod")
    if filemethod_parm is None:
        return None
    menu_items = ()
    if hasattr(filemethod_parm, "menuItems"):
        try:
            menu_items = tuple(filemethod_parm.menuItems())
        except Exception:  # noqa: BLE001
            menu_items = ()
    value = "explicit" if "explicit" in menu_items else 1
    filemethod_parm.set(value, follow_parm_reference=False)
    if hasattr(filemethod_parm, "evalAsString"):
        try:
            return str(filemethod_parm.evalAsString())
        except Exception:  # noqa: BLE001
            pass
    return str(filemethod_parm.eval())


def read_filecache_config(node: Any) -> Dict[str, Any]:
    """Read back filecache output pattern and frame range without evaluating ``$F``."""
    file_parm = node.parm("file")
    if file_parm is None:
        raise ValueError("Cache node {} does not expose a 'file' parameter".format(node.path()))
    try:
        file_pattern = str(file_parm.unexpandedString())
    except Exception:  # noqa: BLE001
        file_pattern = str(file_parm.eval())
    filemethod_parm = node.parm("filemethod")
    filemethod = None
    if filemethod_parm is not None:
        if hasattr(filemethod_parm, "evalAsString"):
            try:
                filemethod = str(filemethod_parm.evalAsString())
            except Exception:  # noqa: BLE001
                filemethod = str(filemethod_parm.eval())
        else:
            filemethod = str(filemethod_parm.eval())
    trange_parm = node.parm("trange")
    trange = None
    if trange_parm is not None:
        if hasattr(trange_parm, "evalAsString"):
            try:
                trange = str(trange_parm.evalAsString())
            except Exception:  # noqa: BLE001
                trange = trange_parm.eval()
        else:
            trange = trange_parm.eval()
    frame_values = []
    for name in ("f1", "f2", "f3"):
        parm = node.parm(name)
        if parm is None:
            raise ValueError("Cache node {} does not expose '{}' parameter".format(node.path(), name))
        frame_values.append(parm.eval())
    return {
        "filemethod": filemethod,
        "file": file_pattern,
        "trange": trange,
        "frame_range": [float(v) for v in frame_values],
    }


@contextmanager
def apply_filecache_config(node: Any, output_pattern: Optional[str], frame_range: Sequence[Any]):
    """Configure a ``filecache`` node with expression clearing, readback, and rollback."""
    parsed_range = validate_frame_range(frame_range)
    if output_pattern is None:
        existing = read_filecache_config(node)["file"]
        normalized_pattern = validate_output_pattern(existing, parsed_range["frame_count"])
    else:
        normalized_pattern = validate_output_pattern(output_pattern, parsed_range["frame_count"])

    tracked_names = ["file", "trange", "f1", "f2", "f3"]
    if node.parm("filemethod") is not None:
        tracked_names.insert(0, "filemethod")
    snapshots: List[Tuple[Any, Tuple[Any, ...], Any]] = []
    for name in tracked_names:
        parm = node.parm(name)
        if parm is None:
            raise ValueError("Cache node {} is missing required parameter '{}'".format(node.path(), name))
        snapshots.append(_snapshot_parm(parm))

    try:
        if node.parm("filemethod") is not None:
            _set_filemethod_parm(node)
        file_parm = node.parm("file")
        if hasattr(file_parm, "deleteAllKeyframes"):
            file_parm.deleteAllKeyframes()
        file_parm.set(normalized_pattern, follow_parm_reference=False)
        _set_trange_parm(node.parm("trange"))
        # filecache::2.0 binds f1/f2 to $FSTART/$FEND expressions by default;
        # clear them before setting numeric values or Houdini ignores the range.
        for name, val in (
            ("f1", float(parsed_range["start"])),
            ("f2", float(parsed_range["end"])),
            ("f3", float(parsed_range["step"])),
        ):
            parm = node.parm(name)
            if hasattr(parm, "deleteAllKeyframes"):
                parm.deleteAllKeyframes()
            parm.set(val, follow_parm_reference=False)

        readback = read_filecache_config(node)
        expected_range = [float(parsed_range["start"]), float(parsed_range["end"]), float(parsed_range["step"])]
        if readback["frame_range"] != expected_range:
            raise RuntimeError(
                "Cache frame range readback mismatch: expected {}, got {}".format(
                    expected_range, readback["frame_range"]
                )
            )
        if readback["file"] != normalized_pattern:
            raise RuntimeError(
                "Cache output path readback mismatch: expected {!r}, got {!r}".format(
                    normalized_pattern, readback["file"]
                )
            )
        yield readback
    except BaseException:
        _restore_parms(snapshots)
        raise


def _trigger_cache_node(node: Any) -> str:
    execute_parm = node.parm("execute")
    if execute_parm is not None and hasattr(execute_parm, "pressButton"):
        execute_parm.pressButton()
        return "execute_button"
    if hasattr(node, "render"):
        try:
            node.render(verbose=False)
        except TypeError:
            node.render()
        return "render"
    raise ValueError("Cache node {} exposes neither an 'execute' button nor render()".format(node.path()))


def _ensure_output_parent(output_pattern: str, parsed_range: Dict[str, Any], hou: Any = None) -> None:
    first_path = resolve_frame_path(output_pattern, parsed_range["frames"][0], hou=hou)
    parent = Path(first_path).parent
    if str(parent):
        parent.mkdir(parents=True, exist_ok=True)


def execute_filecache_sync(
    hou: Any,
    cache_node_path: str,
    frame_range: Sequence[Any],
    output_pattern: Optional[str] = None,
    inspect_geometry: bool = True,
    max_sample_frames: int = 8,
) -> Dict[str, Any]:
    """Run a bounded cache execution synchronously and verify output artifacts."""
    version = check_houdini_version(hou)
    sample_limit = _validate_inspection_options(inspect_geometry, max_sample_frames)
    node = _require_filecache_node(hou, cache_node_path)
    parsed_range = validate_frame_range(frame_range)
    started = time.time()
    with apply_filecache_config(node, output_pattern, frame_range) as readback:
        _ensure_output_parent(readback["file"], parsed_range, hou=hou)
        expected_before = {
            path: _rop_jobs._file_signature(path)
            for _, path in expected_frame_files(readback["file"], parsed_range, hou=hou)
        }
        trigger = _trigger_cache_node(node)
        errors = list(node.errors())
        warnings = list(node.warnings())
        verification = verify_cache_files(
            readback["file"],
            frame_range,
            hou=hou,
            inspect_geometry=inspect_geometry,
            max_sample_frames=sample_limit,
            expected_before=expected_before,
        )
    elapsed = round(time.time() - started, 3)
    return {
        "cache_node_path": node.path(),
        "background": False,
        "trigger": trigger,
        "elapsed_secs": elapsed,
        "houdini_version": ".".join(str(part) for part in version),
        "readback": readback,
        "node_errors": errors,
        "node_warnings": warnings,
        "verification": verification,
        "simulation_verified": (not errors) and verification["simulation_verified"],
    }


def launch_simulation_job(
    hou: Any,
    cache_node_path: str,
    frame_range: Sequence[Any],
    output_pattern: Optional[str] = None,
    inspect_geometry: bool = True,
    max_sample_frames: int = 8,
) -> Dict[str, Any]:
    """Launch a bounded finite-frame simulation cache in an isolated hython worker."""
    check_houdini_version(hou)
    sample_limit = _validate_inspection_options(inspect_geometry, max_sample_frames)
    node = _require_filecache_node(hou, cache_node_path)
    parsed_range = validate_frame_range(frame_range)
    if output_pattern is None:
        normalized_pattern = validate_output_pattern(read_filecache_config(node)["file"], parsed_range["frame_count"])
    else:
        normalized_pattern = validate_output_pattern(output_pattern, parsed_range["frame_count"])

    executable = _rop_jobs._hython_executable()
    is_ui = bool(hou.isUIAvailable())
    hip_snapshot_owned = False
    hip_path: Optional[Path] = None
    if is_ui:
        hip_path, _ = _rop_jobs._validate_saved_hip(hou)
        initial, status_path = _isolated_jobs.create_job(
            {
                "job_kind": _JOB_KIND,
                "hip_path": str(hip_path),
                "hip_snapshot_owned": False,
                "cache_node_path": node.path(),
                "output_file_pattern": normalized_pattern,
                "frame_range": [parsed_range["start"], parsed_range["end"], parsed_range["step"]],
                "expected_frame_count": parsed_range["frame_count"],
                "inspect_geometry": inspect_geometry,
                "max_sample_frames": sample_limit,
            }
        )
    else:
        initial, status_path = _isolated_jobs.create_job(
            {
                "job_kind": _JOB_KIND,
                "hip_snapshot_owned": True,
                "cache_node_path": node.path(),
                "output_file_pattern": normalized_pattern,
                "frame_range": [parsed_range["start"], parsed_range["end"], parsed_range["step"]],
                "expected_frame_count": parsed_range["frame_count"],
                "inspect_geometry": inspect_geometry,
                "max_sample_frames": sample_limit,
            }
        )
        try:
            source_hip_path = str(hou.hipFile.path())
            if Path(source_hip_path).is_file():
                hip_path = _rop_jobs._save_owned_hip_snapshot(hou, status_path.parent)
            else:
                original_name = hou.hipFile.name()
                hip_path = status_path.parent / "snapshot.hip"
                try:
                    hou.hipFile.save(file_name=str(hip_path), save_to_recent_files=False)
                finally:
                    if hasattr(hou.hipFile, "setName"):
                        hou.hipFile.setName(original_name)
            hip_snapshot_owned = True
            status = _isolated_jobs._read_status(status_path)
            status["hip_path"] = str(hip_path)
            status["source_hip_path"] = source_hip_path
            _isolated_jobs.write_status(status_path, status)
        except Exception:
            shutil.rmtree(status_path.parent, ignore_errors=True)
            raise

    worker_path = Path(__file__).resolve().parent / "_simulation_worker.py"
    command = [
        str(executable),
        str(worker_path),
        str(status_path),
    ]
    child_env = dict(os.environ)
    child_env["DCC_MCP_BACKGROUND_SIM"] = "1"
    try:
        return _isolated_jobs.launch_job(initial["job_id"], command, child_env)
    except Exception:
        if hip_snapshot_owned:
            _rop_jobs._remove_owned_hip_snapshot(status_path, {"hip_snapshot_owned": True, "hip_path": str(hip_path)})
        raise


def get_simulation_job(job_id: str) -> Dict[str, Any]:
    """Read and reconcile a durable simulation cache job."""
    result = _isolated_jobs.read_job(job_id)
    if result.get("job_kind") != _JOB_KIND:
        raise ValueError("job_id does not identify a simulation cache job")
    if result.get("state") in _isolated_jobs._TERMINAL_STATES:
        status_path = _isolated_jobs._status_path(job_id)
        _rop_jobs._remove_owned_hip_snapshot(status_path, result)
    else:
        started_at = result.get("started_at")
        if isinstance(started_at, (int, float)):
            result["elapsed_secs"] = round(max(0.0, time.time() - started_at), 3)
    if result.get("worker_liveness") == "unknown":
        result["recovery_note"] = (
            "Worker liveness cannot be verified after adapter restart; "
            "poll this job_id until terminal and do not launch a duplicate simulation."
        )
    return result


def cancel_simulation_job(job_id: str) -> Dict[str, Any]:
    """Cancel a simulation cache worker when this adapter process still owns it."""
    result = get_simulation_job(job_id)
    if result.get("state") in _isolated_jobs._TERMINAL_STATES:
        result["cancel_requested"] = False
        return result
    cancelled = _isolated_jobs.cancel_job(job_id)
    if cancelled.get("state") in _isolated_jobs._TERMINAL_STATES:
        status_path = _isolated_jobs._status_path(job_id)
        _rop_jobs._remove_owned_hip_snapshot(status_path, cancelled)
    return cancelled
