from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from reading_notes.models import OcrResult


class OcrUnavailableError(RuntimeError):
    pass


class OcrService:
    def __init__(self, provider: str = "rapidocr", model_dir: str = "") -> None:
        self.provider = provider
        self.model_dir = model_dir
        self._engine = None

    def recognize(self, image_path: Path) -> OcrResult:
        if self.provider != "rapidocr":
            raise OcrUnavailableError(f"不支持的 OCR 引擎：{self.provider}")
        if self._engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:
                raise OcrUnavailableError(
                    "未安装 RapidOCR，请执行 python -m pip install -e '.[ocr]'"
                ) from exc
            options: dict[str, str] = {}
            model_dir = Path(self.model_dir) if self.model_dir else None
            if model_dir and model_dir.is_dir():
                candidates = {
                    "det_model_path": model_dir / "det.onnx",
                    "rec_model_path": model_dir / "rec.onnx",
                    "cls_model_path": model_dir / "cls.onnx",
                }
                options = {key: str(path) for key, path in candidates.items() if path.exists()}
            self._engine = RapidOCR(**options)
        result, _elapsed = self._engine(str(image_path))
        if not result:
            return OcrResult("")
        from PIL import Image

        with Image.open(image_path) as image:
            width, height = image.size
        return format_ocr_layout(result, width, height)


@dataclass(slots=True)
class _Token:
    text: str
    left: float
    top: float
    right: float
    bottom: float

    @property
    def height(self) -> float:
        return max(1.0, self.bottom - self.top)

    @property
    def center_y(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass(slots=True)
class _Line:
    tokens: list[_Token]

    @property
    def left(self) -> float:
        return min(item.left for item in self.tokens)

    @property
    def top(self) -> float:
        return min(item.top for item in self.tokens)

    @property
    def right(self) -> float:
        return max(item.right for item in self.tokens)

    @property
    def bottom(self) -> float:
        return max(item.bottom for item in self.tokens)

    @property
    def center_y(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return max(1.0, self.bottom - self.top)

    @property
    def text(self) -> str:
        ordered = sorted(self.tokens, key=lambda item: item.left)
        output = ordered[0].text
        previous = ordered[0]
        for token in ordered[1:]:
            gap = token.left - previous.right
            needs_space = gap > max(previous.height, token.height) * 0.55
            if not needs_space:
                needs_space = _needs_latin_space(output, token.text)
            output += (" " if needs_space else "") + token.text
            previous = token
        return output.strip()


def format_ocr_layout(
    items: list[object], image_width: int, image_height: int
) -> OcrResult:
    tokens = _parse_tokens(items)
    if not tokens:
        return OcrResult("")
    lines = _group_lines(tokens)
    typical_height = median(line.height for line in lines)
    figure_rect, text_lines = _detect_top_figure(
        lines, image_width, image_height, typical_height
    )
    return OcrResult(
        text=_build_paragraphs(text_lines, image_width, typical_height),
        figure_rect=figure_rect,
    )


def _parse_tokens(items: list[object]) -> list[_Token]:
    tokens: list[_Token] = []
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) < 2 or not item[1]:
            continue
        try:
            points = item[0]
            xs = [float(point[0]) for point in points]
            ys = [float(point[1]) for point in points]
        except (TypeError, ValueError, IndexError):
            continue
        text = re.sub(r"[ \t]+", " ", str(item[1])).strip()
        if text:
            tokens.append(_Token(text, min(xs), min(ys), max(xs), max(ys)))
    return tokens


def _group_lines(tokens: list[_Token]) -> list[_Line]:
    lines: list[_Line] = []
    for token in sorted(tokens, key=lambda item: (item.center_y, item.left)):
        best_line: _Line | None = None
        best_distance = float("inf")
        for line in lines[-4:]:
            distance = abs(token.center_y - line.center_y)
            if distance <= max(token.height, line.height) * 0.55 and distance < best_distance:
                best_line = line
                best_distance = distance
        if best_line:
            best_line.tokens.append(token)
        else:
            lines.append(_Line([token]))
    return sorted(lines, key=lambda line: (line.top, line.left))


def _detect_top_figure(
    lines: list[_Line], image_width: int, image_height: int, typical_height: float
) -> tuple[tuple[int, int, int, int] | None, list[_Line]]:
    for index, line in enumerate(lines):
        width_ratio = (line.right - line.left) / max(1, image_width)
        character_count = len(re.sub(r"\s+", "", line.text))
        if width_ratio < 0.62 or character_count < 24:
            continue
        if index < 2 or line.top < image_height * 0.12 or line.top > image_height * 0.68:
            continue
        lines_above = lines[:index]
        short_or_distributed = sum(
            1
            for candidate in lines_above
            if len(re.sub(r"\s+", "", candidate.text)) <= 22
            or (candidate.right - candidate.left) < image_width * 0.5
        )
        if short_or_distributed < 2:
            continue
        figure_bottom = int(max(1, line.top - typical_height * 0.45))
        if figure_bottom < max(48, image_height * 0.1):
            continue
        return (0, 0, image_width, figure_bottom), lines[index:]
    return None, lines


def _build_paragraphs(
    lines: list[_Line], image_width: int, typical_height: float
) -> str:
    if not lines:
        return ""
    base_left = min(line.left for line in lines)
    paragraphs: list[list[str]] = []
    current: list[str] = []
    previous: _Line | None = None
    for line in lines:
        starts_indented = line.left - base_left > typical_height * 1.15
        vertical_gap = line.top - previous.bottom if previous else 0
        centered_short_line = (
            len(line.text) <= 28
            and line.left > image_width * 0.18
            and line.right < image_width * 0.82
        )
        starts_paragraph = bool(
            previous
            and (
                vertical_gap > typical_height * 0.72
                or starts_indented
                or centered_short_line
            )
        )
        if starts_paragraph and current:
            paragraphs.append(current)
            current = []
        current.append(line.text)
        previous = line
    if current:
        paragraphs.append(current)

    return "\n\n".join(_join_wrapped_lines(paragraph) for paragraph in paragraphs)


def _join_wrapped_lines(lines: list[str]) -> str:
    output = lines[0]
    for line in lines[1:]:
        output += (" " if _needs_latin_space(output, line) else "") + line
    return output.strip()


def _needs_latin_space(left: str, right: str) -> bool:
    return bool(
        left
        and right
        and left[-1].isascii()
        and right[0].isascii()
        and left[-1].isalnum()
        and right[0].isalnum()
    )
