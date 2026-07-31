from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bs4 import BeautifulSoup

from reading_notes.database import Database
from reading_notes.models import CaptureItem
from reading_notes.text_utils import normalize_text, title_from_content


def clean_article_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup(["script", "style", "noscript", "nav", "footer", "aside"]):
        element.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    paragraphs = [
        normalize_text(element.get_text(" ", strip=True))
        for element in root.find_all(["h1", "h2", "h3", "p", "li", "blockquote"])
    ]
    return "\n\n".join(item for item in paragraphs if item)


def sanitize_snapshot_html(source: str, title: str = "网页快照") -> str:
    soup = BeautifulSoup(source, "html.parser")
    for element in soup(["script", "noscript", "iframe", "object", "embed", "form"]):
        element.decompose()
    for element in soup.find_all(True):
        for attribute in list(element.attrs):
            value = element.attrs.get(attribute)
            if attribute.casefold().startswith("on") or (
                attribute.casefold() in {"href", "src"}
                and str(value).strip().casefold().startswith("javascript:")
            ):
                del element.attrs[attribute]
    body = str(soup)
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<title>{escape(title)}</title><style>body{{font:16px/1.7 sans-serif;max-width:960px;"
        "margin:32px auto;padding:0 24px}}img{max-width:100%;height:auto}</style>"
        f"</head><body>{body}</body></html>"
    )


class WebCaptureService:
    def __init__(self, database: Database, port: int = 27123) -> None:
        self.database = database
        self.port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def add(
        self,
        *,
        title: str = "",
        content: str = "",
        html: str = "",
        url: str = "",
        source_app: str = "浏览器",
        tags: list[str] | None = None,
    ) -> CaptureItem:
        cleaned = normalize_text(content) if content.strip() else clean_article_html(html)
        if not cleaned:
            raise ValueError("剪藏内容不能为空")
        duplicate = next(
            (
                item
                for item in self.database.list_captures()
                if item.content == cleaned and item.url == url.strip()
            ),
            None,
        )
        if duplicate:
            return duplicate
        item_id = uuid.uuid4().hex
        snapshot_path = ""
        if html.strip():
            snapshot_dir = self.database.path.parent / "capture-snapshots"
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            snapshot = snapshot_dir / f"{item_id}.html"
            snapshot.write_text(
                sanitize_snapshot_html(html, title.strip() or "网页快照"),
                encoding="utf-8",
            )
            snapshot_path = str(snapshot)
        item = CaptureItem(
            id=item_id,
            title=title.strip() or title_from_content(cleaned),
            content=cleaned,
            url=url.strip(),
            source_app=source_app.strip(),
            tags=tags or [],
            snapshot_path=snapshot_path,
            created_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        self.database.insert_capture(item)
        return item

    def delete(self, item_id: str) -> None:
        item = next(
            (value for value in self.database.list_captures() if value.id == item_id), None
        )
        if item and item.snapshot_path:
            Path(item.snapshot_path).unlink(missing_ok=True)
        self.database.delete_capture(item_id)

    def start(self) -> None:
        if self._server:
            return
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_OPTIONS(self) -> None:
                self.send_response(204)
                self._headers()
                self.end_headers()

            def do_GET(self) -> None:
                if self.path != "/health":
                    self.send_error(404)
                    return
                self._json(200, {"status": "ok"})

            def do_POST(self) -> None:
                if self.path != "/capture":
                    self.send_error(404)
                    return
                try:
                    length = min(int(self.headers.get("Content-Length", "0")), 5_000_000)
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    request_database = Database(service.database.path)
                    try:
                        request_service = WebCaptureService(request_database, service.port)
                        item = request_service.add(
                            title=str(payload.get("title", "")),
                            content=str(payload.get("content", "")),
                            html=str(payload.get("html", "")),
                            url=str(payload.get("url", "")),
                            source_app=str(payload.get("source_app", "浏览器")),
                            tags=[str(value) for value in payload.get("tags", [])],
                        )
                    finally:
                        request_database.close()
                    self._json(200, {"id": item.id, "title": item.title})
                except (ValueError, TypeError, json.JSONDecodeError) as exc:
                    self._json(400, {"error": str(exc)})
                except Exception as exc:
                    self._json(500, {"error": f"剪藏保存失败：{exc}"})

            def _headers(self) -> None:
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

            def _json(self, status: int, value: object) -> None:
                body = json.dumps(value, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="web-capture", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        self._server = None
        self._thread = None
