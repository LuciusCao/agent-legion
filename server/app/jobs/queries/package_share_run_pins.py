"""Run-time package-share authorization pins and exact replay guards (#1664).

Authorization freeze matrix: exact target material/bundle identities only,
canonicalized with the run item resolver. Generic submission candidates are inputs
to check, not resolved dependencies: every canonical candidate enters transactional
accept even when the advisory prequery freeze is empty. Accept resolves them under
the Share input/target locks. No Share history yields an empty freeze and preserves
legacy namespace and duplicate handling; revoked-only history fails closed; active
Shares yield their current complete freeze, digest, run id, and combined namespace.
For one input, any active ready Share is sufficient (OR); every package-dependent
input in a run needs one (AND). Chunks recheck only that frozen set, so a later
Share cannot rescue an old acceptance. Expansion keeps its active-manifest prequery
and passes complete candidates through both the run-id probe and accept.
Independent replay jobs inherit the complete run freeze without package-membership
requirements; malformed or cross-run inputs still fail closed.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from typing import Any

from server.app.db.rowmap import parse_object
from server.app.jobs.queries.connection import ConnectionQueriesMixin
from server.app.jobs.queries.run_healing import deterministic_run_id

PACKAGE_SHARE_PINS_KEY = "package_shares"
JOB_NAMESPACE_KEY = "job_namespace_hash"
PACKAGE_SHARE_FREEZE_FORMAT = "agent-legion-package-share-pins-v1"


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def normalize_package_inputs(inputs: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    unique = {
        (str(item["type"]), str(item["id"]))
        for item in inputs
        if str(item.get("type") or "") in {"material", "bundle"} and str(item.get("id") or "")
    }
    return [{"type": kind, "id": value} for kind, value in sorted(unique)]


def package_share_pins_hash(freeze: Mapping[str, Any]) -> str:
    grouped: dict[tuple[str, str], set[tuple[str, int]]] = {}
    for item in freeze.get("inputs", []):
        kind, value = str(item["type"]), str(item["id"])
        pins = grouped.setdefault((kind, value), set())
        pins.update(
            (str(pin["share_id"]), int(pin["target_generation"])) for pin in item.get("pins", [])
        )
    inputs = [
        {
            "type": kind,
            "id": value,
            "pins": [
                {"share_id": share_id, "target_generation": generation}
                for share_id, generation in sorted(grouped[(kind, value)])
            ],
        }
        for kind, value in sorted(grouped)
        if grouped[(kind, value)]
    ]
    if not inputs:
        return ""
    canonical = {"format": PACKAGE_SHARE_FREEZE_FORMAT, "inputs": inputs}
    return hashlib.sha256(_canonical(canonical).encode("utf-8")).hexdigest()


def make_package_share_freeze(inputs: list[dict[str, Any]]) -> dict[str, Any]:
    normalized = normalize_package_inputs(inputs)
    by_input = {(item["type"], item["id"]): item for item in inputs}
    freeze_inputs = []
    for item in normalized:
        source = by_input[(item["type"], item["id"])]
        pins = sorted(
            {
                (str(pin["share_id"]), int(pin["target_generation"]))
                for pin in source.get("pins", [])
            }
        )
        if not pins:
            continue
        freeze_inputs.append(
            {
                **item,
                "pins": [
                    {"share_id": share_id, "target_generation": generation}
                    for share_id, generation in pins
                ],
            }
        )
    freeze = {"format": PACKAGE_SHARE_FREEZE_FORMAT, "inputs": freeze_inputs}
    freeze["pins_hash"] = package_share_pins_hash(freeze)
    return freeze


def package_share_freeze_from_run(run: Mapping[str, Any]) -> dict[str, Any]:
    pins = parse_object(run.get("frozen_pins_json"))
    freeze = pins.get(PACKAGE_SHARE_PINS_KEY)
    return dict(freeze) if isinstance(freeze, Mapping) else make_package_share_freeze([])


def digest_with_execution_pins(
    digest_payload: Mapping[str, Any], run: Mapping[str, Any]
) -> dict[str, Any]:
    digest = dict(digest_payload)
    pins = parse_object(run.get("frozen_pins_json"))
    shared = pins.get("shared_resources")
    shared_hash = str(shared.get("pins_hash") or "") if isinstance(shared, Mapping) else ""
    if shared_hash:
        digest["shared_resource_pins"] = shared_hash
    package_hash = str(package_share_freeze_from_run(run)["pins_hash"])
    if package_hash:
        digest["package_share_pins"] = package_hash
    return digest


def execution_job_namespace(shared_resource_hash: str = "", package_share_hash: str = "") -> str:
    if not package_share_hash:
        return shared_resource_hash
    raw = _canonical(["execution-inputs-v1", shared_resource_hash, package_share_hash])
    return "package-share-v1_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _lock_input_namespaces_tx(conn: Any, workspace_id: str, inputs: list[dict[str, str]]) -> None:
    keys = [f"{workspace_id}:{item['type']}:{item['id']}" for item in inputs]
    conn.execute(
        """
        select pg_advisory_xact_lock(hashtext('package-share-input:' || t.key))
        from unnest(%s::text[]) as t(key)
        order by hashtext('package-share-input:' || t.key), t.key
        """,
        (keys,),
    ).fetchall()


def _lock_targets_tx(conn: Any, target_ids: Iterable[str], *, for_update: bool) -> None:
    ids = sorted(set(target_ids))
    if not ids:
        return
    lock = "for update" if for_update else "for share"
    conn.execute(
        f"select id from package_share_targets where id=any(%s) order by id {lock}",
        (ids,),
    ).fetchall()


def _candidate_rows_tx(
    conn: Any, workspace_id: str, inputs: list[dict[str, str]]
) -> list[dict[str, Any]]:
    if not inputs:
        return []
    rows = conn.execute(
        """
        with requested(type, id) as (
          select * from unnest(%s::text[], %s::text[])
        )
        select distinct r.type, r.id, s.id as share_id, s.target_id,
          s.target_generation, t.status as target_status, t.generation as current_generation
        from requested r
        join package_share_items i on (
          (r.type='material' and i.target_material_id=r.id)
          or (r.type='bundle' and i.target_bundle_id=r.id)
        )
        join package_shares s on s.id=i.share_id and s.generation=i.generation
          and s.target_workspace_id=%s and s.status='ready'
          and i.status in ('ready', 'reused')
        join package_share_targets t on t.id=s.target_id
        order by r.type, r.id, s.id
        """,
        (
            [item["type"] for item in inputs],
            [item["id"] for item in inputs],
            workspace_id,
        ),
    ).fetchall()
    return [dict(row) for row in rows]


def resolve_current_package_share_pins_tx(
    conn: Any, workspace_id: str, inputs: Iterable[Mapping[str, Any]], *, lock: bool = True
) -> dict[str, Any]:
    """Resolve every exact input's full active set at one lock boundary."""
    normalized = normalize_package_inputs(inputs)
    if not normalized:
        return make_package_share_freeze([])
    if lock:
        _lock_input_namespaces_tx(conn, workspace_id, normalized)
    rows = _candidate_rows_tx(conn, workspace_id, normalized)
    if lock:
        _lock_targets_tx(conn, (str(row["target_id"]) for row in rows), for_update=False)
        rows = _candidate_rows_tx(conn, workspace_id, normalized)
    grouped: dict[tuple[str, str], dict[str, Any]] = {
        (item["type"], item["id"]): {**item, "pins": []} for item in normalized
    }
    for row in rows:
        if str(row["target_status"]) == "active" and int(row["current_generation"]) == int(
            row["target_generation"]
        ):
            grouped[(str(row["type"]), str(row["id"]))]["pins"].append(
                {
                    "share_id": str(row["share_id"]),
                    "target_generation": int(row["target_generation"]),
                }
            )
    resolved = [grouped[(item["type"], item["id"])] for item in normalized]
    candidate_keys = {(str(row["type"]), str(row["id"])) for row in rows}
    missing = [
        item
        for item in resolved
        if (item["type"], item["id"]) in candidate_keys and not item["pins"]
    ]
    if missing:
        raise ValueError("Package share authorization is revoked or unavailable for new runs")
    return make_package_share_freeze(resolved)


def recheck_frozen_package_share_pins_tx(
    conn: Any,
    run: Mapping[str, Any],
    inputs: Iterable[Mapping[str, Any]],
    *,
    job_namespace: str,
) -> None:
    """Recheck only the accept-time pins immediately before one job chunk."""
    freeze = package_share_freeze_from_run(run)
    if not freeze["inputs"]:
        return
    pins = parse_object(run.get("frozen_pins_json"))
    if str(pins.get(JOB_NAMESPACE_KEY) or "") != job_namespace:
        raise ValueError("Package share job namespace does not match its frozen authorization")
    input_keys = {(item["type"], item["id"]) for item in normalize_package_inputs(inputs)}
    relevant = [
        item for item in freeze["inputs"] if (str(item["type"]), str(item["id"])) in input_keys
    ]
    if not relevant:
        return
    requested = [
        (str(item["type"]), str(item["id"]), str(pin["share_id"]), int(pin["target_generation"]))
        for item in relevant
        for pin in item["pins"]
    ]
    params = [list(column) for column in zip(*requested, strict=True)]
    rows = conn.execute(
        """
        with requested(type, id, share_id, target_generation) as (
          select * from unnest(%s::text[], %s::text[], %s::text[], %s::bigint[])
        )
        select r.type, r.id, r.share_id, r.target_generation, s.target_id
        from requested r
        left join package_shares s on s.id=r.share_id
          and s.target_generation=r.target_generation
        """,
        params,
    ).fetchall()
    if any(row["target_id"] is None for row in rows):
        raise ValueError("Frozen package share identity no longer exists")
    _lock_targets_tx(conn, (str(row["target_id"]) for row in rows), for_update=False)
    active = conn.execute(
        """
        with requested(type, id, share_id, target_generation) as (
          select * from unnest(%s::text[], %s::text[], %s::text[], %s::bigint[])
        )
        select distinct r.type, r.id, r.share_id, r.target_generation
        from requested r
        join package_shares s on s.id=r.share_id
          and s.target_generation=r.target_generation and s.status='ready'
        join package_share_targets t on t.id=s.target_id
          and t.status='active' and t.generation=s.target_generation
        """,
        params,
    ).fetchall()
    allowed = {
        (str(row["type"]), str(row["id"]), str(row["share_id"]), int(row["target_generation"]))
        for row in active
    }
    for item in relevant:
        if not any(
            (
                str(item["type"]),
                str(item["id"]),
                str(pin["share_id"]),
                int(pin["target_generation"]),
            )
            in allowed
            for pin in item["pins"]
        ):
            raise ValueError("Frozen package share authorization was revoked before job insertion")


def validate_replay_package_inputs_tx(
    conn: Any,
    run: Mapping[str, Any],
    documents: Iterable[Mapping[str, Any]],
) -> None:
    """A replay inherits the original run and exact original input, never live grants."""
    freeze = package_share_freeze_from_run(run)
    if not freeze["inputs"]:
        return
    pins = parse_object(run.get("frozen_pins_json"))
    replay = pins.get("quality_replay")
    source_job_id = str(replay.get("source_job_id") or "") if isinstance(replay, Mapping) else ""
    original = conn.execute(
        """
        select j.input_json, r.frozen_pins_json from jobs j
        join runs r on r.id=j.run_id and r.workspace_id=j.workspace_id
        where j.id=%s and j.workspace_id=%s
        """,
        (source_job_id, str(run["workspace_id"])),
    ).fetchone()
    if original is None:
        raise ValueError("Quality replay source job does not match its frozen package share")
    original_document = parse_object(original["input_json"])
    submitted = list(documents)
    if len(submitted) != 1 or _canonical(submitted[0]) != _canonical(original_document):
        raise ValueError("Quality replay input differs from the original frozen input")
    original_freeze = package_share_freeze_from_run(original)
    if _canonical(original_freeze) != _canonical(freeze):
        raise ValueError("Quality replay package share freeze differs from the original run")
    _validate_replay_source_input(original_document)


def guard_package_share_chunk_tx(
    conn: Any,
    run_id: str,
    workspace_id: str,
    chunk: list[tuple[Any, ...]],
    job_refs: dict[str, tuple[str, str]],
    *,
    job_namespace: str,
) -> None:
    run = conn.execute(
        "select * from runs where id=%s and workspace_id=%s", (run_id, workspace_id)
    ).fetchone()
    if run is None:
        return
    chunk_ids = [str(row[0]) for row in chunk]
    documents = [json.loads(str(row[12] or "{}")) for row in chunk]
    references = [
        {"type": job_refs[job_id][0], "id": job_refs[job_id][1]}
        for job_id in chunk_ids
        if job_id in job_refs
    ]
    pins = parse_object(run.get("frozen_pins_json"))
    if "quality_replay" in pins:
        validate_replay_package_inputs_tx(conn, run, documents)
    else:
        recheck_frozen_package_share_pins_tx(conn, run, references, job_namespace=job_namespace)


def share_input_identities(plan: Any) -> list[dict[str, str]]:
    inputs: list[dict[str, str]] = []
    for item in plan.items:
        if str(item.get("target_material_id") or ""):
            inputs.append({"type": "material", "id": str(item["target_material_id"])})
        if str(item.get("target_bundle_id") or ""):
            inputs.append({"type": "bundle", "id": str(item["target_bundle_id"])})
    return normalize_package_inputs(inputs)


def lock_share_inputs_tx(conn: Any, plan: Any) -> None:
    _lock_input_namespaces_tx(
        conn, str(plan.share["target_workspace_id"]), share_input_identities(plan)
    )


class PackageShareRunQueriesMixin(ConnectionQueriesMixin):
    def current_package_share_pins(
        self, workspace_id: str, inputs: Iterable[Mapping[str, Any]]
    ) -> dict[str, Any]:
        with self._connect_read() as conn:
            return resolve_current_package_share_pins_tx(conn, workspace_id, inputs, lock=False)


def insert_share_provenances_tx(conn: Any, plan: Any, material_ids: dict[str, str | None]) -> None:
    rows = []
    for item in plan.items:
        manifest = item["item_kind"] == "manifest"
        details = {
            "share_id": plan.share["id"],
            "generation": plan.share["generation"],
            "created_by": plan.share["created_by"],
            "source_package_id": plan.share["source_package_id"],
            "package_manifest_hash": plan.share["package_manifest_hash"],
            "source_job_id": item.get("source_job_id", ""),
            "workflow_revision_id": item.get("source_workflow_revision_id", ""),
            "node_key": item.get("source_node_key", ""),
            "artifact_name": item.get("source_artifact_name", ""),
            "artifact_version": item.get("source_artifact_version", ""),
            "entry_path": item.get("source_entry_path", ""),
            "target_bundle_id": item.get("target_bundle_id", ""),
        }
        rows.append(
            (
                f"package-share:{item['id']}",
                material_ids[item["target_content_hash"]],
                plan.share["target_workspace_id"],
                "package_share_manifest" if manifest else "release_package_item",
                plan.share["source_workspace_id"],
                plan.share["id"] if manifest else item["source_package_item_id"],
                str(plan.share["generation"]) if manifest else item["source_artifact_version"],
                item["source_content_hash"],
                plan.share["id"],
                json.dumps(details, ensure_ascii=False, sort_keys=True),
            )
        )
    conn.executemany(
        """
        insert into material_provenances(
          id, material_id, workspace_id, source_kind, source_workspace_id,
          source_id, source_version, source_hash, operation_id, provenance_json
        ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict do nothing
        """,
        rows,
    )


def prepare_execution_run_accept_tx(
    conn: Any,
    workspace_id: str,
    digest_payload: Mapping[str, Any],
    frozen_pins: Mapping[str, Any],
    shared_freeze: Mapping[str, Any],
    package_inputs: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    package_freeze = resolve_current_package_share_pins_tx(conn, workspace_id, package_inputs)
    package_hash = str(package_freeze["pins_hash"])
    shared_hash = str(shared_freeze.get("pins_hash") or "")
    job_namespace = execution_job_namespace(shared_hash, package_hash)
    digest = dict(digest_payload)
    if shared_hash:
        digest["shared_resource_pins"] = shared_hash
    if package_hash:
        digest["package_share_pins"] = package_hash
    pins = dict(frozen_pins)
    if shared_hash:
        pins["shared_resources"] = dict(shared_freeze)
    if package_hash:
        pins[PACKAGE_SHARE_PINS_KEY] = package_freeze
    if job_namespace:
        pins[JOB_NAMESPACE_KEY] = job_namespace
    return digest, pins


def _validate_replay_source_input(original_input: Any) -> None:
    if not isinstance(original_input, Mapping):
        raise ValueError("Quality replay source input has an invalid shape")
    kind = str(original_input.get("type") or "")
    if kind == "ref":
        if not str(original_input.get("external_id") or ""):
            raise ValueError("Quality replay source input is missing its external id")
        return
    if kind not in {"material", "bundle"} or not str(original_input.get(f"{kind}_id") or ""):
        raise ValueError("Quality replay source input has an unsupported or missing identity")


def inherit_package_replay_freeze(
    inherited: dict[str, Any], original: Mapping[str, Any]
) -> dict[str, Any]:
    package_freeze = package_share_freeze_from_run(original)
    supplied = inherited.get(PACKAGE_SHARE_PINS_KEY)
    if supplied is not None and json.dumps(supplied, sort_keys=True) != json.dumps(
        package_freeze, sort_keys=True
    ):
        raise ValueError("Quality replay package share freeze differs from the original run")
    if package_freeze["inputs"]:
        original_input = json.loads(str(original["input_json"] or "{}"))
        _validate_replay_source_input(original_input)
        inherited[PACKAGE_SHARE_PINS_KEY] = package_freeze
    elif supplied is not None:
        raise ValueError("Quality replay cannot invent a package share freeze")
    return inherited


def execution_pin_fields(run: Mapping[str, Any], job_namespace: str) -> dict[str, str]:
    pins = parse_object(run.get("frozen_pins_json"))
    shared = pins.get("shared_resources")
    fields = {
        "resource_pins_hash": (
            str(shared.get("pins_hash") or "") if isinstance(shared, Mapping) else ""
        )
    }
    if job_namespace:
        fields["job_namespace_hash"] = job_namespace
    return fields


def accepted_expansion_run_id(
    conn: Any,
    workspace_id: str,
    workflow_key: str,
    source_kind: str,
    digest_payload: Mapping[str, Any],
    shared_freeze: Mapping[str, Any],
    package_inputs: Iterable[Mapping[str, Any]],
) -> str:
    package_freeze = resolve_current_package_share_pins_tx(
        conn, workspace_id, package_inputs, lock=False
    )
    digest = digest_with_execution_pins(
        digest_payload,
        {
            "frozen_pins_json": json.dumps(
                {"shared_resources": shared_freeze, "package_shares": package_freeze}
            )
        },
    )
    return deterministic_run_id(workspace_id, workflow_key, source_kind, digest)
