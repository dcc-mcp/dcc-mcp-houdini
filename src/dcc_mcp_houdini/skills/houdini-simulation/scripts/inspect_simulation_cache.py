"""Verify simulation cache frame completeness, non-empty sizes, and geometry readability."""

from __future__ import annotations

from typing import Sequence

from dcc_mcp_core.skill import skill_entry, skill_exception, skill_success

from dcc_mcp_houdini import _simulation_jobs


def inspect_simulation_cache(
    output_file_pattern: str,
    frame_range: Sequence[float],
    inspect_geometry: bool = True,
    max_sample_frames: int = 8,
) -> dict:
    try:
        hou = None
        if inspect_geometry or _simulation_jobs.has_houdini_path_var(output_file_pattern):
            try:
                import hou as _hou  # noqa: PLC0415

                hou = _hou
            except ImportError:
                hou = None
        verification = _simulation_jobs.verify_cache_files(
            output_file_pattern,
            frame_range,
            hou=hou,
            inspect_geometry=inspect_geometry,
            max_sample_frames=max_sample_frames,
        )
        return skill_success("Inspected simulation cache", **verification)
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to inspect simulation cache")


@skill_entry
def main(**kwargs) -> dict:
    return inspect_simulation_cache(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
