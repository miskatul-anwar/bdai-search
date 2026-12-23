"""Admin token on the raw Ollama routes, open frontend routes, AI rate limit, no SSH details in responses."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dotenv import dotenv_values
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import main as app_main
from app.security import RateLimiter, build_require_admin
from app.tunnel import SSHOllamaTunnel

TOKEN = "test-token"
PROTECTED = [
    ("generate", {"prompt": "hi"}),
    ("chat", {"messages": [{"role": "user", "content": "hi"}]}),
    ("embed", {"input": "hi"}),
    ("unload", {"model": "qwen4:latest"}),
]


@pytest.fixture()
def ollama():
    fake = MagicMock()
    for name in ("generate", "chat", "unload", "health", "generate_overview", "generate_followup"):
        setattr(fake, name, AsyncMock(return_value={"ok": True}))
    fake.embed = AsyncMock(return_value=[[0.1]])
    fake.embed_query = AsyncMock(return_value=None)
    fake.list_models = AsyncMock(return_value=[])
    fake.complete_query = AsyncMock(return_value=["sex code"])
    return fake


@pytest.fixture()
def client(ollama):
    store = MagicMock()
    store.search.return_value = {"results": []}
    store.suggest.return_value = []
    store.get_entity.return_value = {"iri": "x"}
    store.get_stats.return_value = {}
    store.list_kgs.return_value = {}
    store.search_triples.return_value = []
    tunnel = MagicMock()
    tunnel.is_alive.return_value = True
    overrides = app_main.app.dependency_overrides
    overrides[app_main.require_admin] = build_require_admin(TOKEN)
    app_main.ai_rate_limit._hits.clear()
    with (
        patch.object(app_main, "ollama", ollama),
        patch.object(app_main, "kg_store", store),
        patch.object(app_main, "tunnel", tunnel),
    ):
        yield TestClient(app_main.app)
    overrides.clear()
    app_main.ai_rate_limit._hits.clear()


@pytest.mark.parametrize(("name", "body"), PROTECTED)
def test_ollama_routes_need_admin_token(client: TestClient, ollama, name: str, body: dict) -> None:
    url = f"/api/ollama/{name}"
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
    getattr(ollama, name).assert_not_awaited()

    assert client.post(url, json=body, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert client.post(url, json=body, headers={"X-KG-Admin-Token": TOKEN}).status_code == 200


@pytest.mark.parametrize(("name", "body"), PROTECTED)
def test_ollama_routes_disabled_without_configured_token(client: TestClient, ollama, name: str, body: dict) -> None:
    app_main.app.dependency_overrides[app_main.require_admin] = build_require_admin("")
    r = client.post(f"/api/ollama/{name}", json=body, headers={"Authorization": "Bearer "})
    assert r.status_code == 503
    getattr(ollama, name).assert_not_awaited()


def test_frontend_routes_stay_open(client: TestClient) -> None:
    for url in (
        "/api/stats",
        "/api/search?q=sex",
        "/api/kgs",
        "/api/suggest?q=sex&ai=true",
        "/api/entity?iri=x",
        "/api/triples?q=sex",
        "/api/ollama/health",
        "/api/ollama/models",
    ):
        assert client.get(url).status_code == 200, url
    assert client.post("/api/ai/overview", json={"query": "sex"}).status_code == 200
    r = client.post("/api/ai/followup", json={"messages": [{"role": "user", "content": "sex"}]})
    assert r.status_code == 200


def test_ai_routes_share_a_rate_limit(client: TestClient, ollama) -> None:
    with patch.object(app_main.ai_rate_limit, "limit", 2):
        assert client.post("/api/ai/overview", json={"query": "a"}).status_code == 200
        msgs = {"messages": [{"role": "user", "content": "a"}]}
        assert client.post("/api/ai/followup", json=msgs).status_code == 200
        r = client.post("/api/ai/overview", json={"query": "a"})
        assert r.status_code == 429
        assert 1 <= int(r.headers["retry-after"]) <= 60
        assert ollama.generate_overview.await_count == 1
        assert client.get("/api/search?q=a").status_code == 200


def test_rate_limiter_is_per_client_and_window_slides() -> None:
    now = [0.0]
    app = FastAPI()
    app.get("/", dependencies=[Depends(RateLimiter(1, 60.0, clock=lambda: now[0]))])(lambda: "ok")
    a = TestClient(app, client=("10.0.0.1", 1))
    b = TestClient(app, client=("10.0.0.2", 1))
    assert [a.get("/").status_code, a.get("/").status_code, b.get("/").status_code] == [200, 429, 200]
    now[0] = 60.0
    assert a.get("/").status_code == 200


def test_tunnel_status_and_errors_hide_ssh_details() -> None:
    cfg = dataclasses.replace(
        app_main.settings,
        ssh_host="secret-host",
        ssh_port=59999,
        ssh_user="secret-user",
        ssh_password="pw",
        local_ollama_port=11439,
    )
    proc = MagicMock(returncode=255)
    proc.poll.return_value = 255
    proc.stderr.read.return_value = b"secret-user@secret-host: Permission denied (port 59999)"
    tunnel = SSHOllamaTunnel(cfg)
    with patch("app.tunnel.subprocess.Popen", return_value=proc), patch.object(tunnel, "_port_open", return_value=False):
        assert tunnel.start() is False
        exposed = repr(tunnel.status())
    assert "SSH tunnel failed" in exposed
    for secret in ("secret-host", "secret-user", "59999"):
        assert secret not in exposed


def test_env_example_has_only_placeholder_ssh_details() -> None:
    env = dotenv_values(Path(__file__).resolve().parent.parent / ".env.example")
    assert env["SSH_HOST"].endswith(".example.com")
    assert env["SSH_PORT"] == "22"
    assert env["SSH_USER"] == "your-ssh-user"
    assert not env["SSH_PASSWORD"]
