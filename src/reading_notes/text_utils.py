from __future__ import annotations

import hashlib
import re
import unicodedata


INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    result: list[str] = []
    previous_blank = False
    for line in lines:
        is_blank = not line
        if not (is_blank and previous_blank):
            result.append(line)
        previous_blank = is_blank
    return "\n".join(result).strip()


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def safe_filename(value: str, fallback: str = "未命名") -> str:
    cleaned = INVALID_FILENAME.sub("_", value).strip().rstrip(".")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned or fallback)[:80]


def parse_csv(value: str) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for part in re.split(r"[,，]", value):
        item = part.strip()
        key = item.casefold()
        if item and key not in seen:
            output.append(item)
            seen.add(key)
    return output


def title_from_content(content: str, limit: int = 28) -> str:
    first_line = next((line.strip() for line in content.splitlines() if line.strip()), "")
    first_line = re.sub(r"^[#>*\-\d.、\s]+", "", first_line).strip()
    if len(first_line) <= limit:
        return first_line or "未命名摘录"
    return first_line[:limit].rstrip("，。；：、,. ;:") + "..."
