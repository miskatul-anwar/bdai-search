"""Application configuration loaded from .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    ssh_host: str
    ssh_port: int
    ssh_user: str
    ssh_password: str
    local_ollama_port: int
    remote_ollama_port: int
    ollama_model: str
    ollama_embed_model: str
    ollama_keep_alive: str
    kg_data_dir: Path
    db_path: Path
    embeddings_path: Path
    frontend_dist_dir: Path
    qdrant_url: str = ""
    qdrant_path: Path | None = None
    kg_admin_token: str = ""
    kg_admin_db_path: Path = PROJECT_ROOT / "data" / "kg_admin.db"

    @property
    def ollama_base_url(self) -> str:
        return f"http://127.0.0.1:{self.local_ollama_port}"


def _resolve_path(raw: str, default: str) -> Path:
    p = Path(raw or default)
    return p if p.is_absolute() else PROJECT_ROOT / p


def load_settings() -> Settings:
    return Settings(
        ssh_host=os.getenv("SSH_HOST", "").strip(),
        ssh_port=int(os.getenv("SSH_PORT", "22")),
        ssh_user=os.getenv("SSH_USER", "").strip(),
        ssh_password=os.getenv("SSH_PASSWORD", ""),
        local_ollama_port=int(os.getenv("LOCAL_OLLAMA_PORT", "11435")),
        remote_ollama_port=int(os.getenv("REMOTE_OLLAMA_PORT", "11434")),
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen4:latest").strip() or "qwen4:latest",
        ollama_embed_model=os.getenv("OLLAMA_EMBED_MODEL", "qwen3-embedding:8b").strip() or "qwen3-embedding:8b",
        ollama_keep_alive=os.getenv("OLLAMA_KEEP_ALIVE", "2m").strip() or "2m",
        kg_data_dir=_resolve_path(os.getenv("KG_DATA_DIR", ""), "data/kg"),
        db_path=_resolve_path(os.getenv("DB_PATH", ""), "data/entity_torch.db"),
        embeddings_path=_resolve_path(os.getenv("EMBEDDINGS_PATH", ""), "data/kg_embeddings.npz"),
        frontend_dist_dir=PROJECT_ROOT / "frontend" / "dist",
        qdrant_url=os.getenv("QDRANT_URL", "").strip(),
        qdrant_path=_resolve_path(os.environ["QDRANT_PATH"], "") if os.getenv("QDRANT_PATH") else None,
        kg_admin_token=os.getenv("KG_ADMIN_TOKEN", "").strip(),
        kg_admin_db_path=_resolve_path(os.getenv("KG_ADMIN_DB_PATH", ""), "data/kg_admin.db"),
    )


settings = load_settings()
