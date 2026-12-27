from typing import Literal

from pydantic import BaseModel


class NodeMemoEventResponse(BaseModel):
    event: Literal[
        "memo_cache_miss",
        "memo_cache_defer",
        "memo_cache_publication_unknown",
        "memo_cache_store_failed",
    ]
    reason: str
    execution_generation: int
    node_run_id: int | None = None
    fingerprint_version: int | None = None
    fingerprint_hash: str | None = None
    node_execution_started: bool | None = None
    worker_claim_count: int | None = None
    sandbox_start_count: int | None = None
    business_external_http_count: int | None = None
    cache_write_attempted: bool | None = None
    occurrence_count: int
    first_seen_at: str
    last_seen_at: str


class NodeMemoReuseResponse(BaseModel):
    entry_id: str
    source_job_id: str
    source_node_run_id: int
    source_execution_generation: int
    fingerprint_version: int
    fingerprint_hash: str
    node_execution_started: bool
    worker_claim_count: int
    sandbox_start_count: int
    business_external_http_count: int
