"""Durable file-storage layer for persistent document bytes.

Production (Railway) has no persistent volume, so anything written to local disk is
lost on redeploy -- an AS9100D/CMMC record-retention gap for quality documents,
carrier labels/BOLs, RFQ package files, and uploaded PO source documents. This module
provides a swappable storage backend behind one seam:

- ``LocalStorageBackend`` -- today's behavior, byte-for-byte. Write sites keep their
  legacy on-disk layouts (absolute paths under ``UPLOAD_DIR`` or repo-relative
  ``uploads/...`` paths) and the stored reference IS the filesystem path, so every
  existing DB row remains valid.
- ``S3StorageBackend`` -- boto3 against AWS S3 or any S3-compatible store (Railway
  buckets / Cloudflare R2 via ``S3_ENDPOINT_URL``). Stored reference format is
  ``s3://{bucket}/{key}``.

Reference dispatch is PER-ROW: a ref starting with ``s3://`` is served from S3,
anything else is a local path. Legacy local rows therefore stay servable even after
ops flips ``STORAGE_BACKEND=s3`` (and vice versa).

Keys for new remote writes are tenant-prefixed and never user-controlled, e.g.
``{company_id}/documents/{uuid}{ext}``. Access control stays where it is today: the
``Document`` / ``RfqPackageFile`` / ``PurchaseOrder`` rows are tenant-scoped and the
endpoints that resolve a ref enforce that scoping before any byte is served.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import uuid
from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

from app.core.config import settings

logger = logging.getLogger(__name__)

S3_REF_PREFIX = "s3://"
_STREAM_CHUNK_SIZE = 64 * 1024
_SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


def resolve_upload_dir() -> str:
    """Resolve the local upload root (single source of truth).

    Previously duplicated in ``app/api/endpoints/documents.py`` and
    ``app/services/shipping_service.py``; the env-fallback semantics are preserved:
    prefer ``UPLOAD_DIR`` (default ``/app/uploads``), fall back to a local writable
    directory (``UPLOAD_DIR_FALLBACK``, default ``./uploads``) for tests/dev.
    """
    preferred_dir = os.getenv("UPLOAD_DIR", "/app/uploads")
    try:
        os.makedirs(preferred_dir, exist_ok=True)
        return preferred_dir
    except OSError:
        fallback_dir = os.path.abspath(os.getenv("UPLOAD_DIR_FALLBACK", "./uploads"))
        os.makedirs(fallback_dir, exist_ok=True)
        return fallback_dir


def is_s3_ref(ref: Optional[str]) -> bool:
    """True when a stored reference points at object storage rather than local disk."""
    return bool(ref) and str(ref).startswith(S3_REF_PREFIX)


def sanitize_ext(filename: Optional[str]) -> str:
    """Extract a safe, lowercase extension for use inside a storage key.

    Storage keys must never be user-controlled; anything that doesn't look like a
    plain alphanumeric extension is dropped.
    """
    ext = Path(filename or "").suffix.lower()
    return ext if _SAFE_EXT_RE.match(ext) else ""


# CAD source formats (``DocumentType.CAD``). Browsers send these as ``application/octet-stream``
# or nothing at all, and ``mimetypes`` knows neither STEP spelling, so the stored type is
# pinned here rather than trusted from the client: ``model/step`` for STEP, and the
# long-standing ``image/vnd.*`` vendor types for DXF / DWG.
CAD_MIME_TYPES: Dict[str, str] = {
    ".dxf": "image/vnd.dxf",
    ".dwg": "image/vnd.dwg",
    ".step": "model/step",
    ".stp": "model/step",
}


def resolve_upload_mime_type(filename: Optional[str], client_type: Optional[str]) -> Optional[str]:
    """The ``mime_type`` to store for an uploaded document.

    A CAD extension (``.dxf`` / ``.dwg`` / ``.step`` / ``.stp``) always gets its fixed type;
    anything else keeps what the client sent, exactly as before.
    """
    return CAD_MIME_TYPES.get(sanitize_ext(filename), client_type)


def parse_s3_ref(ref: str) -> Tuple[str, str]:
    """Split ``s3://bucket/key`` into ``(bucket, key)``."""
    if not is_s3_ref(ref):
        raise ValueError(f"Not an s3 reference: {ref!r}")
    remainder = ref[len(S3_REF_PREFIX) :]
    bucket, _, key = remainder.partition("/")
    if not bucket or not key:
        raise ValueError(f"Malformed s3 reference: {ref!r}")
    return bucket, key


class StorageBackend(ABC):
    """Persistent byte storage behind stored references.

    ``save`` returns the reference to persist on the DB row; every read/delete
    operation takes that reference back.
    """

    #: True for object-store backends where ``save`` keys should be the canonical
    #: tenant-prefixed keys; False for the local backend, where write sites keep
    #: their legacy filesystem layout so behavior is byte-for-byte unchanged.
    is_remote: bool = False

    @abstractmethod
    def save(self, data: bytes, *, key: str) -> str:
        """Persist ``data`` under ``key`` and return the stored reference."""

    @abstractmethod
    def open_stream(self, ref: str) -> Iterator[bytes]:
        """Yield the stored bytes in chunks (for StreamingResponse)."""

    @abstractmethod
    def read_bytes(self, ref: str) -> bytes:
        """Return the full stored payload."""

    @abstractmethod
    def as_local_path(self, ref: str) -> Any:
        """Context manager yielding a REAL local ``Path`` for the stored bytes.

        OCR/parsing libraries (pdf2image, pytesseract, antiword, openpyxl, ezdxf)
        need an on-disk file. The local backend yields the path directly; the S3
        backend downloads to a NamedTemporaryFile and removes it afterwards.
        """

    @abstractmethod
    def delete(self, ref: str) -> None:
        """Remove the stored bytes (no-op when already gone)."""

    @abstractmethod
    def exists(self, ref: str) -> bool:
        """True when the stored bytes are retrievable."""


class LocalStorageBackend(StorageBackend):
    """Local-disk storage. The stored reference is the filesystem path itself.

    ``key`` is interpreted exactly as the legacy write sites built their paths
    (absolute under the resolved upload dir, or repo-relative ``uploads/...``), so
    enabling this layer with ``STORAGE_BACKEND=local`` is a no-op.
    """

    is_remote = False

    def save(self, data: bytes, *, key: str) -> str:
        path = Path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return key

    def open_stream(self, ref: str) -> Iterator[bytes]:
        def _iterator() -> Iterator[bytes]:
            with open(ref, "rb") as fh:
                while True:
                    chunk = fh.read(_STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk

        return _iterator()

    def read_bytes(self, ref: str) -> bytes:
        with open(ref, "rb") as fh:
            return fh.read()

    @contextmanager
    def as_local_path(self, ref: str) -> Iterator[Path]:
        yield Path(ref)

    def delete(self, ref: str) -> None:
        if os.path.exists(ref):
            os.remove(ref)

    def exists(self, ref: str) -> bool:
        return os.path.exists(ref)


class S3StorageBackend(StorageBackend):
    """S3 / S3-compatible object storage (boto3).

    Stored reference format: ``s3://{bucket}/{key}``. The bucket/credentials are
    validated eagerly so a misconfigured deployment fails fast at startup instead of
    silently dropping documents. The boto3 client is also created eagerly in
    ``__init__``: botocore Session client creation is not thread-safe, and sync
    endpoints run in Starlette's threadpool, so a lazy first-use init could race.
    (``get_s3_storage()`` itself stays lazy, so app startup without s3 is unaffected.)
    """

    is_remote = True

    def __init__(
        self,
        *,
        bucket: Optional[str] = None,
        region: Optional[str] = None,
        endpoint_url: Optional[str] = None,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
    ) -> None:
        self.bucket = bucket if bucket is not None else settings.S3_BUCKET_NAME
        self.region = region if region is not None else settings.AWS_REGION
        self.endpoint_url = endpoint_url if endpoint_url is not None else settings.S3_ENDPOINT_URL
        self.access_key_id = access_key_id if access_key_id is not None else settings.AWS_ACCESS_KEY_ID
        self.secret_access_key = secret_access_key if secret_access_key is not None else settings.AWS_SECRET_ACCESS_KEY
        self.validate_configuration()
        self._client: Any = self._create_client()

    def validate_configuration(self) -> None:
        missing = []
        if not self.bucket:
            missing.append("S3_BUCKET_NAME")
        if not self.access_key_id:
            missing.append("AWS_ACCESS_KEY_ID")
        if not self.secret_access_key:
            missing.append("AWS_SECRET_ACCESS_KEY")
        if missing:
            raise RuntimeError(
                "STORAGE_BACKEND=s3 requires object-storage credentials; missing: "
                + ", ".join(missing)
                + ". Set them in the environment (see docs/ENVIRONMENT_VARIABLES.md). "
                "For S3-compatible stores (Railway buckets, Cloudflare R2) also set S3_ENDPOINT_URL."
            )

    def _create_client(self) -> Any:
        import boto3

        return boto3.client(
            "s3",
            region_name=self.region or None,
            endpoint_url=self.endpoint_url or None,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
        )

    @property
    def client(self) -> Any:
        # Tests swap ``_client`` for an in-memory fake; keep that seam intact.
        return self._client

    def _bucket_key(self, ref: str) -> Tuple[str, str]:
        # Parse bucket from the ref itself so rows written against a previous bucket
        # name remain resolvable after a bucket rename.
        return parse_s3_ref(ref)

    def save(self, data: bytes, *, key: str) -> str:
        clean_key = key.lstrip("/")
        self.client.put_object(Bucket=self.bucket, Key=clean_key, Body=data)
        return f"{S3_REF_PREFIX}{self.bucket}/{clean_key}"

    def open_stream(self, ref: str) -> Iterator[bytes]:
        bucket, key = self._bucket_key(ref)
        body = self.client.get_object(Bucket=bucket, Key=key)["Body"]

        def _iterator() -> Iterator[bytes]:
            try:
                while True:
                    chunk = body.read(_STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk
            finally:
                body.close()

        return _iterator()

    def read_bytes(self, ref: str) -> bytes:
        bucket, key = self._bucket_key(ref)
        body = self.client.get_object(Bucket=bucket, Key=key)["Body"]
        try:
            return body.read()
        finally:
            body.close()

    @contextmanager
    def as_local_path(self, ref: str) -> Iterator[Path]:
        _, key = self._bucket_key(ref)
        suffix = sanitize_ext(key)
        tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
        try:
            tmp.write(self.read_bytes(ref))
            tmp.flush()
            tmp.close()
            yield Path(tmp.name)
        finally:
            tmp.close()
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    def delete(self, ref: str) -> None:
        bucket, key = self._bucket_key(ref)
        self.client.delete_object(Bucket=bucket, Key=key)

    def exists(self, ref: str) -> bool:
        from botocore.exceptions import ClientError

        bucket, key = self._bucket_key(ref)
        try:
            self.client.head_object(Bucket=bucket, Key=key)
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                return False
            raise


# ---------------------------------------------------------------------------
# Accessors. Module-level singletons, overridable for tests.
# ---------------------------------------------------------------------------

_local_backend: Optional[LocalStorageBackend] = None
_s3_backend: Optional[S3StorageBackend] = None
_override_backend: Optional[StorageBackend] = None


def get_local_storage() -> LocalStorageBackend:
    global _local_backend
    if _local_backend is None:
        _local_backend = LocalStorageBackend()
    return _local_backend


def get_s3_storage() -> S3StorageBackend:
    global _s3_backend
    if _s3_backend is None:
        _s3_backend = S3StorageBackend()
    return _s3_backend


def get_storage() -> StorageBackend:
    """The configured backend for NEW writes (``STORAGE_BACKEND``: local|s3)."""
    if _override_backend is not None:
        return _override_backend
    backend_name = (settings.STORAGE_BACKEND or "local").lower()
    if backend_name == "s3":
        return get_s3_storage()
    if backend_name != "local":
        raise RuntimeError(f"Unsupported STORAGE_BACKEND {backend_name!r}; expected 'local' or 's3'.")
    return get_local_storage()


def override_storage(backend: Optional[StorageBackend]) -> None:
    """Inject a backend (tests). Pass ``None`` to restore configured behavior."""
    global _override_backend
    _override_backend = backend


def reset_storage() -> None:
    """Drop cached backends so changed settings/env are picked up (tests)."""
    global _local_backend, _s3_backend, _override_backend
    _local_backend = None
    _s3_backend = None
    _override_backend = None


def backend_for_ref(ref: str) -> StorageBackend:
    """Per-row dispatch: ``s3://`` refs go to S3, anything else is a local path.

    Legacy local rows therefore remain servable when ``STORAGE_BACKEND=s3``, and s3
    rows remain servable if ops flips back to local.
    """
    remote_ref = is_s3_ref(ref)
    if _override_backend is not None and _override_backend.is_remote == remote_ref:
        return _override_backend
    if remote_ref:
        return get_s3_storage()
    return get_local_storage()


def open_ref_stream(ref: str) -> Iterator[bytes]:
    return backend_for_ref(ref).open_stream(ref)


def read_ref_bytes(ref: str) -> bytes:
    return backend_for_ref(ref).read_bytes(ref)


def ref_as_local_path(ref: str) -> Any:
    """Context manager yielding a real local ``Path`` for any stored ref."""
    return backend_for_ref(ref).as_local_path(ref)


def delete_ref(ref: str) -> None:
    backend_for_ref(ref).delete(ref)


def ref_exists(ref: str) -> bool:
    return backend_for_ref(ref).exists(ref)


def new_object_name(filename: Optional[str]) -> str:
    """A unique, never-user-controlled object name preserving a sanitized extension."""
    return f"{uuid.uuid4()}{sanitize_ext(filename)}"


# ---------------------------------------------------------------------------
# Configuration summary for health output. Pure read of settings and the local
# filesystem: it builds no backend, makes no network call and creates no directory.
# ---------------------------------------------------------------------------

DEFAULT_UPLOAD_DIR = "/app/uploads"

STORAGE_WARNING_EPHEMERAL = (
    "Documents are stored on local disk with no mounted volume found. Files uploaded to this "
    "service are lost on the next redeploy. Set STORAGE_BACKEND=s3 on the API and the worker."
)
STORAGE_WARNING_UNKNOWN = (
    "Documents are stored on local disk and the mount state could not be read. Confirm a "
    "persistent volume is attached, or set STORAGE_BACKEND=s3 on the API and the worker."
)


#: Reported as ``endpoint_host`` when ``S3_ENDPOINT_URL`` is set but yields no hostname
#: (no scheme, or malformed), so a custom endpoint never reads as the AWS default.
UNPARSEABLE_ENDPOINT_HOST = "(unparseable endpoint)"


def _endpoint_hostname(endpoint_url: Optional[str]) -> Optional[str]:
    """Hostname only: ``urlparse().hostname`` drops scheme, userinfo, port, path and query.

    ``None`` only when no endpoint is configured (the AWS default); a configured URL
    with no parseable hostname is ``UNPARSEABLE_ENDPOINT_HOST``, never ``None``.
    """
    if not endpoint_url:
        return None
    try:
        from urllib.parse import urlparse

        return urlparse(endpoint_url).hostname or UNPARSEABLE_ENDPOINT_HOST
    except ValueError:
        return UNPARSEABLE_ENDPOINT_HOST


def _path_on_mounted_volume(path: str) -> Optional[bool]:
    """True when ``path`` or an ancestor other than ``/`` is a mount point.

    Starts from the nearest EXISTING ancestor, since the configured directory may not
    have been created yet. ``None`` when the filesystem cannot be read.
    """
    try:
        current = os.path.realpath(path)
        while current and not os.path.exists(current):
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        root = os.path.abspath(os.sep)
        while current and current != root:
            if os.path.ismount(current):
                return True
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return False
    except OSError:
        return None


def describe_storage_configuration(*, include_location: bool = True) -> Dict[str, Any]:
    """Which document-storage backend new writes use, and where it points -- no secrets.

    Returns a dict shaped as ``app.schemas.storage.StorageStatus``. Reads
    ``settings.STORAGE_BACKEND`` (not ``get_storage()``) so it never instantiates the
    S3 client, and never reports credentials, a full endpoint URL or a filesystem path.

    ``include_location=False`` nulls ``bucket`` / ``endpoint_host`` / ``region``: the
    unauthenticated ``/health/detailed`` passes it, so the document store's address is
    served only on the authenticated ``/api/v1/setup/health``.

    For local storage it describes the directory writes actually use: an unset
    ``UPLOAD_DIR`` is ``/app/uploads``, while a SET-but-empty one makes
    ``resolve_upload_dir`` fall back to ``UPLOAD_DIR_FALLBACK``, so that is what is
    checked. It does not repeat the fallback taken when the preferred directory cannot
    be created (that needs ``makedirs``, and this is a pure read).
    """
    backend = (settings.STORAGE_BACKEND or "local").lower()
    if backend == "s3":
        return {
            "backend": "s3",
            "durability": "durable",
            "bucket": (settings.S3_BUCKET_NAME or None) if include_location else None,
            "endpoint_host": _endpoint_hostname(settings.S3_ENDPOINT_URL) if include_location else None,
            "region": (settings.AWS_REGION or None) if include_location else None,
            "upload_dir_configured": None,
            "upload_dir_exists": None,
            "upload_dir_on_mounted_volume": None,
            "warning": None,
        }

    configured = os.getenv("UPLOAD_DIR")
    if configured is None:
        upload_dir = DEFAULT_UPLOAD_DIR
    elif configured:
        upload_dir = configured
    else:
        # Set but empty: makedirs("") fails in resolve_upload_dir, so writes go to the fallback.
        upload_dir = os.path.abspath(os.getenv("UPLOAD_DIR_FALLBACK", "./uploads"))
    try:
        exists: Optional[bool] = os.path.isdir(upload_dir)
    except OSError:
        exists = None
    mounted = _path_on_mounted_volume(upload_dir)
    durability: str
    warning: Optional[str]
    if mounted is True:
        durability, warning = "volume", None
    elif mounted is False:
        durability, warning = "ephemeral", STORAGE_WARNING_EPHEMERAL
    else:
        durability, warning = "unknown", STORAGE_WARNING_UNKNOWN
    return {
        "backend": "local",
        "durability": durability,
        "bucket": None,
        "endpoint_host": None,
        "region": None,
        "upload_dir_configured": bool(configured),
        "upload_dir_exists": exists,
        "upload_dir_on_mounted_volume": mounted,
        "warning": warning,
    }
