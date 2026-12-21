"""FastAPI contract, path-traversal, validation, and concurrency tests."""

from __future__ import annotations

import concurrent.futures
import urllib.parse
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import main as app_main

ADM1_IRI = "https://bdai.bike-csecu.com/knowledgegraph/dimensions/geography/tbox#ADM1"


@pytest.fixture(scope="module")
def client() -> TestClient:
    with (
        patch.object(app_main.tunnel, "start", return_value=False),
        patch.object(app_main.tunnel, "stop", return_value=None),
        patch.object(app_main.ollama, "unload", new=AsyncMock(return_value={"unloaded": False})),
    ):
        with TestClient(app_main.app) as c:
            yield c


def test_spa_root_serves_html(client: TestClient) -> None:
    for path in ("/", "/entity", "/ai"):
        r = client.get(path)
        assert r.status_code == 200
        assert "text/html" in r.headers.get("content-type", "")
        assert 'id="root"' in r.text


def test_ai_followup_contract_and_validation(client: TestClient) -> None:
    assert client.post("/api/ai/followup", json={"messages": []}).status_code == 422

    fake_resp = {
        "model": "qwen4:latest",
        "answer": "ADM1 represents divisions of Bangladesh.",
        "citations": [{"label": "ADM1", "iri": ADM1_IRI, "kind": "Class"}],
        "follow_ups": ["Which attributes define ADM1?"],
        "total_duration_ms": 420.0,
    }
    with (
        patch.object(app_main.ollama, "embed_query", new=AsyncMock(return_value=None)),
        patch.object(app_main.ollama, "generate_followup", new=AsyncMock(return_value=fake_resp)),
    ):
        r = client.post(
            "/api/ai/followup",
            json={
                "messages": [{"role": "user", "content": "What is ADM1?"}],
                "entity_iri": ADM1_IRI,
            },
        )
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == fake_resp["answer"]
    assert body["citations"][0]["iri"] == ADM1_IRI
    assert body["follow_ups"] == ["Which attributes define ADM1?"]


@pytest.mark.parametrize("path", ["/../../.env", "/..%2F.env", "/.env", "/app/config.py"])
def test_path_traversal_never_exposes_sensitive_files(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code in (200, 404)
    assert "SSH_PASSWORD" not in r.text
    assert "Bdai@" not in r.text
    assert "def load_settings" not in r.text


def test_unknown_and_removed_api_routes_return_404(client: TestClient) -> None:
    assert client.get("/api/does_not_exist").status_code == 404
    assert client.get("/api/wikidata?q=Chittagong").status_code == 404
    assert client.get("/api/wikidata/thumb?file=foo.png").status_code == 404


def test_validation_errors(client: TestClient) -> None:
    assert client.get("/api/search?q=").status_code == 422
    assert client.get("/api/search?q=ADM1&limit=0").status_code == 422
    assert client.get("/api/search?q=ADM1&limit=500").status_code == 422
    assert client.get("/api/entity?iri=https://does.not/exist").status_code == 404


def test_search_suggest_triples_stats_schemas(client: TestClient) -> None:
    st = client.get("/api/stats").json()
    assert st["kg"]["indexed"] is True
    assert "ollama" in st

    sr = client.get("/api/search", params={"q": ADM1_IRI}).json()
    assert sr["exact_iri_match"] == ADM1_IRI
    assert len(sr["results"]) >= 1
    assert "wikidata" not in sr

    sg = client.get("/api/suggest", params={"q": "Sex", "ai": "false"}).json()
    assert len(sg["entities"]) >= 1
    assert sg["ai_suggestions"] == []

    tr = client.get("/api/triples", params={"q": "ElectricityConnection", "limit": 10}).json()
    assert tr["total"] >= 1
    assert len(tr["triples"]) == tr["total"]

    en = client.get("/api/entity", params={"iri": ADM1_IRI}).json()
    assert en["iri"] == ADM1_IRI
    assert "graph" in en and len(en["graph"]["nodes"]) >= 1
    assert "wikidata" not in en


def test_concurrent_reads_no_sqlite_errors(client: TestClient) -> None:
    encoded_iri = urllib.parse.quote(ADM1_IRI, safe="")
    urls = [
        "/api/search?q=ADM1",
        "/api/search?q=Chittagong",
        "/api/suggest?q=Sex&ai=false",
        f"/api/entity?iri={encoded_iri}",
        "/api/triples?q=Sex&limit=10",
    ] * 4  # 20 concurrent requests

    def fetch(url: str) -> int:
        return client.get(url).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        codes = list(pool.map(fetch, urls))

    assert codes == [200] * 20
