import asyncio
import logging
import os
import tempfile
import uuid

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    UploadFile,
    status,
)

from middleware.auth import get_current_user
from schemas.ingest import IngestResponse, UrlIngestRequest
from services.cache_service import cache_service
from services.ingestion_service import process_memory
from services.scrapers.instagram_scraper import InstagramScraper
from services.scrapers.web_scraper import WebScraper
from services.storage_service import process_upload, supabase
from utils.safe_fetch import safe_download, safe_get

router = APIRouter(prefix="/api/ingest", tags=["ingest"])
logger = logging.getLogger(__name__)


def _rollback_url_ingestion(user_id, memory_id, job_id, uploaded):
    """Compensate only resources allocated by this failed request."""
    for table, record_id in (("job_tracking", job_id), ("user_memories", memory_id)):
        try:
            supabase.table(table).delete().eq("id", record_id).eq(
                "user_id", user_id
            ).execute()
        except Exception:
            logger.exception("Failed to roll back %s ingestion record", table)
    for bucket, key in uploaded:
        try:
            supabase.storage.from_(bucket).remove([key])
        except Exception:
            logger.exception("Failed to roll back ingestion upload")


@router.post(
    "/file", response_model=IngestResponse, status_code=status.HTTP_202_ACCEPTED
)
async def upload_file(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user),
):
    if not user_id:
        raise HTTPException(status_code=401, detail="User ID not found in token")

    result = await process_upload(file, user_id)

    background_tasks.add_task(
        process_memory,
        job_id=result["job_id"],
        memory_id=result["memory_id"],
        content_type=result["content_type"],
    )

    await cache_service.invalidate_memories(user_id)

    return IngestResponse(
        job_id=result["job_id"], memory_id=result["memory_id"], status="QUEUED"
    )


@router.post(
    "/url", response_model=IngestResponse, status_code=status.HTTP_202_ACCEPTED
)
async def ingest_url(
    background_tasks: BackgroundTasks,
    payload: UrlIngestRequest,
    user_id: str = Depends(get_current_user),
):
    return await asyncio.to_thread(
        lambda: asyncio.run(_ingest_url(background_tasks, payload, user_id))
    )


async def _ingest_url(background_tasks, payload, user_id):
    if not user_id:
        raise HTTPException(status_code=401, detail="User ID not found in token")

    if payload.content_type not in ["instagram_reel", "web_page"]:
        raise HTTPException(status_code=400, detail="Unsupported content type")

    if not supabase:
        raise HTTPException(status_code=503, detail="Supabase client not configured")

    if payload.content_type == "instagram_reel":
        scraper = InstagramScraper()
    else:
        scraper = WebScraper()

    try:
        scraped_data = await scraper.scrape(payload.url)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.exception("Source scraping failed")
        raise HTTPException(
            status_code=503, detail="Source scraping unavailable"
        ) from e

    # Download assets to temporary files using httpx
    short_id = uuid.uuid4().hex
    temp_dir = tempfile.mkdtemp(prefix="cortex_ingest_", dir=tempfile.gettempdir())
    mp4_path = os.path.join(temp_dir, "source.mp4")
    thumb_path = os.path.join(temp_dir, "thumbnail.jpg")

    try:
        # Download MP4 if present
        if scraped_data.get("mp4_url"):
            await safe_download(
                scraped_data["mp4_url"], mp4_path, max_bytes=500 * 1024 * 1024
            )

        # Download thumbnail if present
        if scraped_data.get("thumbnail_url"):
            try:
                thumb_resp = await safe_get(
                    scraped_data["thumbnail_url"], max_bytes=20 * 1024 * 1024
                )
                if thumb_resp.status_code == 200:
                    with open(thumb_path, "wb") as f:
                        f.write(thumb_resp.content)
            except Exception:
                pass  # Thumbnail is non-critical, we can ignore failure
    except Exception as e:
        for path in (mp4_path, thumb_path):
            if os.path.exists(path):
                os.remove(path)
        os.rmdir(temp_dir)
        raise HTTPException(
            status_code=502, detail="Failed to download source media"
        ) from e

    # Upload to Supabase Storage
    safe_name = f"ingest_{short_id}"
    video_storage_path = f"{user_id}/{safe_name}.mp4"
    thumb_storage_path = f"{user_id}/{safe_name}.jpg"

    mp4_uploaded = False
    thumb_uploaded = False
    memory_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    uploaded = []
    try:
        if scraped_data.get("mp4_url") and os.path.exists(mp4_path):
            with open(mp4_path, "rb") as f:
                supabase.storage.from_("raw-media").upload(
                    video_storage_path,
                    f,
                    file_options={"content-type": "video/mp4"},
                )
            mp4_uploaded = True
            uploaded.append(("raw-media", video_storage_path))

        if os.path.exists(thumb_path):
            with open(thumb_path, "rb") as f:
                supabase.storage.from_("thumbnails").upload(
                    thumb_storage_path,
                    f.read(),
                    file_options={"content-type": "image/jpeg"},
                )
            thumb_uploaded = True
            uploaded.append(("thumbnails", thumb_storage_path))
    except Exception as e:
        _rollback_url_ingestion(user_id, memory_id, job_id, uploaded)
        raise HTTPException(status_code=503, detail="Storage upload unavailable") from e
    finally:
        # Cleanup temporary files
        if os.path.exists(mp4_path):
            os.remove(mp4_path)
        if os.path.exists(thumb_path):
            os.remove(thumb_path)
        os.rmdir(temp_dir)

    # Insert Database Records
    try:
        insert_data = {
            "id": memory_id,
            "user_id": user_id,
            "content_type": payload.content_type,
            "source_url": scraped_data["webpage_url"],
            "creator_metadata": scraped_data["creator_metadata"],
            "ai_summary": {},
            "indexed": False,
        }

        if mp4_uploaded:
            insert_data["storage_path"] = f"raw-media/{video_storage_path}"
        if thumb_uploaded:
            insert_data["thumbnail_storage_path"] = f"thumbnails/{thumb_storage_path}"

        if scraped_data.get("raw_transcript"):
            insert_data["raw_transcript"] = scraped_data["raw_transcript"]

        mem_res = supabase.table("user_memories").insert(insert_data).execute()
        mem_data = (
            mem_res.data[0]
            if mem_res.data and isinstance(mem_res.data[0], dict)
            else {}
        )
        if mem_data.get("id") != memory_id:
            raise RuntimeError("Memory storage returned no matching record")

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
            raise RuntimeError("Job storage returned no matching record")
    except Exception as e:
        _rollback_url_ingestion(user_id, memory_id, job_id, uploaded)
        raise HTTPException(
            status_code=503, detail="Database insert unavailable"
        ) from e

    background_tasks.add_task(
        process_memory,
        job_id=job_id,
        memory_id=memory_id,
        content_type=payload.content_type,
    )

    await cache_service.invalidate_memories(user_id)

    return IngestResponse(job_id=job_id, memory_id=memory_id, status="QUEUED")
