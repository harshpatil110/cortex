import asyncio
import logging
import os

from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field

from utils.supabase_client import get_supabase_client

logger = logging.getLogger(__name__)


class SyllabusStep(BaseModel):
    model_config = ConfigDict(strict=True)
    order: int = Field(ge=1)
    memory_id: str = Field(min_length=1)
    step_title: str = Field(min_length=1, max_length=250)
    objectives: list[str] = Field(min_length=1, max_length=10)
    estimated_minutes: int = Field(ge=1, le=1440)
    concept_group: str = Field(min_length=1, max_length=250)


class SyllabusPlan(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    steps: list[SyllabusStep] = Field(min_length=1)


class SyllabusService:
    def __init__(self):
        self.groq_api_key = os.getenv("GROQ_API_KEY")
        self.client = AsyncOpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=self.groq_api_key or "dummy",
            timeout=45.0,
            max_retries=1,
        )

    async def generate_syllabus(
        self, user_id: str, memory_ids: list[str], topic_title: str
    ) -> dict:
        supabase = get_supabase_client()
        if not supabase:
            raise Exception("Supabase client not available")

        # Fetch memories
        db_res = await asyncio.to_thread(
            lambda: (
                supabase.table("user_memories")
                .select("id, ai_summary")
                .in_("id", memory_ids)
                .eq("user_id", user_id)
                .execute()
            )
        )
        memories = db_res.data or []
        if not memories:
            raise Exception("No memories found or access denied")

        # Build prompt context
        context_lines = []
        for m in memories:
            if not isinstance(m, dict):
                continue
            summary = m.get("ai_summary") or {}
            title = summary.get("title") if isinstance(summary, dict) else "Untitled"
            abstract = summary.get("abstract", "") if isinstance(summary, dict) else ""
            context_lines.append(
                f"ID: {m.get('id', 'unknown')} | Title: {title} | Summary: {abstract}"
            )

        context_str = "\n".join(context_lines)

        system_prompt = (
            f'You have {len(memories)} learning resources about "{topic_title}".\n'
            "Order them from foundational to advanced, "
            "grouping by prerequisite concept.\n"
            "For each step, write 2-3 learning objectives.\n"
            "Assign an estimated learning time in minutes.\n"
            "Return ONLY JSON matching exactly this structure:\n"
            "{\n"
            f'  "title": "{topic_title} Curriculum",\n'
            '  "steps": [\n'
            "    {\n"
            '      "order": 1,\n'
            '      "memory_id": "string",\n'
            '      "step_title": "string",\n'
            '      "objectives": ["string"],\n'
            '      "estimated_minutes": 10,\n'
            '      "concept_group": "string"\n'
            "    }\n"
            "  ]\n"
            "}"
        )

        user_prompt = f"Resources:\n{context_str}"

        try:
            response = await self.client.chat.completions.create(
                model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={"type": "json_object"},
            )

            result_json = response.choices[0].message.content
            if not result_json:
                raise Exception("LLM returned empty response")
            result = SyllabusPlan.model_validate_json(result_json).model_dump()
            steps = result["steps"]
            allowed_ids = {m["id"] for m in memories}
            if not isinstance(steps, list) or not steps:
                raise ValueError("AI returned an empty syllabus")
            for step in steps:
                if (
                    not isinstance(step, dict)
                    or step.get("memory_id") not in allowed_ids
                ):
                    raise ValueError("AI returned an unknown memory reference")
                if any(not objective.strip() for objective in step["objectives"]):
                    raise ValueError("AI returned an empty learning objective")
            if {step["memory_id"] for step in steps} != allowed_ids or len(
                steps
            ) != len(allowed_ids):
                raise ValueError("AI syllabus must cover every selected resource once")
            if [step["order"] for step in steps] != list(range(1, len(steps) + 1)):
                raise ValueError("AI syllabus steps are not sequential")
        except Exception as e:
            logger.error(f"LLM generation failed: {e}")
            raise Exception("Failed to generate syllabus from AI")

        # Save to DB
        insert_data = {
            "user_id": user_id,
            "title": result.get("title", f"{topic_title} Curriculum"),
            "topic_context": topic_title,
            "syllabus_structure": result,
        }

        try:
            insert_res = await asyncio.to_thread(
                lambda: (
                    supabase.table("generated_learning_paths")
                    .insert(insert_data)
                    .execute()
                )
            )
            if (
                insert_res.data
                and isinstance(insert_res.data, list)
                and len(insert_res.data) > 0
            ):
                data = insert_res.data[0]
                if isinstance(data, dict):
                    return data
            raise RuntimeError("Syllabus storage returned no saved record")
        except Exception as e:
            logger.error(f"Failed to save syllabus to Supabase: {e}")
            raise RuntimeError("Failed to save syllabus") from e

    async def get_syllabuses(self, user_id: str) -> list[dict]:
        supabase = get_supabase_client()
        if not supabase:
            return []
        res = await asyncio.to_thread(
            lambda: (
                supabase.table("generated_learning_paths")
                .select("*")
                .eq("user_id", user_id)
                .order("created_at", desc=True)
                .execute()
            )
        )
        if res.data and isinstance(res.data, list):
            return [d for d in res.data if isinstance(d, dict)]
        return []

    async def get_syllabus(self, user_id: str, syllabus_id: str) -> dict:
        supabase = get_supabase_client()
        if not supabase:
            raise Exception("DB Error")
        res = await asyncio.to_thread(
            lambda: (
                supabase.table("generated_learning_paths")
                .select("*")
                .eq("id", syllabus_id)
                .eq("user_id", user_id)
                .execute()
            )
        )
        if not res.data or not isinstance(res.data, list) or len(res.data) == 0:
            raise Exception("Not found")
        data = res.data[0]
        if not isinstance(data, dict):
            raise Exception("Invalid data format")
        return data


syllabus_service = SyllabusService()
