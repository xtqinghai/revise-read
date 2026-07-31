from reading_notes.text_utils import content_hash, normalize_text, parse_csv, safe_filename


def test_normalize_text_preserves_chinese_and_collapses_whitespace() -> None:
    assert normalize_text("  中文  摘录\r\n\r\n\r\n第二行  ") == "中文 摘录\n\n第二行"


def test_hash_is_stable_for_normalized_text() -> None:
    assert content_hash(normalize_text("ＡＢＣ")) == content_hash("ABC")


def test_safe_filename_and_csv() -> None:
    assert safe_filename('书名：<测试>?') == "书名：_测试__"
    assert parse_csv("认知, 管理，认知") == ["认知", "管理"]

