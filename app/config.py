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
    ollama_keep_alive: str
    kg_data_dir: Path
    db_path: Path
    frontend_dist_dir: Path

    @property
    def ollama_base_url(self) -> str:
        return f"http://127.0.0.1:{self.local_ollama_port}"


def load_settings() -> Settings:
    kg_dir = Path(os.getenv("KG_DATA_DIR", "data/kg"))
    if not kg_dir.is_absolute():
        kg_dir = PROJECT_ROOT / kg_dir

    db_path = Path(os.getenv("DB_PATH", "data/entity_torch.db"))
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    return Settings(
        ssh_host=os.getenv("SSH_HOST", "").strip(),
        ssh_port=int(os.getenv("SSH_PORT", "22")),
        ssh_user=os.getenv("SSH_USER", "").strip(),
        ssh_password=os.getenv("SSH_PASSWORD", ""),
        local_ollama_port=int(os.getenv("LOCAL_OLLAMA_PORT", "11435")),
        remote_ollama_port=int(os.getenv("REMOTE_OLLAMA_PORT", "11434")),
        ollama_model=os.getenv("OLLAMA_MODEL", "flint:latest").strip() or "flint:latest",
        ollama_keep_alive=os.getenv("OLLAMA_KEEP_ALIVE", "2m").strip() or "2m",
        kg_data_dir=kg_dir,
        db_path=db_path,
        frontend_dist_dir=PROJECT_ROOT / "frontend" / "dist",
    )


settings = load_settings()
