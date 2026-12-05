from typing import Literal

from pydantic import BaseModel, HttpUrl, field_validator


class IngestResponse(BaseModel):
    job_id: str
    memory_id: str
    status: str


class UrlIngestRequest(BaseModel):
    url: str
    content_type: Literal["instagram_reel", "web_page"]

    @field_validator("url")
    @classmethod
    def valid_url(cls, value):
        if len(value) > 8192:
            raise ValueError("URL is too long")
        parsed = HttpUrl(value)
        if parsed.username or parsed.password:
            raise ValueError("URL credentials are not supported")
        return str(parsed)
