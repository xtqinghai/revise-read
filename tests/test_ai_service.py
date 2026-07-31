import json

from reading_notes.ai_service import AiService
from reading_notes.config import AppConfig


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self) -> bytes:
        content = json.dumps(
            {
                "title": "环境塑造行为",
                "summary": "整理外部环境有助于缓解内心焦虑。",
                "keywords": ["环境", "行为", "整理"],
                "tags": ["心理", "整理"],
                "questions": ["可以先整理哪个空间？"],
            },
            ensure_ascii=False,
        )
        return json.dumps(
            {"choices": [{"message": {"content": content}}]},
            ensure_ascii=False,
        ).encode("utf-8")


def test_ai_summary_contains_display_title(monkeypatch) -> None:
    monkeypatch.setattr(
        "reading_notes.ai_service.urllib.request.urlopen",
        lambda *_args, **_kwargs: _Response(),
    )
    config = AppConfig(
        ai_base_url="https://example.test/v1",
        ai_api_key="test-key",
        ai_model="test-model",
    )

    result = AiService(config).summarize("测试摘录")

    assert result.title == "环境塑造行为"
    assert result.summary == "整理外部环境有助于缓解内心焦虑。"
    assert result.keywords == ["环境", "行为", "整理"]
    assert result.tags == ["心理", "整理"]
