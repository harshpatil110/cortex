from typing import List
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from middleware.auth import get_current_user
from services.syllabus_service import syllabus_service

router = APIRouter()


class GenerateSyllabusRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    memory_ids: List[UUID] = Field(min_length=1, max_length=100)
    topic_title: str = Field(min_length=1, max_length=100)


@router.post("/api/syllabus")
async def generate_syllabus(
    req: GenerateSyllabusRequest, user_id: str = Depends(get_current_user)
):
    try:
        res = await syllabus_service.generate_syllabus(
            user_id, [str(i) for i in req.memory_ids], req.topic_title
        )
        return {"status": "success", "data": res}
    except httpx.RequestError:
        raise
    except ValueError as e:
        raise HTTPException(status_code=422, detail="Invalid syllabus resources") from e
    except Exception as e:
        raise HTTPException(
            status_code=503, detail="Syllabus generation is unavailable"
        ) from e


@router.get("/api/syllabus")
async def get_syllabuses(user_id: str = Depends(get_current_user)):
    res = await syllabus_service.get_syllabuses(user_id)
    return {"status": "success", "data": res}


@router.get("/api/syllabus/{syllabus_id}")
async def get_syllabus(syllabus_id: UUID, user_id: str = Depends(get_current_user)):
    try:
        res = await syllabus_service.get_syllabus(user_id, str(syllabus_id))
        return {"status": "success", "data": res}
    except httpx.RequestError:
        raise
    except Exception as e:
        raise HTTPException(status_code=404, detail="Syllabus not found") from e
