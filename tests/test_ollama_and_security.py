"""Unit tests for OllamaClient, SSHOllamaTunnel safety, and SERVER.md security compliance."""

from __future__ import annotations

import glob
import json
import socket
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from dotenv import dotenv_values

from app.config import Settings
from app.ollama_client import OllamaClient
from app.tunnel import SSHOllamaTunnel

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _dummy_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        ssh_host="127.0.0.1",
        ssh_port=22,
        ssh_user="nobody",
        ssh_password="secret",
        local_ollama_port=11439,
        remote_ollama_port=11434,
        ollama_model="qwen4:latest",
        ollama_embed_model="qwen3-embedding:8b",
        ollama_keep_alive="2m",
        kg_data_dir=tmp_path,
        db_path=tmp_path / "dummy.db",
        embeddings_path=tmp_path / "dummy_emb.npz",
        frontend_dist_dir=tmp_path / "dist",
    )
    base.update(overrides)
    return Settings(**base)


@pytest.mark.parametrize(
    ("raw", "prefix", "expected"),
    [
        ('["Sex name", "Sex code", "Sex"]', "Sex", ["Sex name", "Sex code"]),
        ('```json\n["ADM1 division", "ADM2 district"]\n```', "ADM", ["ADM1 division", "ADM2 district"]),
        ("- First item\n2. Second item\n* Sex", "Sex", ["First item", "Second item"]),
        ("", "ADM", []),
        ("[]", "ADM", []),
        ('[", toilet type", "sanitary,", ","]', "sanit", ["toilet type", "sanitary"]),
    ],
)
def test_parse_suggestions(raw: str, prefix: str, expected: list[str]) -> None:
    assert OllamaClient._parse_suggestions(raw, prefix) == expected


@pytest.mark.asyncio
async def test_generate_retries_without_think_on_http_400(tmp_path: Path) -> None:
    cfg = _dummy_settings(tmp_path)
    tunnel = MagicMock()
    tunnel.ensure_connected.return_value = True
    client = OllamaClient(cfg, tunnel)

    sent_payloads: list[dict] = []

    req = httpx.Request("POST", f"{cfg.ollama_base_url}/api/generate")
    resp_400 = httpx.Response(400, json={"error": "model does not support thinking"}, request=req)
    resp_200 = httpx.Response(200, json={"response": "OK from fallback"}, request=req)

    async def fake_post(url: str, json: dict):
        sent_payloads.append(dict(json))
        return resp_400 if len(sent_payloads) == 1 else resp_200

    mock_http = AsyncMock()
    mock_http.post.side_effect = fake_post
    mock_http.__aenter__.return_value = mock_http
    mock_http.__aexit__.return_value = None

    with patch("app.ollama_client.httpx.AsyncClient", return_value=mock_http):
        out = await client.generate(prompt="hello", think=False)

    assert out["response"] == "OK from fallback"
    assert len(sent_payloads) == 2
    assert "think" in sent_payloads[0]
    assert "think" not in sent_payloads[1]


def test_tunnel_fails_cleanly_without_credentials(tmp_path: Path) -> None:
    cfg = _dummy_settings(tmp_path, ssh_host="", ssh_user="", ssh_password="")
    tunnel = SSHOllamaTunnel(cfg)
    assert tunnel.start() is False
    assert tunnel.last_error is not None and "credentials" in tunnel.last_error.lower()
    assert not glob.glob("/tmp/et_ssh_*")


def test_tunnel_fails_cleanly_when_port_in_use(tmp_path: Path) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    occupied_port = sock.getsockname()[1]
    try:
        cfg = _dummy_settings(tmp_path, local_ollama_port=occupied_port)
        tunnel = SSHOllamaTunnel(cfg)
        assert tunnel.start() is False
        assert tunnel.last_error is not None and "already in use" in tunnel.last_error.lower()
        assert not glob.glob("/tmp/et_ssh_*")
    finally:
        sock.close()


def test_env_is_gitignored() -> None:
    proc = subprocess.run(
        ["git", "check-ignore", ".env"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, ".env MUST be gitignored!"


def test_no_secrets_or_forbidden_server_ops_in_source() -> None:
    env_vals = dotenv_values(PROJECT_ROOT / ".env")
    pw = (env_vals.get("SSH_PASSWORD") or "").strip()

    forbidden_tokens = [
        "/api/pull",
        "/api/delete",
        "/api/create",
        "/api/copy",
        "authorized_keys",
        "ssh-copy-id",
        "ollama rm",
        "ollama pull",
        "docker system prune",
    ]
    if pw:
        forbidden_tokens.append(pw)

    scan_paths: list[Path] = []
    for sub in ("app", "scripts", "frontend/src"):
        root = PROJECT_ROOT / sub
        if root.exists():
            scan_paths.extend(p for p in root.rglob("*") if p.is_file() and p.suffix in {".py", ".ts", ".tsx", ".js", ".css", ".html"})
    for extra in ("pyproject.toml", "README.md", ".env.example"):
        p = PROJECT_ROOT / extra
        if p.exists():
            scan_paths.append(p)

    violations: list[str] = []
    for path in scan_paths:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for tok in forbidden_tokens:
            if tok in text:
                label = "<SSH_PASSWORD>" if tok == pw else tok
                violations.append(f"{path.relative_to(PROJECT_ROOT)} contains {label}")

    assert not violations, "Security / SERVER.md violations:\n" + "\n".join(violations)


def test_split_answer_and_followups_parses_section_and_fallbacks() -> None:
    raw = (
        "Chittagong is an administrative division in Bangladesh.\n\n"
        "FOLLOW_UPS:\n"
        "- What districts belong to Chittagong?\n"
        "2. Which datasets cover Chittagong\n"
        "* How is ADM2 linked to ADM1?"
    )
    answer, follow_ups = OllamaClient._split_answer_and_followups(raw, [])
    assert answer == "Chittagong is an administrative division in Bangladesh."
    assert follow_ups == [
        "What districts belong to Chittagong?",
        "Which datasets cover Chittagong?",
        "How is ADM2 linked to ADM1?",
    ]

    # Fallback when FOLLOW_UPS section is omitted
    ans2, fu2 = OllamaClient._split_answer_and_followups(
        "Electricity dataset summary.",
        [{"label": "HouseByAdm5ResElectricity", "kind": "Dataset"}],
    )
    assert ans2 == "Electricity dataset summary."
    assert len(fu2) == 2 and all(q.endswith("?") for q in fu2)


class FakeServer:
    """The parts of the shared server that matter for loading and unloading."""

    def __init__(self) -> None:
        self.loaded: dict[str, float] = {}  # model -> seconds it stays loaded

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            models = [
                # Nanoseconds and a zone, as the real server writes it.
                {"name": m, "expires_at": f"2026-12-24T19:{20 + int(s) // 60}:{int(s) % 60:02}.303597150+06:00"}
                for m, s in self.loaded.items()
            ]
            return httpx.Response(200, json={"models": models}, headers={"Date": "Thu, 24 Dec 2026 13:20:00 GMT"})
        body = json.loads(request.content)
        if body["keep_alive"] == 0:
            self.loaded.pop(body["model"], None)
        else:
            self.loaded[body["model"]] = 120
        return httpx.Response(200, json={"response": "ok"})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "after", "stays"),
    [
        ({}, {}, False),  # loaded by us alone
        ({"qwen4:latest": 200}, {}, True),  # someone was using it already
        ({}, {"qwen4:latest": 290}, True),  # someone started using it after us
    ],
)
async def test_only_unloads_a_model_nobody_else_uses(tmp_path: Path, monkeypatch, before, after, stays) -> None:
    server = FakeServer()
    real = httpx.AsyncClient
    monkeypatch.setattr(
        "app.ollama_client.httpx.AsyncClient", lambda **kw: real(transport=httpx.MockTransport(server), **kw)
    )
    client = OllamaClient(_dummy_settings(tmp_path), MagicMock())
    server.loaded.update(before)
    await client.generate(prompt="a")
    await client.generate(prompt="b")
    server.loaded.update(after)
    result = await client.unload()
    assert ("qwen4:latest" in server.loaded) is stays
    assert result["unloaded"] is not stays


@pytest.mark.asyncio
async def test_does_not_unload_a_model_it_never_used(tmp_path: Path) -> None:
    result = await OllamaClient(_dummy_settings(tmp_path), MagicMock()).unload()
    assert result["unloaded"] is False
