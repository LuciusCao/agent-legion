#!/usr/bin/env python3
"""Bounded, dry-run-first GC for unreachable job, staging, material and package objects.

Every invocation independently streams the bucket and probes only candidate pages through
OBJECT_REFERENCE_ROOTS. --apply additionally requires AGENT_LEGION_S3_GC_CONFIRM in the invoking
process environment (not loaded .env) to equal the configured bucket, revalidates every deletion
batch under the applicable authority lock, and never consumes an earlier JSONL report.

    uv run python scripts/gc-s3-jobs.py [--jsonl report.jsonl]
    AGENT_LEGION_S3_GC_CONFIRM='<bucket-name>' \
        uv run python scripts/gc-s3-jobs.py --apply

Counts and bytes describe S3 objects, not host disk space reclaimed. No bucket lifecycle,
retention sweeper, vacuum, compaction or filesystem maintenance is performed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))

CONFIRM_ENV = "AGENT_LEGION_S3_GC_CONFIRM"


def main() -> int:
    from dotenv import load_dotenv

    apply_confirmation = os.environ.get(CONFIRM_ENV)
    load_dotenv(Path(ROOT / ".env"), override=False)

    import boto3

    from server.app.jobs.queries import JobQueries
    from server.app.services.s3_gc_report import AtomicJsonlReport
    from server.app.services.s3_gc_runner import run_gc
    from server.app.services.s3_jobs_gc import (
        DEFAULT_GRACE_HOURS,
        DEFAULT_STAGING_GRACE_HOURS,
        ObjectEntry,
        make_db_key_existence,
    )
    from server.app.settings import load_settings
    from server.app.storage import load_s3_settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grace-hours", type=float, default=DEFAULT_GRACE_HOURS)
    parser.add_argument("--staging-grace-hours", type=float, default=DEFAULT_STAGING_GRACE_HOURS)
    parser.add_argument("--page-size", type=int, default=1000, help="LIST/probe page size, <=1000")
    parser.add_argument("--delete-batch-size", type=int, default=1000, help="delete batch, <=1000")
    parser.add_argument("--jsonl", type=Path, default=None, help="optional atomic per-key JSONL")
    parser.add_argument("--apply", action="store_true", help="delete after fresh revalidation")
    parser.add_argument("--database-url", default=None)
    args = parser.parse_args()
    if not 1 <= args.page_size <= 1000:
        parser.error("--page-size must be between 1 and 1000")
    if not 1 <= args.delete_batch_size <= 1000:
        parser.error("--delete-batch-size must be between 1 and 1000")

    settings = load_s3_settings()
    if settings is None:
        print("提示: AGENT_LEGION_S3_BUCKET 未配置，跳过 S3 孤儿对象 GC")
        return 0
    if args.apply and apply_confirmation != settings.bucket:
        print(f"拒绝 --apply：必须将 {CONFIRM_ENV} 显式设置为当前 bucket 名", file=sys.stderr)
        return 2

    kwargs: dict[str, str] = {"region_name": settings.region}
    if settings.endpoint_url:
        kwargs["endpoint_url"] = settings.endpoint_url
    if settings.access_key:
        kwargs.update(
            aws_access_key_id=settings.access_key, aws_secret_access_key=settings.secret_key
        )
    client = boto3.client("s3", **kwargs)
    app_settings = load_settings()
    job_db = JobQueries(
        args.database_url or app_settings.database_url, jobs_dir=app_settings.jobs_dir
    )

    def entry_lister(prefix: str):
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(
            Bucket=settings.bucket,
            Prefix=prefix,
            PaginationConfig={"PageSize": args.page_size},
        ):
            for obj in page.get("Contents", []):
                yield ObjectEntry(obj["Key"], obj["LastModified"], int(obj.get("Size", 0)))

    try:
        if args.jsonl is None:
            summary = run_gc(
                entry_lister,
                make_db_key_existence(job_db),
                grace_hours=args.grace_hours,
                staging_grace_hours=args.staging_grace_hours,
                apply=args.apply,
                client=client,
                bucket=settings.bucket,
                revalidate=job_db.existing_object_storage_keys,
                revalidate_tx=job_db.existing_object_storage_keys_tx,
                authority_guard=job_db.authority_delete_guard,
                page_size=args.page_size,
                delete_batch_size=args.delete_batch_size,
            )
        else:
            with AtomicJsonlReport(args.jsonl) as reporter:
                summary = run_gc(
                    entry_lister,
                    make_db_key_existence(job_db),
                    grace_hours=args.grace_hours,
                    staging_grace_hours=args.staging_grace_hours,
                    apply=args.apply,
                    client=client,
                    bucket=settings.bucket,
                    revalidate=job_db.existing_object_storage_keys,
                    revalidate_tx=job_db.existing_object_storage_keys_tx,
                    authority_guard=job_db.authority_delete_guard,
                    page_size=args.page_size,
                    delete_batch_size=args.delete_batch_size,
                    reporter=reporter,
                )
                reporter.finish(summary)
    except Exception as exc:
        print(f"S3 GC 失败: {type(exc).__name__}；未检查批次保留为后续扫描候选", file=sys.stderr)
        return 1

    _print_summary(summary)
    if args.jsonl is not None:
        print(f"JSONL: {args.jsonl}")
    print("S3 object bytes are logical estimates, not host reclaimed space.")
    return 1 if summary.error_count else 0


def _print_summary(summary) -> None:
    print(
        f"{summary.mode}: scanned {summary.scanned_objects} objects ({summary.scanned_bytes} bytes)"
    )
    for phase in ("scan", "apply"):
        for lane, reason, totals in summary.cells(phase):
            estimate = "estimated " if phase == "scan" and reason == "candidate" else ""
            print(
                f"{phase} {lane}/{reason}: {totals.objects} objects, "
                f"{estimate}{totals.size_bytes} bytes"
            )


if __name__ == "__main__":
    sys.exit(main())
