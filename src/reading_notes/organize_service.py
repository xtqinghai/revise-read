from __future__ import annotations

from reading_notes.database import Database
from reading_notes.note_service import NoteService
from reading_notes.text_utils import parse_csv


class OrganizeService:
    def __init__(self, notes: NoteService, database: Database) -> None:
        self.notes = notes
        self.database = database

    def add_tags(self, excerpt_ids: list[str], tags: list[str]) -> int:
        normalized = parse_csv(",".join(tags))
        changed = 0
        for excerpt_id in excerpt_ids:
            excerpt = self.database.get_excerpt(excerpt_id)
            if not excerpt:
                continue
            existing = {item.casefold() for item in excerpt.tags}
            additions = [item for item in normalized if item.casefold() not in existing]
            if additions:
                excerpt.tags.extend(additions)
                self.notes.update_excerpt(excerpt)
                changed += 1
        return changed

    def remove_tags(self, excerpt_ids: list[str], tags: list[str]) -> int:
        removed = {item.casefold() for item in tags}
        changed = 0
        for excerpt_id in excerpt_ids:
            excerpt = self.database.get_excerpt(excerpt_id)
            if not excerpt:
                continue
            new_tags = [item for item in excerpt.tags if item.casefold() not in removed]
            if new_tags != excerpt.tags:
                excerpt.tags = new_tags
                self.notes.update_excerpt(excerpt)
                changed += 1
        return changed

    def rename_tag(self, source: str, target: str) -> int:
        target = target.strip()
        if not target:
            raise ValueError("目标标签不能为空")
        source_key = source.casefold()
        changed = 0
        for book in self.database.list_books(include_archived=True):
            if source_key in {item.casefold() for item in book.tags}:
                book.tags = self._replace(book.tags, source_key, target)
                self.notes.update_book(book)
                changed += 1
        for excerpt in self.database.list_excerpts(limit=100000):
            if source_key in {item.casefold() for item in excerpt.tags}:
                excerpt.tags = self._replace(excerpt.tags, source_key, target)
                self.notes.update_excerpt(excerpt)
                changed += 1
        return changed

    def delete_tag(self, tag: str) -> int:
        key = tag.casefold()
        changed = 0
        for book in self.database.list_books(include_archived=True):
            new_tags = [item for item in book.tags if item.casefold() != key]
            if new_tags != book.tags:
                book.tags = new_tags
                self.notes.update_book(book)
                changed += 1
        for excerpt in self.database.list_excerpts(limit=100000):
            new_tags = [item for item in excerpt.tags if item.casefold() != key]
            if new_tags != excerpt.tags:
                excerpt.tags = new_tags
                self.notes.update_excerpt(excerpt)
                changed += 1
        return changed

    @staticmethod
    def _replace(values: list[str], source_key: str, target: str) -> list[str]:
        output: list[str] = []
        seen: set[str] = set()
        for value in values:
            item = target if value.casefold() == source_key else value
            if item.casefold() not in seen:
                output.append(item)
                seen.add(item.casefold())
        return output
