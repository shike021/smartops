from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScheduledJob:
    job_id: str
    job_type: str
    payload: dict[str, object]


def build_collection_job(job_id: str, asset_ids: list[str], template_id: str) -> ScheduledJob:
    return ScheduledJob(job_id=job_id, job_type="collection", payload={"asset_ids": asset_ids, "template_id": template_id})

