#!/usr/bin/env python3
"""Run the read-only native host sampler; never invokes Docker or maintenance commands."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from server.app.storage.host_metrics import collect_host_sample, write_host_sample

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(
            os.environ.get("AGENT_LEGION_HOST_STORAGE_SAMPLE_FILE", "")
            or "data/host-metrics/sample.json"
        ),
    )
    parser.add_argument(
        "--docker-disk-image",
        type=Path,
        default=os.environ.get("AGENT_LEGION_DOCKER_DESKTOP_DISK_IMAGE") or None,
    )
    parser.add_argument("--interval-seconds", type=float, default=30.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    if args.interval_seconds <= 0:
        parser.error("--interval-seconds must be positive")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    while True:
        sample = collect_host_sample(disk_image=args.docker_disk_image)
        try:
            write_host_sample(args.output, sample)
        except OSError as exc:
            logger.error("host storage sample write failed (%s)", type(exc).__name__)
            if args.once:
                return 1
        if args.once:
            print(json.dumps(sample.to_dict(), sort_keys=True))
            return 0 if sample.collector_up or sample.profile == "unsupported" else 1
        if not sample.collector_up and sample.profile != "unsupported":
            logger.warning("host storage collector is degraded")
        try:
            time.sleep(args.interval_seconds)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
