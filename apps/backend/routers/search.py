import hashlib
from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from middleware.auth import get_current_user
from services.cache_service import cache_service
from services.search_service import search_service

router = APIRouter(prefix="/api/search", tags=["search"])


@router.get("")
@router.get("/")
async def search_memories(
    response: Response,
    q: str = Query(min_length=1, max_length=2000),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    content_type: Optional[str] = None,
    plate_id: Optional[UUID] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    mode: Literal["hybrid", "lexical", "semantic"] = "hybrid",
    user_id: str = Depends(get_current_user),
):
    if not user_id:
        raise HTTPException(status_code=401, detail="User ID not found in token")

    q = q.strip()
    if not q:
        raise HTTPException(status_code=422, detail="Search query must not be blank")
    if date_from and date_to:
        if date_from.timestamp() > date_to.timestamp():
            raise HTTPException(status_code=422, detail="Invalid date range")
    plate_id = str(plate_id) if plate_id else None
    date_from = date_from.isoformat() if date_from else None
    date_to = date_to.isoformat() if date_to else None

    cache_key = None
    if mode == "hybrid":
        cache_key_str = (
            f"{q}:{limit}:{offset}:{content_type}:" f"{plate_id}:{date_from}:{date_to}"
        )
        # Key scheme must match cache_service.invalidate_search, which deletes
        # the "search:{user_id}:" prefix after ingestion.
        cache_key = (
            f"search:{user_id}:{hashlib.sha256(cache_key_str.encode()).hexdigest()}"
        )
        cached_result = await cache_service.get(cache_key)
        if cached_result:
            response.headers["X-Total-Count"] = str(cached_result.get("total_count", 0))
            return {"results": cached_result.get("cards", [])}

    if mode == "lexical":
        try:
            cards, total_count = await search_service.lexical_search(
                user_id=user_id,
                q=q,
                limit=limit,
                offset=offset,
                content_type=content_type,
                plate_id=plate_id,
                date_from=date_from,
                date_to=date_to,
            )
        except Exception as e:
            raise HTTPException(
                status_code=503, detail="Keyword search unavailable"
            ) from e
    elif mode == "semantic":
        try:
            cards, total_count = await search_service.semantic_search(
                user_id=user_id,
                q=q,
                limit=limit,
                offset=offset,
                content_type=content_type,
                plate_id=plate_id,
                date_from=date_from,
                date_to=date_to,
            )
        except Exception as e:
            raise HTTPException(
                status_code=503, detail="Semantic search unavailable"
            ) from e
    elif mode == "hybrid":
        try:
            cards, total_count = await search_service.hybrid_search(
                user_id=user_id,
                q=q,
                limit=limit,
                offset=offset,
                content_type=content_type,
                plate_id=plate_id,
                date_from=date_from,
                date_to=date_to,
            )
        except Exception as e:
            raise HTTPException(
                status_code=503, detail="Hybrid search unavailable"
            ) from e
    else:
        raise HTTPException(
            status_code=400,
            detail="Invalid mode. Must be 'lexical', 'semantic', or 'hybrid'.",
        )

    if mode == "hybrid" and cache_key:
        await cache_service.set(
            cache_key, {"cards": cards, "total_count": total_count}, 300
        )

    response.headers["X-Total-Count"] = str(total_count)
    return {"results": cards}
