"""Content-addressed materialization cache shared by the Host and the Worker.

Materials-and-runs design §6.2: a code node never fetches a material itself
(the sandbox denies network, EXEC-CODE-003); the dispatching parent
materializes it into a local cache directory that is statically allow-read
in the sandbox (MATERIAL-ACCESS-001). Both execution sides share the exact
same cache rules via this module:

- layout: ``{cache_root}/{address[:2]}/{address}`` where ``address`` is
  the material's content hash (falling back to its id) — the address
  itself is the file name, so content addressing dedups naturally and
  the original filename never shapes the cache (it stays available in
  the runtime material block for display/identity use);
- a hit is returned as-is (mtime refreshed for the LRU), unless an optional
  caller-specific ``hit_predicate`` requires fresh origin revalidation;
- a miss streams the bytes into a unique sibling temp file and atomically
  renames it into place, so concurrent materializers (processes or threads)
  never observe a partial file;
- capacity is an oldest-mtime-first eviction towards a byte budget (v1) at
  entry granularity: an entry is one single-material file or one bundle
  tree dir (evicted atomically, never partially unlinked); eviction
  failures only warn, they never block materialization.
  The entry a ``materialize_stream`` call just wrote (plus any caller-given
  pins) is pinned for that call's eviction pass, so a single over-budget
  material survives its own eviction (temporarily exceeding the budget)
  instead of being unlinked before its path is returned.

Stdlib only (``shared`` house rule): the byte source is injected as a
stream factory — the Host wraps its S3 ``ObjectStorage.open_stream``, the
Worker wraps a streaming HTTP response for the claim-time presigned URL.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import BinaryIO

MATERIALS_CACHE_DIRNAME = "materials_cache"
MATERIAL_PATH_PLACEHOLDER = "{material_path}"
MATERIAL_MANIFEST_KEY = "material_input"
MATERIAL_DOWNLOAD_KEY = "material_download"

# v1 capacity discipline: one byte budget per cache root, evicted oldest
# first; the env override keeps it deploy-time tunable on both sides.
DEFAULT_CACHE_MAX_BYTES = 50 * 1024**3
_CACHE_MAX_BYTES_ENV = "AGENT_LEGION_MATERIAL_CACHE_MAX_BYTES"

_CHUNK_BYTES = 1024 * 1024


class MaterializeError(RuntimeError):
    """Materialization failed; the message is node-facing (readable)."""


def cache_max_bytes() -> int:
    """The cache byte budget: env override or the 50 GiB default."""
    raw = os.environ.get(_CACHE_MAX_BYTES_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = -1
        if value > 0:
            return value
    return DEFAULT_CACHE_MAX_BYTES


def cache_file_path(cache_root: Path, address: str) -> Path:
    """The deterministic cache location for one addressed material."""
    address = str(address).strip()
    if not address:
        raise MaterializeError("material cache address is empty")
    return Path(cache_root) / address[:2] / address


def material_cache_address(
    material_id: str, content_hash: str, upload_generation: int | None = None
) -> str:
    """The cache address of one material (#1279 codex r6: 代次即身份落到
    缓存寻址面).

    声明了 content_hash 的行按内容寻址（hash 即内容身份，天然不变）；
    无 hash 行的地址带上传代次（``{material_id}-v2g{generation}``）：修复
    （request_material_reupload）代次 +1 后旧地址自然孤儿化——缓存是
    可淘汰的 LRU，无需显式失效，新版消费者不会再命中修复前写下的（可能
    已毒化的）字节。代次来源与消费读取的行快照同一份（Host dispatch 现读
    行 / Worker 取 claim 描述符里与 presigned URL 同行的代次），不会
    「读 A 代址取 B 代对象」。``upload_generation=None``（旧 Server 的
    claim 描述符无此字段）回落裸 material_id——#1279 前的既有形态。
    """
    if content_hash:
        return content_hash
    if upload_generation is None:
        return material_id
    return f"{material_id}-v2g{upload_generation}"


def materialize_stream(
    cache_root: Path,
    address: str,
    stream_factory: Callable[[], BinaryIO],
    *,
    expected_sha256: str = "",
    expected_size: int | None = None,
    max_bytes: int | None = None,
    pin: Iterable[Path] | None = None,
    hit_predicate: Callable[[Path], bool] | None = None,
    on_download: Callable[[str], None] | None = None,
    log: Callable[[str], None] = print,
) -> Path:
    """Return the local cache path for *address*, downloading on a miss.

    ``stream_factory`` is only called on a cache miss. The download lands in
    a unique temp file inside the target directory and is ``os.replace``d
    into place, so concurrent materializers never see partial content (the
    last rename wins; all winners hold identical bytes under content
    addressing). A declared sha256/size is verified before the rename — a
    mismatch raises ``MaterializeError`` and nothing is cached. ``on_download``,
    when supplied, observes that verified origin digest before the rename;
    legacy callers keep the default hit/download behavior.

    The post-write eviction pass pins the returned path plus anything in
    *pin*, so the file handed back to the caller always exists — even when
    it alone exceeds the byte budget (the budget is a target, not a hard
    ceiling for one material). A bundle materialization passes every member
    path (and the tree root) as *pin*, so a later member's eviction pass
    never deletes an earlier member out from under the assembly (#156).
    """
    final = cache_file_path(cache_root, address)
    if final.is_file() and (hit_predicate is None or hit_predicate(final)):
        # Refresh the LRU clock; a vanished file between the check and the
        # touch just skips the refresh.
        with contextlib.suppress(OSError):
            os.utime(final)
        return final
    final.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    written = 0
    tmp_path = final.parent / f".{final.name}.{os.getpid()}.{uuid.uuid4().hex}.part"
    try:
        stream = stream_factory()
        try:
            with tmp_path.open("wb") as handle:
                while chunk := stream.read(_CHUNK_BYTES):
                    handle.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
        finally:
            getattr(stream, "close", lambda: None)()
        if expected_size is not None and written != expected_size:
            raise MaterializeError(
                f"material download size {written} does not match the recorded size {expected_size}"
            )
        if expected_sha256 and digest.hexdigest() != expected_sha256:
            raise MaterializeError(
                "material download sha256 does not match the recorded "
                f"content hash {expected_sha256}"
            )
        if on_download is not None:
            on_download(digest.hexdigest())
        # Another materializer may have won the race while we downloaded:
        # re-check, then rename (atomic, last writer wins with same bytes).
        if not final.is_file():
            os.replace(tmp_path, final)
        else:
            tmp_path.unlink(missing_ok=True)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    budget = cache_max_bytes() if max_bytes is None else max_bytes
    pinned = {final, *(Path(p) for p in pin or ())}
    evict_to_capacity(Path(cache_root), budget, pin=pinned, log=log)
    return final


def _entry_stats(path: Path) -> tuple[float, int]:
    """(mtime, byte size) of one cache entry.

    A bundle tree dir aggregates its files: newest member mtime as the LRU
    clock (``assemble_bundle_tree`` refreshes every link on a hit), summed
    size. Hard links shared with the member file count twice — conservative
    for the budget, never a correctness issue.
    """
    if not path.is_dir():
        stat = path.stat()
        return stat.st_mtime, stat.st_size
    latest = 0.0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            with contextlib.suppress(OSError):
                stat = (Path(dirpath) / name).stat()
                latest = max(latest, stat.st_mtime)
                total += stat.st_size
    if latest == 0.0:
        with contextlib.suppress(OSError):
            latest = path.stat().st_mtime
    return latest, total


def evict_to_capacity(
    cache_root: Path,
    max_bytes: int,
    *,
    pin: Iterable[Path] | None = None,
    log: Callable[[str], None] = print,
) -> None:
    """Evict oldest-mtime cache entries until the root fits *max_bytes*.

    Entries are the direct children of the shard dirs: one single-material
    file or one bundle tree dir. A tree is evicted atomically: it is
    renamed to a trash sibling first and deleted there, so the final
    address never holds a partially-deleted tree — the "existing dir means
    complete" invariant of ``assemble_bundle_tree`` holds (#156).

    Eviction never affects correctness (the next materialization
    re-downloads/reassembles) and never blocks: any filesystem error
    downgrades to a warning. Entries in *pin* are never removed, even when
    they keep the root over budget — a single pinned over-budget material
    temporarily exceeds the budget rather than being deleted out from under
    its consumer. Other files currently served to a sandbox may still
    disappear under it — the mtime refresh on every hit keeps
    recently-used entries young, which is the v1 mitigation.
    """
    root = Path(cache_root)
    pinned = {Path(p) for p in pin or ()}
    try:
        candidates: list[Path] = []
        for shard in root.iterdir():
            if shard.is_dir():
                candidates.extend(shard.iterdir())
            else:
                candidates.append(shard)  # stray root-level file
        entries: list[tuple[float, int, Path]] = []
        total = 0
        for candidate in candidates:
            with contextlib.suppress(OSError):
                mtime, size = _entry_stats(candidate)
                entries.append((mtime, size, candidate))
                total += size
        if total <= max_bytes:
            return
        for _mtime, size, path in sorted(e for e in entries if e[2] not in pinned):
            if total <= max_bytes:
                break
            try:
                if path.is_dir():
                    # Atomicity: rename the tree aside first, so the final
                    # address never holds a partially-deleted tree (the
                    # "existing dir means complete" invariant, #156). A
                    # failed rmtree leaves a trash sibling behind, which the
                    # next eviction pass retries as an ordinary candidate.
                    trash = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.trash"
                    os.rename(path, trash)
                    shutil.rmtree(trash)
                else:
                    path.unlink()
                total -= size
            except OSError as exc:
                log(f"materials cache eviction skipped {path}: {exc}")
        # Drop the shard dirs left empty by eviction (best effort).
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            if not dirnames and not filenames and Path(dirpath) != root:
                with contextlib.suppress(OSError):
                    Path(dirpath).rmdir()
    except OSError as exc:
        log(f"materials cache eviction failed for {root}: {exc}")
