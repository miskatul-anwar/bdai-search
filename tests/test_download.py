"""Downloads continue where they stopped, and never mix two versions of a file."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from scripts import download_kg

BODY = bytes(range(256)) * 4000


class Handler(BaseHTTPRequestHandler):
    modified = "Sat, 20 Jan 2024 14:47:38 GMT"
    drop_after: int | None = None
    starts: list[int] = []

    def do_HEAD(self) -> None:
        self._head(200, len(BODY))

    def _head(self, status: int, length: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(length))
        self.send_header("Last-Modified", self.modified)
        self.end_headers()

    def do_GET(self) -> None:
        start = 0
        if "Range" in self.headers and self.headers.get("If-Range") == self.modified:
            start = int(self.headers["Range"].removeprefix("bytes=").rstrip("-"))
        Handler.starts.append(start)
        self._head(206 if start else 200, len(BODY) - start)
        end = len(BODY) if self.drop_after is None else start + self.drop_after
        self.wfile.write(BODY[start:end])

    def log_message(self, *args) -> None:
        pass


@pytest.fixture()
def base(monkeypatch):
    Handler.starts, Handler.drop_after = [], None
    monkeypatch.setattr(download_kg.time, "sleep", lambda s: None)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()


def test_dropped_connections_are_continued(base: str, tmp_path: Path) -> None:
    Handler.drop_after = 300_000
    assert download_kg.download_one("a/x.ttl", tmp_path, base, retries=1) == ("a/x.ttl", "downloaded", len(BODY))
    assert (tmp_path / "a/x.ttl").read_bytes() == BODY
    assert Handler.starts == [0, 300_000, 600_000, 900_000]
    assert not list(tmp_path.rglob("*.part"))
    assert download_kg.download_one("a/x.ttl", tmp_path, base)[1] == "skipped"


def test_partial_copy_of_another_version_is_not_continued(base: str, tmp_path: Path) -> None:
    (tmp_path / "x.ttl.Mon01Jan2024000000GMT.part").write_bytes(b"old" * 1000)
    assert download_kg.download_one("x.ttl", tmp_path, base)[1] == "downloaded"
    assert (tmp_path / "x.ttl").read_bytes() == BODY
    assert Handler.starts == [0]
