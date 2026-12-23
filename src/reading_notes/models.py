from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from reading_notes.text_utils import content_hash


@dataclass(slots=True)
class Book:
    id: str
    title: str
    author: str = ""
    isbn: str = ""
    publisher: str = ""
    tags: list[str] = field(default_factory=list)
    notes: str = ""
    directory: str = ""
    archived: bool = False
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class Excerpt:
    id: str
    book_id: str
    content: str
    created_at: str
    updated_at: str
    title: str = ""
    sort_order: int = 0
    source_type: str = "manual"
    source_app: str = ""
    source_window: str = ""
    source_path: str = ""
    source_page: int = 0
    source_chapter: str = ""
    summary: str = ""
    thoughts: str = ""
    questions: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    markdown_path: str = ""
    image_path: str = ""
    figure_path: str = ""
    content_hash: str = ""
    raw_hash: str = ""
    ai_summary_hash: str = ""

    def set_ai_summary(self, text: str) -> None:
        self.summary = text.strip()
        self.ai_summary_hash = content_hash(self.summary) if self.summary else ""

    @property
    def created_datetime(self) -> datetime:
        return datetime.fromisoformat(self.created_at)


@dataclass(slots=True)
class AiResult:
    title: str
    summary: str
    keywords: list[str]
    tags: list[str]
    questions: list[str]


@dataclass(slots=True)
class AiAnswer:
    title: str
    answer: str
    citations: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost: float = 0.0


@dataclass(slots=True)
class AiConversation:
    id: str
    title: str
    book_ids: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class AiAnswerVersion:
    id: str
    conversation_id: str
    question: str
    answer: str
    citations: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost: float = 0.0
    version: int = 1
    parent_id: str = ""
    created_at: str = ""


@dataclass(slots=True)
class AiReviewCard:
    question: str
    answer: str
    excerpt_id: str = ""
    tags: list[str] = field(default_factory=list)
    difficulty: str = "normal"


@dataclass(slots=True)
class OcrResult:
    text: str
    figure_rect: tuple[int, int, int, int] | None = None


@dataclass(slots=True)
class TopicNote:
    id: str
    title: str
    path: str
    excerpt_ids: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class ReaderState:
    document_path: str
    location: int = 0
    location_label: str = ""
    bookmarks: list[int] = field(default_factory=list)
    updated_at: str = ""
    zoom: float = 1.45
    annotations: list[dict[str, object]] = field(default_factory=list)


@dataclass(slots=True)
class ReviewCard:
    excerpt_id: str
    due_at: str
    interval_days: int = 0
    ease_factor: float = 2.5
    repetitions: int = 0
    lapses: int = 0
    last_rating: int = 0
    reviewed_at: str = ""
    deck: str = "默认"
    suspended: bool = False


@dataclass(slots=True)
class CaptureItem:
    id: str
    title: str
    content: str
    url: str = ""
    source_app: str = ""
    tags: list[str] = field(default_factory=list)
    snapshot_path: str = ""
    status: str = "pending"
    created_at: str = ""


@dataclass(slots=True)
class TaskItem:
    id: str
    title: str
    kind: str = "task"
    scope: str = "today"
    urgency: int = 2
    importance: int = 2
    notes: str = ""
    due_at: str = ""
    recurrence: str = "none"
    recurrence_interval: int = 1
    recurrence_day: int = 0
    sort_order: int = 0
    active: bool = True
    completed_at: str = ""
    notified_at: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(slots=True)
class TaskCompletion:
    id: str
    task_id: str
    scheduled_for: str = ""
    completed_at: str = ""
