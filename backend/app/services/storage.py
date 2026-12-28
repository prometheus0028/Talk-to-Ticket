"""Opaque-ID file storage backends: local disk (dev) and S3/R2/GCS-compatible object storage (cloud)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings


class StorageSecurityError(ValueError):
    """Raised when a storage key attempts path traversal or escapes the root directory."""


class StorageBackend(Protocol):
    def save_bytes(self, *, category: str, extension: str, data: bytes) -> str: ...

    def read_bytes(self, storage_key: str) -> bytes: ...

    def delete(self, storage_key: str) -> bool: ...


def _build_opaque_key(category: str, extension: str) -> str:
    safe_category = "audio" if category == "audio" else "docs"
    safe_ext = "".join(ch for ch in extension.lower() if ch.isalnum() or ch == ".")[:12]
    if safe_ext and not safe_ext.startswith("."):
        safe_ext = f".{safe_ext}"
    return f"{safe_category}/{uuid.uuid4().hex}{safe_ext}"


def _validate_storage_key(storage_key: str) -> str:
    if not storage_key or "\\" in storage_key or storage_key.startswith("/") or ".." in storage_key.split("/"):
        raise StorageSecurityError("Invalid storage key.")
    return storage_key


class LocalFileStorage:
    """Stores uploaded documents and temporary audio under opaque UUID keys outside webroot."""

    def __init__(self, settings: Settings) -> None:
        self._root = Path(settings.storage_local_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _resolve_safe(self, storage_key: str) -> Path:
        _validate_storage_key(storage_key)
        candidate = (self._root / storage_key).resolve()
        try:
            candidate.relative_to(self._root)
        except ValueError as exc:
            raise StorageSecurityError("Storage key escaped configured root.") from exc
        return candidate

    def save_bytes(self, *, category: str, extension: str, data: bytes) -> str:
        """Persist bytes under an opaque UUID path and return relative storage key."""
        key = _build_opaque_key(category, extension)
        target = self._resolve_safe(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return key

    def read_bytes(self, storage_key: str) -> bytes:
        target = self._resolve_safe(storage_key)
        if not target.is_file():
            raise FileNotFoundError("Stored file no longer exists.")
        return target.read_bytes()

    def delete(self, storage_key: str) -> bool:
        target = self._resolve_safe(storage_key)
        if target.is_file():
            target.unlink()
            return True
        return False


class S3CompatibleStorage:
    """Private S3-compatible storage (AWS S3, Cloudflare R2, MinIO, Backblaze B2, GCS interop)."""

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self._bucket = settings.s3_bucket.strip()
        if not self._bucket:
            raise ValueError("S3_BUCKET must be configured when using S3CompatibleStorage.")
        self._prefix = settings.s3_prefix.strip().strip("/")
        if client is not None:
            self._client = client
        else:
            try:
                import boto3  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "boto3 is required when STORAGE_BACKEND=s3. Install it with: pip install boto3"
                ) from exc
            kwargs: dict[str, Any] = {"region_name": settings.s3_region or "auto"}
            if settings.s3_endpoint_url.strip():
                kwargs["endpoint_url"] = settings.s3_endpoint_url.strip()
            if settings.s3_access_key_id.strip() and settings.s3_secret_access_key.strip():
                kwargs["aws_access_key_id"] = settings.s3_access_key_id.strip()
                kwargs["aws_secret_access_key"] = settings.s3_secret_access_key.strip()
            self._client = boto3.client("s3", **kwargs)

    def _full_key(self, storage_key: str) -> str:
        safe_key = _validate_storage_key(storage_key)
        return f"{self._prefix}/{safe_key}" if self._prefix else safe_key

    def save_bytes(self, *, category: str, extension: str, data: bytes) -> str:
        key = _build_opaque_key(category, extension)
        self._client.put_object(
            Bucket=self._bucket,
            Key=self._full_key(key),
            Body=data,
            ServerSideEncryption="AES256",
        )
        return key

    def read_bytes(self, storage_key: str) -> bytes:
        resp = self._client.get_object(Bucket=self._bucket, Key=self._full_key(storage_key))
        body = resp["Body"].read()
        return bytes(body)

    def delete(self, storage_key: str) -> bool:
        self._client.delete_object(Bucket=self._bucket, Key=self._full_key(storage_key))
        return True


class AzureBlobStorage:
    """Private Azure Blob Storage backend (supports connection string or Managed Identity account URL)."""

    def __init__(self, settings: Settings, *, container_client: Any | None = None) -> None:
        self._container = settings.azure_storage_container.strip()
        if not self._container:
            raise ValueError("AZURE_STORAGE_CONTAINER must be configured when using AzureBlobStorage.")
        self._prefix = settings.azure_storage_prefix.strip().strip("/")
        if container_client is not None:
            self._container_client = container_client
        else:
            try:
                from azure.storage.blob import BlobServiceClient  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "azure-storage-blob is required when STORAGE_BACKEND=azure_blob. "
                    "Install it with: pip install azure-storage-blob"
                ) from exc
            if settings.azure_storage_connection_string.strip():
                service = BlobServiceClient.from_connection_string(
                    settings.azure_storage_connection_string.strip()
                )
            elif settings.azure_storage_account_url.strip():
                try:
                    from azure.identity import DefaultAzureCredential  # type: ignore[import-not-found]
                except ImportError as exc:
                    raise RuntimeError(
                        "azure-identity is required for Managed Identity auth with AZURE_STORAGE_ACCOUNT_URL."
                    ) from exc
                service = BlobServiceClient(
                    account_url=settings.azure_storage_account_url.strip(),
                    credential=DefaultAzureCredential(),
                )
            else:
                raise ValueError(
                    "Configure AZURE_STORAGE_CONNECTION_STRING or AZURE_STORAGE_ACCOUNT_URL."
                )
            self._container_client = service.get_container_client(self._container)

    def _full_blob_name(self, storage_key: str) -> str:
        safe_key = _validate_storage_key(storage_key)
        return f"{self._prefix}/{safe_key}" if self._prefix else safe_key

    def save_bytes(self, *, category: str, extension: str, data: bytes) -> str:
        key = _build_opaque_key(category, extension)
        blob = self._container_client.get_blob_client(self._full_blob_name(key))
        blob.upload_blob(data, overwrite=True)
        return key

    def read_bytes(self, storage_key: str) -> bytes:
        blob = self._container_client.get_blob_client(self._full_blob_name(storage_key))
        downloader = blob.download_blob()
        return bytes(downloader.readall())

    def delete(self, storage_key: str) -> bool:
        blob = self._container_client.get_blob_client(self._full_blob_name(storage_key))
        blob.delete_blob()
        return True


def get_storage_backend(settings: Settings) -> StorageBackend:
    """Factory returning the configured opaque-ID storage backend."""
    if settings.storage_backend == "s3":
        return S3CompatibleStorage(settings)
    if settings.storage_backend == "azure_blob":
        return AzureBlobStorage(settings)
    return LocalFileStorage(settings)
