import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Dict, Any, Optional
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status

from app.core.security import HostPrincipal, get_current_principal
from app.engine.security import get_allowed_document_roots

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["Documents"])

_ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md", ".json", ".csv"}
_MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB


def _get_upload_dir() -> Path:
    """Returns and ensures the primary secure upload directory exists."""
    allowed = get_allowed_document_roots()
    upload_dir = allowed[0]
    upload_dir.mkdir(parents=True, exist_ok=True)
    return upload_dir


def _get_metadata_file() -> Path:
    return _get_upload_dir() / ".doc_metadata.json"


def _load_metadata() -> Dict[str, Any]:
    meta_file = _get_metadata_file()
    if meta_file.exists():
        try:
            return json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_metadata(meta: Dict[str, Any]) -> None:
    meta_file = _get_metadata_file()
    meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _load_cleanup_metadata(upload_dir: Path) -> set[str]:
    """Load registration data strictly before cleanup is allowed to delete files."""
    meta_file = upload_dir / ".doc_metadata.json"
    try:
        metadata = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Upload cleanup aborted because document metadata is unavailable or invalid."
        ) from exc

    if not isinstance(metadata, dict):
        raise RuntimeError("Upload cleanup aborted because document metadata has an invalid structure.")

    known_stored_names = set()
    for document_id, entry in metadata.items():
        if not isinstance(document_id, str) or not document_id or not isinstance(entry, dict):
            raise RuntimeError("Upload cleanup aborted because document metadata has an invalid structure.")

        stored_filename = entry.get("stored_filename")
        if (
            not isinstance(stored_filename, str)
            or not stored_filename
            or Path(stored_filename).name != stored_filename
            or not stored_filename.startswith("doc_")
        ):
            raise RuntimeError("Upload cleanup aborted because document metadata has an invalid structure.")
        known_stored_names.add(stored_filename)

    return known_stored_names


def _cleanup_orphaned_uploads(max_age_hours: int = 24) -> int:
    """Removes upload files whose metadata entry is absent (orphaned by failed uploads).

    This function is callable on demand but is NOT wired to any automatic process.
    It is a local provision that keeps in-root storage from accumulating unbounded
    orphaned files left by interrupted uploads.

    Args:
        max_age_hours: Only remove orphaned files older than this many hours (default 24).
                       Files younger than this threshold are considered in-flight.

    Returns:
        Number of orphaned files removed.
    """
    if isinstance(max_age_hours, bool) or not isinstance(max_age_hours, int) or max_age_hours < 0:
        raise ValueError("max_age_hours must be a non-negative integer.")

    try:
        cutoff_time = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    except OverflowError as exc:
        raise ValueError("max_age_hours is outside the supported range.") from exc

    upload_dir = _get_upload_dir()
    known_stored_names = _load_cleanup_metadata(upload_dir)
    removed = 0

    for file_path in upload_dir.iterdir():
        # Skip the metadata file itself and any hidden/system files not matching the doc pattern
        if file_path.name.startswith(".") or not file_path.is_file():
            continue
        # Only consider files that follow the doc_<id>_<name>.<ext> naming pattern
        if not file_path.name.startswith("doc_"):
            continue
        # If this file is referenced in metadata, it is valid — leave it alone
        if file_path.name in known_stored_names:
            continue
        # Orphaned candidate: check age before removing (spare recently-written files)
        try:
            mtime = datetime.fromtimestamp(file_path.stat().st_mtime, tz=timezone.utc)
        except OSError:
            continue
        if mtime < cutoff_time:
            try:
                file_path.unlink()
                removed += 1
            except OSError as exc:
                logger.warning(
                    "Failed to remove orphaned upload file",
                    extra={"filename": file_path.name, "error": str(exc)},
                )

    if removed > 0:
        logger.info(
            "Orphaned upload cleanup completed",
            extra={"removed_count": removed, "max_age_hours": max_age_hours},
        )

    return removed


def resolve_document_file(document_id: str, owner_id: Optional[str] = None) -> Path:
    """Resolves an opaque document ID to its local file path while verifying ownership (M4-02, M4-09, M4-15)."""
    upload_dir = _get_upload_dir()
    clean_id = re.sub(r"[^A-Za-z0-9_]", "", document_id)

    meta = _load_metadata().get(clean_id)
    if meta and owner_id and owner_id != "admin":
        doc_owner = meta.get("owner_id")
        if doc_owner and doc_owner != owner_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: document '{document_id}' belongs to another owner.",
            )

    matching = list(upload_dir.glob(f"{clean_id}_*"))
    if not matching:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document '{document_id}' not found in secure storage.",
        )
    return matching[0]


@router.post("/upload", response_model=Dict[str, Any], status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    principal: HostPrincipal = Depends(get_current_principal),
) -> Dict[str, Any]:
    """Securely uploads and validates a document for Document Reader workflow nodes.

    Validates file extension, magic bytes, file size, enforces principal ownership,
    and stores exclusively in the allowlisted uploads root without disclosing absolute paths.
    """
    original_filename = file.filename or "uploaded_document"
    suffix = Path(original_filename).suffix.lower()

    if suffix not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format '{suffix}'. Allowed formats: {sorted(_ALLOWED_EXTENSIONS)}",
        )

    # Read and validate content & size
    content = await file.read()
    if not content or len(content) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty (0 bytes).",
        )

    if len(content) > _MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {_MAX_FILE_SIZE_BYTES // (1024 * 1024)} MB.",
        )

    # Validate PDF magic header
    if suffix == ".pdf" and not content.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid PDF file format: file header does not match PDF signature.",
        )

    # Sanitize filename to prevent directory traversal or script injection
    safe_basename = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(original_filename).stem)[:40]
    doc_id = f"doc_{uuid.uuid4().hex[:12]}"
    stored_name = f"{doc_id}_{safe_basename}{suffix}"

    upload_dir = _get_upload_dir()
    destination_path = upload_dir / stored_name

    destination_path.write_bytes(content)

    # Persist document ownership & metadata
    metadata = _load_metadata()
    metadata[doc_id] = {
        "document_id": doc_id,
        "filename": original_filename,
        "stored_filename": stored_name,
        "file_size": len(content),
        "content_type": file.content_type or "application/octet-stream",
        "owner_id": principal.principal_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_metadata(metadata)

    # Return opaque document metadata without disclosing absolute server path (M4-15)
    return {
        "document_id": doc_id,
        "filename": original_filename,
        "stored_filename": stored_name,
        "file_size": len(content),
        "content_type": file.content_type or "application/octet-stream",
        "owner_id": principal.principal_id,
        "status": "ready",
    }


@router.get("/{document_id}", response_model=Dict[str, Any])
def get_document_info(
    document_id: str,
    principal: HostPrincipal = Depends(get_current_principal),
) -> Dict[str, Any]:
    """Retrieves metadata and existence check for an uploaded document, enforcing ownership (M4-02, M4-15)."""
    upload_dir = _get_upload_dir()
    clean_id = re.sub(r"[^A-Za-z0-9_]", "", document_id)

    meta = _load_metadata().get(clean_id)
    if not meta:
        matching = list(upload_dir.glob(f"{clean_id}_*"))
        if not matching:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Document '{document_id}' not found.",
            )
        # Unowned legacy record check (M4-02)
        if not principal.is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: document '{document_id}' has no assigned owner.",
            )
        file_path = matching[0]
        return {
            "document_id": document_id,
            "filename": file_path.name,
            "file_size": file_path.stat().st_size,
            "exists": True,
            "owner_id": None,
        }

    # Verify document ownership (M4-02)
    doc_owner = meta.get("owner_id")
    if doc_owner and not principal.is_admin and doc_owner != principal.principal_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you do not have permission to access this document.",
        )

    return {
        "document_id": document_id,
        "filename": meta.get("filename"),
        "stored_filename": meta.get("stored_filename"),
        "file_size": meta.get("file_size"),
        "content_type": meta.get("content_type"),
        "owner_id": doc_owner,
        "exists": True,
    }
