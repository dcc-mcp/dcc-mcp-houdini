"""Cancel an owned isolated simulation cache job."""

from __future__ import annotations

from dcc_mcp_core.skill import skill_entry, skill_exception, skill_success

from dcc_mcp_houdini import _simulation_jobs


def cancel_simulation_job(job_id: str) -> dict:
    try:
        return skill_success(
            "Processed simulation cache cancellation", **_simulation_jobs.cancel_simulation_job(job_id)
        )
    except Exception as exc:  # noqa: BLE001
        return skill_exception(exc, message="Failed to cancel simulation cache job")


@skill_entry
def main(**kwargs) -> dict:
    return cancel_simulation_job(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main

    run_main(main)
