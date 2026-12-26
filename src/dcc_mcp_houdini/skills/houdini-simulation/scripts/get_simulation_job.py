"""Query a durable isolated simulation cache job."""

from __future__ import annotations

from dcc_mcp_core.skill import skill_entry, skill_exception, skill_success

from dcc_mcp_houdini import _simulation_jobs


def get_simulation_job(job_id: str) -> dict:
    try:
        return skill_success("Read simulation cache job", **_simulation_jobs.get_simulation_job(job_id))
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to read simulation cache job")


@skill_entry
def main(**kwargs) -> dict:
    return get_simulation_job(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
