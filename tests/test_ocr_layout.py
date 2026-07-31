from reading_notes.ocr_service import format_ocr_layout


def _item(text: str, left: int, top: int, right: int, bottom: int):
    return (
        [[left, top], [right, top], [right, bottom], [left, bottom]],
        text,
        0.99,
    )


def test_top_figure_is_cropped_and_body_keeps_paragraphs() -> None:
    items = [
        _item("环境", 210, 25, 270, 50),
        _item("行为", 350, 25, 410, 50),
        _item("态度", 490, 25, 550, 50),
        _item("不同的环境", 630, 25, 760, 50),
        _item("图0-1", 455, 72, 520, 92),
        _item("环境—行为—态度—环境链", 350, 100, 660, 120),
        _item(
            "心理学家乔丹彼得森说我们能为自己做的最好的事情就是清理自己的房间。",
            35,
            155,
            950,
            180,
        ),
        _item(
            "因为你的心乱了所以你的房间才会乱，但解决方案的因果关系却恰恰相反。",
            35,
            186,
            940,
            211,
        ),
        _item(
            "相比于让人捉摸不透的内心世界，我们身体所处的物理环境是真实具体的。",
            68,
            250,
            950,
            275,
        ),
        _item(
            "当你被焦虑困住时，不妨先从手头的事物开始，去改变一下真实世界。",
            35,
            281,
            930,
            306,
        ),
    ]

    result = format_ocr_layout(items, image_width=1000, image_height=600)

    assert result.figure_rect is not None
    assert result.figure_rect[:3] == (0, 0, 1000)
    assert 120 < result.figure_rect[3] < 155
    assert "环境—行为—态度—环境链" not in result.text
    assert "心理学家乔丹彼得森" in result.text
    assert "\n\n相比于" in result.text


def test_regular_text_page_does_not_create_figure() -> None:
    items = [
        _item("第一章", 440, 30, 560, 55),
        _item(
            "这是一页普通正文内容，不应该因为页面上方存在标题就被识别为图示区域。",
            40,
            85,
            950,
            110,
        ),
        _item(
            "后续正文应当继续保留，并按照正常阅读顺序组合成结构化的文本。",
            40,
            116,
            930,
            141,
        ),
    ]

    result = format_ocr_layout(items, image_width=1000, image_height=600)

    assert result.figure_rect is None
    assert result.text.startswith("第一章")
    assert "普通正文内容" in result.text
