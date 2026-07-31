from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from reading_notes.database import Database
from reading_notes.models import Excerpt, ReviewCard


class ReviewService:
    RATINGS = {1: "忘记", 2: "模糊", 3: "熟悉"}

    def __init__(self, database: Database) -> None:
        self.database = database

    def ensure_cards(self, book_id: str | None = None) -> int:
        now = self._now()
        created = 0
        for excerpt in self.database.list_excerpts(book_id=book_id, limit=10000):
            if self.database.get_review_card(excerpt.id):
                continue
            self.database.upsert_review_card(
                ReviewCard(excerpt_id=excerpt.id, due_at=now)
            )
            created += 1
        return created

    def due_excerpts(
        self, book_id: str | None = None, deck: str | None = None
    ) -> list[tuple[ReviewCard, Excerpt]]:
        cards = self.database.list_due_review_cards(
            self._now(), book_id=book_id, deck=deck
        )
        return [
            (card, excerpt)
            for card in cards
            if (excerpt := self.database.get_excerpt(card.excerpt_id)) is not None
        ]

    def rate(self, excerpt_id: str, rating: int) -> ReviewCard:
        if rating not in self.RATINGS:
            raise ValueError("复习评分必须是 1、2 或 3")
        now = datetime.now().astimezone()
        card = self.database.get_review_card(excerpt_id) or ReviewCard(
            excerpt_id=excerpt_id, due_at=now.isoformat(timespec="seconds")
        )
        if rating == 1:
            card.repetitions = 0
            card.interval_days = 1
            card.ease_factor = max(1.3, card.ease_factor - 0.2)
            card.lapses += 1
        elif rating == 2:
            card.repetitions += 1
            card.interval_days = max(2, round(max(1, card.interval_days) * 1.7))
            card.ease_factor = max(1.3, card.ease_factor - 0.05)
        else:
            card.repetitions += 1
            if card.repetitions == 1:
                card.interval_days = 3
            elif card.repetitions == 2:
                card.interval_days = 7
            else:
                card.interval_days = max(
                    card.interval_days + 1,
                    round(card.interval_days * card.ease_factor),
                )
            card.ease_factor = min(3.0, card.ease_factor + 0.08)
        card.last_rating = rating
        card.reviewed_at = now.isoformat(timespec="seconds")
        card.due_at = (now + timedelta(days=card.interval_days)).isoformat(
            timespec="seconds"
        )
        self.database.upsert_review_card(card)
        excerpt = self.database.get_excerpt(excerpt_id)
        if excerpt:
            self.database.add_review_event(
                excerpt_id,
                excerpt.book_id,
                card.deck,
                rating,
                card.interval_days,
                card.reviewed_at,
            )
        return card

    def decks(self, book_id: str | None = None) -> list[str]:
        values = {card.deck for card in self.database.list_review_cards(book_id)}
        return sorted(values or {"默认"}, key=str.casefold)

    def set_deck(self, excerpt_ids: list[str], deck: str) -> int:
        value = deck.strip() or "默认"
        changed = 0
        for excerpt_id in excerpt_ids:
            card = self.database.get_review_card(excerpt_id)
            if not card:
                continue
            card.deck = value
            self.database.upsert_review_card(card)
            changed += 1
        return changed

    def suspend_cards(self, excerpt_ids: list[str]) -> int:
        return self.database.set_review_suspended(excerpt_ids, True)

    def resume_cards(self, excerpt_ids: list[str]) -> int:
        return self.database.set_review_suspended(excerpt_ids, False)

    def resume_all(self, book_id: str | None = None, deck: str | None = None) -> int:
        cards = [
            card
            for card in self.database.list_review_cards(book_id)
            if card.suspended and (not deck or card.deck == deck)
        ]
        return self.resume_cards([card.excerpt_id for card in cards])

    def reset_card(self, excerpt_id: str) -> ReviewCard:
        now = self._now()
        card = self.database.get_review_card(excerpt_id) or ReviewCard(
            excerpt_id=excerpt_id, due_at=now
        )
        card.due_at = now
        card.interval_days = 0
        card.ease_factor = 2.5
        card.repetitions = 0
        card.lapses = 0
        card.last_rating = 0
        card.reviewed_at = ""
        card.suspended = False
        self.database.upsert_review_card(card)
        return card

    def statistics(self, book_id: str | None = None) -> "ReviewStatistics":
        events = self.database.list_review_events(book_id)
        today = date.today()
        reviewed_today = sum(
            1 for event in events if event["reviewed_at"][:10] == today.isoformat()
        )
        successful = sum(1 for event in events if int(event["rating"]) >= 2)
        retention = successful / len(events) if events else 0.0
        active_dates = {
            date.fromisoformat(event["reviewed_at"][:10]) for event in events
        }
        streak = 0
        cursor = today
        while cursor in active_dates:
            streak += 1
            cursor -= timedelta(days=1)
        cards = self.database.list_review_cards(book_id)
        difficult = sorted(cards, key=lambda item: (item.lapses, -item.ease_factor), reverse=True)
        difficult_titles = []
        for card in difficult[:5]:
            excerpt = self.database.get_excerpt(card.excerpt_id)
            if excerpt and card.lapses:
                difficult_titles.append(excerpt.title)
        return ReviewStatistics(
            reviewed_today=reviewed_today,
            total_reviews=len(events),
            streak_days=streak,
            retention=retention,
            difficult_titles=difficult_titles,
            due_count=len(self.database.list_due_review_cards(self._now(), book_id)),
            suspended_count=sum(1 for card in cards if card.suspended),
            heatmap=self.heatmap(book_id),
        )

    def heatmap(self, book_id: str | None = None, days: int = 42) -> list[tuple[str, int]]:
        today = date.today()
        start = today - timedelta(days=max(0, days - 1))
        counts = {
            (start + timedelta(days=offset)).isoformat(): 0
            for offset in range(days)
        }
        for event in self.database.list_review_events(book_id):
            day = str(event["reviewed_at"])[:10]
            if day in counts:
                counts[day] += 1
        return list(counts.items())

    def export_anki(self, excerpts: list[Excerpt], path: Path) -> None:
        try:
            import genanki
        except ImportError as exc:
            raise RuntimeError("未安装 genanki，无法导出 Anki 卡片") from exc
        model = genanki.Model(
            1607392319,
            "读书笔记摘录",
            fields=[{"name": "标题"}, {"name": "摘录"}, {"name": "出处"}],
            templates=[
                {
                    "name": "摘录卡",
                    "qfmt": "<h3>{{标题}}</h3>{{出处}}",
                    "afmt": "{{FrontSide}}<hr id=answer>{{摘录}}",
                }
            ],
        )
        deck = genanki.Deck(2059400110, "读书笔记")
        for excerpt in excerpts:
            book = self.database.get_book(excerpt.book_id)
            source = book.title if book else ""
            if excerpt.source_page:
                source += f" · 第 {excerpt.source_page} 页"
            elif excerpt.source_chapter:
                source += f" · {excerpt.source_chapter}"
            deck.add_note(
                genanki.Note(
                    model=model,
                    fields=[excerpt.title, excerpt.content.replace("\n", "<br>"), source],
                    tags=excerpt.tags,
                    guid=excerpt.id,
                )
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        genanki.Package(deck).write_to_file(str(path))

    @staticmethod
    def _now() -> str:
        return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(slots=True)
class ReviewStatistics:
    reviewed_today: int
    total_reviews: int
    streak_days: int
    retention: float
    difficult_titles: list[str]
    due_count: int = 0
    suspended_count: int = 0
    heatmap: list[tuple[str, int]] = field(default_factory=list)
