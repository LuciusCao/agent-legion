"""Ownership and S3-operation proof adapters for isolated Docker reclaim evidence."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from scripts.e2e.docker_desktop_reclaim import CanaryEvidence, ReclaimError
from scripts.remote.seaweedfs_volume_vacuum import _LazyCanary
from server.app.storage.object_writes import put_object_create_only
from server.app.storage.seaweedfs_volume import VacuumError

_RUN_ID_LABEL = "agent-legion.reclaim.run-id"
_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")


def assert_container_ownership(
    docker_json: Callable[..., dict[str, Any]],
    container_id: str,
    container_name: str | None,
    run_token: str | None,
) -> None:
    if not _CONTAINER_ID.fullmatch(container_id):
        raise ReclaimError("Docker run did not return an exact container ID")
    details = docker_json("container", "inspect", container_id, "--format", "{{json .}}")
    config = details.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    if (
        container_name is None
        or run_token is None
        or details.get("Id") != container_id
        or details.get("Name") != f"/{container_name}"
        or not isinstance(labels, dict)
        or labels.get(_RUN_ID_LABEL) != run_token
    ):
        raise ReclaimError("SeaweedFS container ownership proof failed")


def run_post_reclaim_canary(
    *,
    reclaim_attempted: bool,
    client: Any,
    settings: Any,
    bucket: str | None,
    anchor: bytes,
) -> CanaryEvidence:
    if not reclaim_attempted or client is None or settings is None:
        raise ReclaimError("post-reclaim canary is outside the required evidence order")
    try:
        response = client.get_object(Bucket=bucket, Key="payload/anchor")
        body = response["Body"]
        try:
            content = body.read(len(anchor) + 1)
        finally:
            body.close()
        if content != anchor:
            raise ReclaimError("post-reclaim anchor content mismatch")
        proof = _CanaryClientProof(_new_canary_client(settings))
        canary = _LazyCanary(settings)
        canary._client = proof
        canary("post-reclaim")
        if proof.operations != ("put", "get", "delete"):
            raise ReclaimError("post-reclaim canary operations are incomplete")
    except (BotoCoreError, ClientError, KeyError, RuntimeError, VacuumError, ValueError):
        raise ReclaimError("independent post-reclaim S3 canary failed") from None
    return CanaryEvidence("post-reclaim", ("put", "get", "delete"))


class _CanaryClientProof:
    def __init__(self, client: Any) -> None:
        self._client = client
        self._operations: list[str] = []

    @property
    def operations(self) -> tuple[str, ...]:
        return tuple(self._operations)

    def put_object(self, **kwargs: Any) -> Any:
        response = put_object_create_only(
            self._client,
            bucket=kwargs["Bucket"],
            key=kwargs["Key"],
            payload=kwargs["Body"],
        )
        self._operations.append("put")
        return response

    def get_object(self, **kwargs: Any) -> Any:
        response = self._client.get_object(**kwargs)
        self._operations.append("get")
        return response

    def delete_object(self, **kwargs: Any) -> Any:
        response = self._client.delete_object(**kwargs)
        self._operations.append("delete")
        return response


def _new_canary_client(settings: Any) -> Any:
    import boto3

    kwargs: dict[str, Any] = {
        "region_name": settings.region,
        "config": Config(
            connect_timeout=10,
            read_timeout=30,
            retries={"max_attempts": 1},
            signature_version="s3v4",
        ),
    }
    if settings.endpoint_url:
        kwargs["endpoint_url"] = settings.endpoint_url
    if settings.access_key:
        kwargs.update(
            aws_access_key_id=settings.access_key,
            aws_secret_access_key=settings.secret_key,
        )
    return boto3.client("s3", **kwargs)
