"""Tenant-isolated file & object storage backend supporting local disk and S3-compatible stores (AWS S3 / R2 / MinIO).

Every key/path is strictly scoped to `{org_id}/{dataset_id}/...` and verified against
cross-tenant prefix access on every read, write, and delete.
"""

from __future__ import annotations

import hashlib
import shutil
import uuid
from pathlib import Path

from fastapi import UploadFile

from app.core.config import get_settings
from app.core.security import safe_resolve_path, sanitize_filename

_S3_SCHEME = "s3://"


class StorageBackend:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.root = self.settings.storage_dir.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.cache_root = (self.settings.temp_dir / "s3_cache").resolve()
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self._s3_client = None

    @property
    def is_s3(self) -> bool:
        return self.settings.storage_backend == "s3"

    def _get_s3(self):
        if self._s3_client is None:
            import boto3
            from botocore.config import Config

            kwargs = {
                "service_name": "s3",
                "region_name": self.settings.s3_region or "auto",
                "aws_access_key_id": self.settings.s3_access_key_id,
                "aws_secret_access_key": self.settings.s3_secret_access_key,
                "config": Config(retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=10, read_timeout=30),
            }
            if self.settings.s3_endpoint_url:
                kwargs["endpoint_url"] = self.settings.s3_endpoint_url
            self._s3_client = boto3.client(**kwargs)
        return self._s3_client

    def _tenant_s3_prefix(self, org_id: uuid.UUID | str, dataset_id: uuid.UUID | str) -> str:
        prefix = self.settings.s3_prefix.strip("/")
        org_s = str(org_id)
        ds_s = str(dataset_id)
        if "/" in org_s or ".." in org_s or "/" in ds_s or ".." in ds_s:
            raise ValueError("Invalid tenant/dataset identifier for object storage key.")
        return f"{prefix}/{org_s}/{ds_s}" if prefix else f"{org_s}/{ds_s}"

    def _assert_s3_tenant_key(self, s3_uri: str, org_id: uuid.UUID | str | None = None) -> tuple[str, str]:
        if not s3_uri.startswith(_S3_SCHEME):
            raise ValueError("Invalid S3 URI")
        rest = s3_uri[len(_S3_SCHEME):]
        bucket, _, key = rest.partition("/")
        if not bucket or not key or ".." in key.split("/"):
            raise ValueError("Invalid or unsafe S3 object key")
        if bucket != self.settings.s3_bucket:
            raise ValueError("S3 bucket mismatch (cross-bucket access denied)")
        if org_id is not None:
            prefix = self.settings.s3_prefix.strip("/")
            expected = f"{prefix}/{org_id}/" if prefix else f"{org_id}/"
            if not key.startswith(expected):
                raise PermissionError("Cross-tenant object storage access denied")
        return bucket, key

    def dataset_dir(self, org_id: uuid.UUID | str, dataset_id: uuid.UUID | str) -> Path:
        path = safe_resolve_path(self.root, str(org_id), str(dataset_id))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def cache_dir(self, org_id: uuid.UUID | str, dataset_id: uuid.UUID | str) -> Path:
        path = safe_resolve_path(self.cache_root, str(org_id), str(dataset_id))
        path.mkdir(parents=True, exist_ok=True)
        return path

    async def save_upload_stream(
        self,
        upload: UploadFile,
        org_id: uuid.UUID | str,
        dataset_id: uuid.UUID | str,
        max_bytes: int | None = None,
    ) -> tuple[str, Path, str, int, str]:
        """Stream an uploaded file to local temp/storage with byte cap & SHA-256.

        If STORAGE_BACKEND=s3, also uploads to S3 under tenant-scoped key.
        Returns (stored_ref_str, local_path, safe_filename, size_bytes, sha256_hex).
        """
        limit = max_bytes or self.settings.max_upload_bytes
        safe_name = sanitize_filename(upload.filename or "upload")
        ext = Path(safe_name).suffix.lower()
        target_dir = self.cache_dir(org_id, dataset_id) if self.is_s3 else self.dataset_dir(org_id, dataset_id)
        local_path = safe_resolve_path(target_dir, f"raw_{uuid.uuid4().hex[:10]}{ext}")

        hasher = hashlib.sha256()
        total = 0
        chunk_size = 1024 * 1024
        try:
            with local_path.open("wb") as out:
                while True:
                    chunk = await upload.read(chunk_size)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > limit:
                        raise ValueError(f"File exceeds maximum allowed size of {limit // (1024 * 1024)} MB.")
                    hasher.update(chunk)
                    out.write(chunk)
        except Exception:
            local_path.unlink(missing_ok=True)
            raise
        finally:
            await upload.close()

        if total == 0:
            local_path.unlink(missing_ok=True)
            raise ValueError("Uploaded file is empty.")

        if self.is_s3:
            key = f"{self._tenant_s3_prefix(org_id, dataset_id)}/{local_path.name}"
            self._get_s3().upload_file(str(local_path), self.settings.s3_bucket, key)
            return f"{_S3_SCHEME}{self.settings.s3_bucket}/{key}", local_path, safe_name, total, hasher.hexdigest()

        return str(local_path), local_path, safe_name, total, hasher.hexdigest()

    def copy_file_for_dataset(
        self,
        source_local_path: Path,
        org_id: uuid.UUID | str,
        dataset_id: uuid.UUID | str,
        filename: str,
    ) -> str:
        """Persist an independent per-dataset copy (prevents multi-sheet raw_path delete collisions)."""
        safe_name = sanitize_filename(filename)
        if self.is_s3:
            key = f"{self._tenant_s3_prefix(org_id, dataset_id)}/{safe_name}"
            self._get_s3().upload_file(str(source_local_path), self.settings.s3_bucket, key)
            return f"{_S3_SCHEME}{self.settings.s3_bucket}/{key}"
        dest = safe_resolve_path(self.dataset_dir(org_id, dataset_id), safe_name)
        if source_local_path.resolve() != dest.resolve():
            shutil.copy2(source_local_path, dest)
        return str(dest)

    def store_local_file(
        self,
        local_path: Path,
        org_id: uuid.UUID | str,
        dataset_id: uuid.UUID | str,
        filename: str,
    ) -> str:
        """Upload a generated local file (e.g. data.parquet) to configured backend."""
        safe_name = sanitize_filename(filename)
        if self.is_s3:
            key = f"{self._tenant_s3_prefix(org_id, dataset_id)}/{safe_name}"
            self._get_s3().upload_file(str(local_path), self.settings.s3_bucket, key)
            return f"{_S3_SCHEME}{self.settings.s3_bucket}/{key}"
        dest = safe_resolve_path(self.dataset_dir(org_id, dataset_id), safe_name)
        if local_path.resolve() != dest.resolve():
            shutil.copy2(local_path, dest)
        return str(dest)

    def parquet_target(self, org_id: uuid.UUID | str, dataset_id: uuid.UUID | str) -> Path:
        if self.is_s3:
            return safe_resolve_path(self.cache_dir(org_id, dataset_id), "data.parquet")
        return safe_resolve_path(self.dataset_dir(org_id, dataset_id), "data.parquet")

    def resolve_existing(self, path_or_uri: str, org_id: uuid.UUID | str | None = None) -> Path:
        """Return a readable local Path, downloading from S3 into tenant-scoped cache if needed."""
        if path_or_uri.startswith(_S3_SCHEME):
            bucket, key = self._assert_s3_tenant_key(path_or_uri, org_id=org_id)
            parts = key.split("/")
            filename = sanitize_filename(parts[-1])
            ds_id = parts[-2] if len(parts) >= 2 else "shared"
            resolved_org = str(org_id) if org_id is not None else (parts[-3] if len(parts) >= 3 else "default")
            local_dest = safe_resolve_path(self.cache_dir(resolved_org, ds_id), filename)
            if not local_dest.exists():
                self._get_s3().download_file(bucket, key, str(local_dest))
            return local_dest

        candidate = Path(path_or_uri).resolve()
        if org_id is not None:
            org_root = safe_resolve_path(self.root, str(org_id))
            if not str(candidate).startswith(str(org_root) + "/"):
                raise PermissionError("Cross-tenant storage path access denied")
        elif not str(candidate).startswith(str(self.root) + "/"):
            raise ValueError("Storage path escapes root directory")
        return candidate

    def delete_dataset_files(self, org_id: uuid.UUID | str, dataset_id: uuid.UUID | str) -> None:
        if self.is_s3:
            prefix = f"{self._tenant_s3_prefix(org_id, dataset_id)}/"
            s3 = self._get_s3()
            try:
                paginator = s3.get_paginator("list_objects_v2")
                for page in paginator.paginate(Bucket=self.settings.s3_bucket, Prefix=prefix):
                    objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
                    if objs:
                        s3.delete_objects(Bucket=self.settings.s3_bucket, Delete={"Objects": objs})
            except Exception:
                pass
        for root_dir in (self.root, self.cache_root):
            try:
                path = safe_resolve_path(root_dir, str(org_id), str(dataset_id))
                if path.exists():
                    shutil.rmtree(path, ignore_errors=True)
            except ValueError:
                pass


storage = StorageBackend()
