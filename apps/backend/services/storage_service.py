import asyncio
import logging
import os
import uuid
from io import BufferedReader
from typing import Dict

import httpx
import magic
from fastapi import HTTPException, UploadFile
from slugify import slugify
from supabase import Client, ClientOptions, create_client

logger = logging.getLogger(__name__)

SUPABASE_URL = os.getenv("SUPABASE_URL", "")
# Prefer service role key for backend operations if available
SUPABASE_KEY = os.getenv(
    "SUPABASE_SERVICE_ROLE_KEY", os.getenv("SUPABASE_ANON_KEY", "")
)

supabase: Client | None = (
    create_client(
        SUPABASE_URL,
        SUPABASE_KEY,
        options=ClientOptions(httpx_client=httpx.Client(http2=False)),
    )
    if SUPABASE_URL and SUPABASE_KEY
    else None
)

ALLOWED_MIMES = {
    "application/pdf": {
        "limit": 50 * 1024 * 1024,
        "bucket": "pdfs",
        "type": "pdf",
    },
    "image/png": {"limit": 20 * 1024 * 1024, "bucket": "screenshots", "type": "image"},
    "image/jpeg": {"limit": 20 * 1024 * 1024, "bucket": "screenshots", "type": "image"},
    "image/webp": {"limit": 20 * 1024 * 1024, "bucket": "screenshots", "type": "image"},
    "video/mp4": {"limit": 500 * 1024 * 1024, "bucket": "raw-media", "type": "video"},
}


async def process_upload(file: UploadFile, user_id: str) -> Dict[str, str]:
    if not supabase:
        raise HTTPException(status_code=503, detail="Storage is not configured")

    # Read first 2048 bytes for magic MIME detection
    header = await file.read(2048)
    if not header:
        raise HTTPException(status_code=400, detail="Empty file")

    mime_type = magic.from_buffer(header, mime=True)
    if mime_type not in ALLOWED_MIMES:
        raise HTTPException(
            status_code=415, detail=f"Unsupported file type: {mime_type}"
        )

    config = ALLOWED_MIMES[mime_type]

    # Check file size without loading it entirely
    file.file.seek(0, 2)
    file_size = file.file.tell()
    # Reset cursor so it can be read properly later
    file.file.seek(0)

    if file_size > int(config["limit"]):
        limit_mb = int(config["limit"]) // (1024 * 1024)
        raise HTTPException(
            status_code=413, detail=f"File exceeds limit of {limit_mb}MB"
        )

    # Sanitize filename
    original_name = file.filename or "uploaded_file"
    name, ext = os.path.splitext(original_name)
    safe_name = slugify(name)
    short_id = uuid.uuid4().hex
    sanitized_filename = f"{safe_name}_{short_id}{ext}"

    bucket_name = config["bucket"]
    storage_path = f"{user_id}/{sanitized_filename}"

    return await asyncio.to_thread(
        _persist_upload_stream,
        str(bucket_name),
        storage_path,
        file.file,
        mime_type,
        str(config["type"]),
        user_id,
    )


def _persist_upload_stream(bucket, path, source, mime, content_type, user_id):
    # storage3 accepts BufferedReader, while UploadFile may use a spooled file.
    # This adapter keeps reads bounded through HTTPX's multipart encoder.
    with BufferedReader(source) as stream:
        return _persist_upload(bucket, path, stream, mime, content_type, user_id)


def _persist_upload(
    bucket_name, storage_path, full_bytes, mime_type, content_type_str, user_id
):

    # 1. Upload to Supabase Storage
    try:
        supabase.storage.from_(str(bucket_name)).upload(
            storage_path, full_bytes, file_options={"content-type": mime_type}
        )
    except Exception as e:
        logger.exception("Storage upload failed")
        raise HTTPException(status_code=503, detail="Unable to upload the file") from e

    full_storage_path = f"{bucket_name}/{storage_path}"
    memory_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())

    # 2. Database Inserts
    try:
        # Insert user memory
        mem_res = (
            supabase.table("user_memories")
            .insert(
                {
                    "id": memory_id,
                    "user_id": user_id,
                    "content_type": content_type_str,
                    "storage_path": full_storage_path,
                    "ai_summary": {},
                    "indexed": False,
                }
            )
            .execute()
        )
        mem_data = (
            mem_res.data[0]
            if mem_res.data and isinstance(mem_res.data[0], dict)
            else {}
        )
        if mem_data.get("id") != memory_id:
            raise RuntimeError("Memory storage returned no inserted record")

        # Insert job tracking
        job_res = (
            supabase.table("job_tracking")
            .insert(
                {
                    "id": job_id,
                    "user_id": user_id,
                    "memory_id": memory_id,
                    "status": "QUEUED",
                    "current_stage": "UPLOADED",
                }
            )
            .execute()
        )
        job_data = (
            job_res.data[0]
            if job_res.data and isinstance(job_res.data[0], dict)
            else {}
        )
        if job_data.get("id") != job_id:
            raise RuntimeError("Job storage returned no inserted record")

    except Exception as e:
        # IDs and paths were freshly generated for this upload, so rollback
        # cannot remove an existing memory or overwrite an older object.
        for table, record_id in (
            ("job_tracking", job_id),
            ("user_memories", memory_id),
        ):
            try:
                supabase.table(table).delete().eq("id", record_id).eq(
                    "user_id", user_id
                ).execute()
            except Exception:
                logger.exception("Failed to roll back incomplete upload record")
        try:
            supabase.storage.from_(bucket_name).remove([storage_path])
        except Exception:
            logger.exception("Failed to roll back incomplete upload object")
        raise HTTPException(status_code=503, detail="Unable to save the upload") from e

    return {
        "job_id": str(job_id),
        "memory_id": str(memory_id),
        "content_type": str(content_type_str),
    }
