import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.thumbnail_service import ThumbnailService


@pytest.mark.parametrize("preview", [None, "thumbnails/user/preview.jpg"])
def test_web_page_uses_optional_ingested_preview_without_binary(preview, caplog):
    service = ThumbnailService()
    service.supabase = MagicMock()
    execute_mock = (
        service.supabase.table.return_value.select.return_value.eq.return_value.execute
    )
    execute_mock.return_value = SimpleNamespace(
        data=[
            {"user_id": "user", "storage_path": None, "thumbnail_storage_path": preview}
        ]
    )
    with caplog.at_level(logging.WARNING):
        assert service.process_thumbnail("memory", "web_page") == preview
    assert not caplog.records
    service.supabase.storage.from_.assert_not_called()
