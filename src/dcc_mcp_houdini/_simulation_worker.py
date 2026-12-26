"""Isolated hython worker for bounded simulation cache jobs."""

from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path

from dcc_mcp_houdini._simulation_jobs import execute_filecache_sync
from dcc_mcp_houdini._status_io import read_status, write_status


def main() -> None:
    import hou  # noqa: PLC0415

    status_path = Path(sys.argv[1])
    status = read_status(status_path)
    status.update({"state": "running", "started_at": time.time(), "worker_pid": os.getpid()})
    write_status(status_path, status)
    try:
        hou.hipFile.load(status["hip_path"], suppress_save_prompt=True, ignore_load_warnings=True)
        outcome = execute_filecache_sync(
            hou,
            status["cache_node_path"],
            status["frame_range"],
            output_pattern=status.get("output_file_pattern"),
            inspect_geometry=bool(status.get("inspect_geometry", True)),
            max_sample_frames=int(status.get("max_sample_frames", 8)),
        )
        verification = outcome["verification"]
        errors = list(outcome.get("node_errors", []))
        if not outcome["simulation_verified"]:
            if not errors:
                missing = verification.get("missing_frames", [])
                empty = verification.get("empty_frames", [])
                geo_errors = verification.get("geometry_errors", [])
                empty_geo = verification.get("empty_geometry_frames", [])
                errors.append(
                    "Simulation cache verification failed "
                    "(missing={}, empty={}, geometry_errors={}, empty_geometry={})".format(
                        len(missing), len(empty), len(geo_errors), len(empty_geo)
                    )
                )
            status.update(
                {
                    "state": "failed",
                    "finished_at": time.time(),
                    "error": "; ".join(errors),
                    "node_errors": outcome.get("node_errors", []),
                    "node_warnings": outcome.get("node_warnings", []),
                    "verification": verification,
                    "simulation_verified": False,
                    "houdini_version": outcome.get("houdini_version"),
                    "readback": outcome.get("readback"),
                }
            )
        else:
            status.update(
                {
                    "state": "completed",
                    "finished_at": time.time(),
                    "node_errors": [],
                    "node_warnings": outcome.get("node_warnings", []),
                    "verification": verification,
                    "simulation_verified": True,
                    "houdini_version": outcome.get("houdini_version"),
                    "readback": outcome.get("readback"),
                }
            )
    except Exception as exc:  # noqa: BLE001
        status.update(
            {
                "state": "failed",
                "finished_at": time.time(),
                "error": str(exc),
                "simulation_verified": False,
                "traceback": traceback.format_exc(),
            }
        )
    if "started_at" in status:
        status["elapsed_secs"] = round(status["finished_at"] - status["started_at"], 3)
    write_status(status_path, status)


if __name__ == "__main__":
    main()
