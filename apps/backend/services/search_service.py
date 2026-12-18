import asyncio
import hashlib
import html
import logging
import re
from typing import Optional

from services.cache_service import cache_service
from services.embedding_service import embedding_service
from utils.storage_paths import strip_bucket_prefix
from utils.supabase_client import get_supabase_client

logger = logging.getLogger(__name__)

THUMBNAIL_BUCKET = "thumbnails"
THUMBNAIL_URL_TTL = 3600


async def _signed_thumbnail_url(supabase, stored_path: str | None) -> str | None:
    """Mint a cached signed URL for a stored thumbnail path.

    Stored paths include the bucket prefix (``"thumbnails/<key>"``); the
    prefix is stripped because the storage API expects the in-bucket key.
    """
    object_key = strip_bucket_prefix(stored_path, THUMBNAIL_BUCKET)
    if not object_key:
        return None
    cache_key = f"thumb:{object_key}"
    cached = await cache_service.get(cache_key)
    if cached:
        return cached
    try:
        res = supabase.storage.from_(THUMBNAIL_BUCKET).create_signed_url(
            object_key, THUMBNAIL_URL_TTL
        )
        url = res.get("signedURL")
        if url:
            await cache_service.set(cache_key, url, THUMBNAIL_URL_TTL)
        return url
    except Exception as e:
        logger.warning(f"Failed to generate signed URL for {stored_path}: {e}")
        return None


class SearchService:
    async def lexical_search(
        self,
        user_id: str,
        q: str,
        limit: int = 20,
        offset: int = 0,
        content_type: Optional[str] = None,
        plate_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> tuple[list[dict], int]:
        supabase = get_supabase_client()
        if not supabase:
            raise RuntimeError("Supabase client is not available.")

        # Prepare parameters for the RPC call
        rpc_params = {
            "query_text": q,
            "p_user_id": user_id,
            "p_limit": limit,
            "p_offset": offset,
        }
        if content_type:
            rpc_params["p_content_type"] = content_type
        if plate_id:
            rpc_params["p_plate_id"] = plate_id
        if date_from:
            rpc_params["p_date_from"] = date_from
        if date_to:
            rpc_params["p_date_to"] = date_to

        # Execute RPC
        try:
            res = await asyncio.to_thread(
                lambda: supabase.rpc("lexical_search_memories", rpc_params).execute()
            )
            rows = res.data or []
        except Exception as e:
            err_code = str(getattr(e, "code", "") or "")
            if err_code == "PGRST202" or "PGRST202" in str(e):
                logger.warning(
                    "lexical_search_memories RPC missing (PGRST202); "
                    "using fallback table lexical search"
                )
                return await self._fallback_lexical_search(
                    supabase=supabase,
                    user_id=user_id,
                    q=q,
                    limit=limit,
                    offset=offset,
                    content_type=content_type,
                    plate_id=plate_id,
                    date_from=date_from,
                    date_to=date_to,
                )
            logger.warning(f"Lexical search RPC unavailable: {e}")
            raise RuntimeError("Keyword search is unavailable") from e

        # Count total rows
        # The RPC should ideally return total_count alongside rows.
        # But if the RPC returns total_count in the first row, we can extract it.
        # Without knowing the exact RPC return type, let's assume 'total_count'
        # is a column in the returned rows. Let's extract total_count if present,
        # otherwise default to len(rows).
        total_count = 0
        if rows and "total_count" in rows[0]:
            total_count = rows[0]["total_count"]
        else:
            total_count = len(rows)  # Fallback

        cards = []
        for row in rows:
            # Generate 1-hour signed URL for thumbnail. The RPC aliases
            # thumbnail_storage_path to thumbnail_path.
            thumbnail_url = await _signed_thumbnail_url(
                supabase, row.get("thumbnail_path")
            )

            # AI summary extraction
            ai_summary = row.get("ai_summary", {})
            title = (
                ai_summary.get("title", "Untitled")
                if isinstance(ai_summary, dict)
                else "Untitled"
            )
            abstract = (
                ai_summary.get("abstract", "") if isinstance(ai_summary, dict) else ""
            )
            tags = ai_summary.get("tags", []) if isinstance(ai_summary, dict) else []

            card = {
                "id": row.get("id"),
                "title": title,
                "abstract": abstract,
                "thumbnail_url": thumbnail_url,
                "source_url": row.get("source_url", ""),
                "content_type": row.get("content_type", ""),
                "tags": tags,
                "snippet": row.get("snippet", ""),
                "rank": row.get("rank", 0.0),
            }
            cards.append(card)

        return cards, total_count

    async def _fallback_lexical_search(
        self,
        supabase,
        user_id: str,
        q: str,
        limit: int,
        offset: int,
        content_type: Optional[str],
        plate_id: Optional[str],
        date_from: Optional[str],
        date_to: Optional[str],
    ) -> tuple[list[dict], int]:
        plate_memory_ids = None
        if plate_id:
            mp_res = await asyncio.to_thread(
                lambda: (
                    supabase.table("memory_plates")
                    .select("memory_id")
                    .eq("plate_id", plate_id)
                    .execute()
                )
            )
            plate_memory_ids = {
                r["memory_id"] for r in (mp_res.data or []) if r.get("memory_id")
            }
            if not plate_memory_ids:
                return [], 0

        query = (
            supabase.table("user_memories")
            .select(
                "id, content_type, source_url, thumbnail_storage_path, "
                "ai_summary, raw_transcript, ocr_extracted_text, created_at"
            )
            .eq("user_id", user_id)
            .order("created_at", desc=True)
        )
        if content_type:
            query = query.eq("content_type", content_type)
        if date_from:
            query = query.gte("created_at", date_from)
        if date_to:
            query = query.lte("created_at", date_to)
        if plate_memory_ids is not None:
            query = query.in_("id", list(plate_memory_ids))

        db_res = await asyncio.to_thread(query.execute)
        terms = [t for t in re.findall(r"\w+", q.lower()) if t]
        if not terms:
            terms = [q.lower()]

        matched = []
        for row in db_res.data or []:
            ai_summary = row.get("ai_summary") or {}
            if not isinstance(ai_summary, dict):
                ai_summary = {}
            title = str(ai_summary.get("title") or "Untitled")
            abstract = str(ai_summary.get("abstract") or "")
            transcript = str(row.get("raw_transcript") or "")
            ocr_text = str(row.get("ocr_extracted_text") or "")
            searchable = f"{title}\n{abstract}\n{transcript}\n{ocr_text}"
            lowered = searchable.lower()
            hits = sum(lowered.count(term) for term in terms)
            if all(term in lowered for term in terms) and hits > 0:
                matched.append((hits, row, title, abstract, searchable))

        matched.sort(key=lambda item: item[0], reverse=True)
        total_count = len(matched)
        page_rows = matched[offset : offset + limit]

        term_pattern = re.compile(
            "(" + "|".join(re.escape(t) for t in terms) + ")", re.IGNORECASE
        )
        cards = []
        for hits, row, title, abstract, searchable in page_rows:
            thumbnail_url = await _signed_thumbnail_url(
                supabase, row.get("thumbnail_storage_path")
            )
            ai_summary = row.get("ai_summary") or {}
            tags = ai_summary.get("tags", []) if isinstance(ai_summary, dict) else []
            first_match = term_pattern.search(searchable)
            start = max(0, (first_match.start() - 60) if first_match else 0)
            excerpt = searchable[start : start + 180].strip()
            escaped = html.escape(excerpt)
            snippet = term_pattern.sub(r"<mark>\1</mark>", escaped)
            cards.append(
                {
                    "id": row.get("id"),
                    "title": title,
                    "abstract": abstract,
                    "thumbnail_url": thumbnail_url,
                    "source_url": row.get("source_url", ""),
                    "content_type": row.get("content_type", ""),
                    "tags": tags,
                    "snippet": snippet,
                    "rank": float(hits),
                }
            )
        return cards, total_count

    async def semantic_search(
        self,
        user_id: str,
        q: str,
        limit: int = 20,
        offset: int = 0,
        content_type: Optional[str] = None,
        plate_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> tuple[list[dict], int]:
        supabase = get_supabase_client()
        if not supabase:
            raise RuntimeError("Supabase client is not available.")

        # Vectorize query
        try:
            query_vector = await embedding_service.embed_text(q)
        except Exception as e:
            logger.error(f"Failed to vectorize query: {e}")
            raise RuntimeError("Failed to vectorize query.") from e

        # Query ChromaDB
        conditions = [{"user_id": user_id}]
        if content_type:
            conditions.append({"content_type": content_type})
        if plate_id:
            conditions.append({"plate_id": plate_id})
        where_clause = conditions[0] if len(conditions) == 1 else {"$and": conditions}

        try:
            results = await asyncio.to_thread(
                embedding_service.collection.query,
                query_embeddings=[query_vector],
                n_results=max(30, offset + limit),
                where=where_clause,
                include=["metadatas", "distances"],
            )
        except Exception as e:
            logger.error(f"Failed to query ChromaDB: {e}")
            raise RuntimeError("Failed to query ChromaDB.") from e

        if not results or not results["ids"] or not results["ids"][0]:
            return [], 0

        memory_ids = results["ids"][0]
        distances = results["distances"][0]

        filtered_ids = []
        similarity_scores = {}

        # Distance filtering > 0.65 discarded
        for m_id, dist in zip(memory_ids, distances):
            if dist <= 0.65:
                filtered_ids.append(m_id)
                similarity_scores[m_id] = 1.0 - dist

        if not filtered_ids:
            return [], 0

        # Hydrate from Supabase
        try:
            query = (
                supabase.table("user_memories")
                .select("*")
                .eq("user_id", user_id)
                .in_("id", filtered_ids)
            )
            if date_from:
                query = query.gte("created_at", date_from)
            if date_to:
                query = query.lte("created_at", date_to)

            db_res = await asyncio.to_thread(query.execute)
        except Exception as e:
            logger.error(f"Failed to fetch memories from Supabase: {e}")
            raise RuntimeError("Failed to fetch memories.") from e

        rows = db_res.data or []

        cards = []
        for row in rows:
            m_id = row.get("id")
            score = similarity_scores.get(m_id, 0.0)

            # Generate thumbnail signed URL (column is thumbnail_storage_path
            # on select("*")).
            thumbnail_url = await _signed_thumbnail_url(
                supabase, row.get("thumbnail_storage_path")
            )

            # Extract AI summary fields
            ai_summary = row.get("ai_summary", {})
            title = (
                ai_summary.get("title", "Untitled")
                if isinstance(ai_summary, dict)
                else "Untitled"
            )
            abstract = (
                ai_summary.get("abstract", "") if isinstance(ai_summary, dict) else ""
            )
            tags = ai_summary.get("tags", []) if isinstance(ai_summary, dict) else []

            card = {
                "id": m_id,
                "title": title,
                "abstract": abstract,
                "thumbnail_url": thumbnail_url,
                "source_url": row.get("source_url", ""),
                "content_type": row.get("content_type", ""),
                "tags": tags,
                "similarity_score": score,
            }
            cards.append(card)

        # Sort descending by similarity_score
        cards.sort(key=lambda x: x["similarity_score"], reverse=True)

        total_count = len(cards)

        # Slice for pagination
        paginated_cards = cards[offset : offset + limit]

        return paginated_cards, total_count

    async def hybrid_search(
        self,
        q: str,
        user_id: str,
        limit: int = 20,
        offset: int = 0,
        content_type: Optional[str] = None,
        plate_id: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
    ) -> tuple[list[dict], int]:
        cache_str = (
            f"{user_id}:{q}:{limit}:{offset}:{content_type}:"
            f"{plate_id}:{date_from}:{date_to}"
        )
        cache_hash = hashlib.sha256(cache_str.encode()).hexdigest()
        cache_key = f"search:{user_id}:{cache_hash}"

        cached_res = await cache_service.get(cache_key)
        if cached_res:
            try:
                return cached_res["cards"], cached_res["total_count"]
            except Exception:
                pass

        lexical_task = self.lexical_search(
            user_id,
            q,
            max(30, offset + limit),
            0,
            content_type,
            plate_id,
            date_from,
            date_to,
        )
        semantic_task = self.semantic_search(
            user_id,
            q,
            max(30, offset + limit),
            0,
            content_type,
            plate_id,
            date_from,
            date_to,
        )

        results = await asyncio.gather(
            lexical_task, semantic_task, return_exceptions=True
        )
        if all(isinstance(result, BaseException) for result in results):
            raise RuntimeError("Search providers are unavailable")

        # Gracefully degrade: if one method fails, use the other
        if isinstance(results[0], BaseException):
            logger.warning(f"Lexical search failed, using semantic only: {results[0]}")
            lexical_cards, lexical_total = [], 0
        else:
            lexical_cards, lexical_total = results[0]

        if isinstance(results[1], BaseException):
            logger.warning(f"Semantic search failed, using lexical only: {results[1]}")
            semantic_cards, semantic_total = [], 0
        else:
            semantic_cards, semantic_total = results[1]

        if not lexical_cards and not semantic_cards:
            return [], 0

        k = 60
        rrf_scores = {}
        unified_cards = {}

        for rank, card in enumerate(lexical_cards):
            c_id = card["id"]
            if c_id not in unified_cards:
                unified_cards[c_id] = card
                rrf_scores[c_id] = 0.0
            rrf_scores[c_id] += 1.0 / (k + rank + 1)

        for rank, card in enumerate(semantic_cards):
            c_id = card["id"]
            if c_id not in unified_cards:
                unified_cards[c_id] = card
                rrf_scores[c_id] = 0.0
            rrf_scores[c_id] += 1.0 / (k + rank + 1)

        sorted_ids = sorted(
            rrf_scores.keys(), key=lambda x: rrf_scores[x], reverse=True
        )

        final_cards = []
        for c_id in sorted_ids:
            card = unified_cards[c_id].copy()
            card["rrf_score"] = rrf_scores[c_id]
            final_cards.append(card)

        paginated_cards = final_cards[offset : offset + limit]
        total_count = max(len(final_cards), lexical_total, semantic_total)

        await cache_service.set(
            cache_key,
            {"cards": paginated_cards, "total_count": total_count},
            300,
        )

        return paginated_cards, total_count


search_service = SearchService()
