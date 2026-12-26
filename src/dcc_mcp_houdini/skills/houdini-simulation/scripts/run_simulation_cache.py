"""Trigger a bounded finite-frame simulation cache job (sync or isolated background)."""

from __future__ import annotations

from typing import Optional, Sequence

from dcc_mcp_core.skill import skill_entry, skill_exception, skill_success

from dcc_mcp_houdini import _simulation_jobs
from dcc_mcp_houdini._domain_graph import hou_missing_error


def run_simulation_cache(
    cache_node_path: str,
    frame_range: Sequence[float],
    output_file_pattern: Optional[str] = None,
    background: bool = True,
    inspect_geometry: bool = True,
    max_sample_frames: int = 8,
) -> dict:
    try:
        import hou  # noqa: PLC0415
    except ImportError:
        return hou_missing_error()
    try:
        if not isinstance(background, bool):
            raise ValueError("background must be boolean")
        if background:
            job = _simulation_jobs.launch_simulation_job(
                hou,
                cache_node_path,
                frame_range,
                output_pattern=output_file_pattern,
                inspect_geometry=inspect_geometry,
                max_sample_frames=max_sample_frames,
            )
            return skill_success(
                "Started isolated simulation cache job",
                background=True,
                **job,
                recovery={
                    "poll_tool": "houdini_simulation__get_simulation_job",
                    "cancel_tool": "houdini_simulation__cancel_simulation_job",
                    "survives_transport_disconnect": True,
                },
            )
        outcome = _simulation_jobs.execute_filecache_sync(
            hou,
            cache_node_path,
            frame_range,
            output_pattern=output_file_pattern,
            inspect_geometry=inspect_geometry,
            max_sample_frames=max_sample_frames,
        )
        return skill_success("Executed bounded simulation cache", **outcome)
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to run simulation cache")


@skill_entry
def main(**kwargs) -> dict:
    return run_simulation_cache(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
