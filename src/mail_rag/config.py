"""Environment-backed settings for the local application."""

from __future__ import annotations

import getpass
import os
import platform
import shutil
from dataclasses import dataclass
from pathlib import Path


def _default_data_dir() -> Path:
    if platform.system() == "Darwin":
        return Path.home() / "Library" / "Application Support" / "mail-rag"
    return Path("/var/db/mail-rag")


_DATA_DIR = Path(os.getenv("MAIL_RAG_DATA_DIR", _default_data_dir()))
_DEFAULT_ARCHIVE = _DATA_DIR / "archive" if platform.system() == "Darwin" else Path("/var/db/mail-archive")
_DEFAULT_CODEX_RUNTIME_DIR = str(_DATA_DIR if platform.system() == "Darwin" else Path("/run/mail-rag"))
_DEFAULT_CODEX = shutil.which("codex") or str(Path.home() / ".local" / "bin" / "codex")
_DEFAULT_DSN = (
    f"host=/tmp dbname=mail_rag user={getpass.getuser()}"
    if platform.system() == "Darwin"
    else f"host=/var/run/postgresql dbname=mail_rag user={getpass.getuser()}"
)


@dataclass(frozen=True)
class Settings:
    """Resolved database, archive, OAuth, and local model settings.

    Values are read from environment variables when this module is imported.
    The frozen instance prevents code from changing configuration at runtime.

    Attributes:
        database_dsn: PostgreSQL connection string (``MAIL_RAG_DSN``).
        data_dir: Base directory for local application data.
        archive_root: Directory containing the raw Maildir archive.
        secrets_dir: Directory containing OAuth and application secrets.
        ui_token: Token required for local approval actions.
        llama_embeddings_url: OpenAI-compatible llama.cpp embeddings endpoint.
        embedding_model: Model identifier stored with generated vectors.
        embedding_dimensions: Required vector width.
        embedding_batch_size: Number of chunks sent per embedding request.
        gmail_quota_units_per_minute: Configured Gmail quota governor ceiling.
    """
    database_dsn: str = os.getenv("MAIL_RAG_DSN", _DEFAULT_DSN)
    data_dir: Path = _DATA_DIR
    archive_root: Path = Path(os.getenv("MAIL_RAG_ARCHIVE", _DEFAULT_ARCHIVE))
    secrets_dir: Path = Path(os.getenv("MAIL_RAG_SECRETS", _DATA_DIR / "secrets"))
    oauth_client_file: Path = Path(os.getenv("MAIL_RAG_OAUTH_CLIENT", _DATA_DIR / "secrets" / "google-oauth.json"))
    oauth_token_file: Path = Path(os.getenv("MAIL_RAG_OAUTH_TOKEN", _DATA_DIR / "secrets" / "google-token.json"))
    dovecot_password_file: Path = Path(os.getenv("MAIL_RAG_DOVECOT_PASSWORD", _DATA_DIR / "secrets" / "dovecot-login.txt"))
    ui_token: str = os.getenv("MAIL_RAG_UI_TOKEN", "")
    codex_socket: str = os.getenv("MAIL_RAG_CODEX_SOCKET", "/run/mail-rag/codex-control/app-server-control.sock")
    codex_runtime_dir: str = os.getenv("MAIL_RAG_CODEX_RUNTIME_DIR", _DEFAULT_CODEX_RUNTIME_DIR)
    codex_bin: str = os.getenv("MAIL_RAG_CODEX_BIN", _DEFAULT_CODEX)
    codex_model: str = os.getenv("MAIL_RAG_CODEX_MODEL", "gpt-6-luna")
    codex_timeout: float = float(os.getenv("MAIL_RAG_CODEX_TIMEOUT", "240"))
    llama_embeddings_url: str = os.getenv("MAIL_RAG_LLAMA_EMBEDDINGS_URL", "http://127.0.0.1:8080/v1/embeddings")
    embedding_model: str = os.getenv("MAIL_RAG_EMBEDDING_MODEL", "nomic-embed-text-v1.5")
    embedding_dimensions: int = int(os.getenv("MAIL_RAG_EMBEDDING_DIMENSIONS", "768"))
    embedding_timeout: float = float(os.getenv("MAIL_RAG_EMBEDDING_TIMEOUT", "120"))
    embedding_api_key: str = os.getenv("MAIL_RAG_EMBEDDING_API_KEY", "")
    embedding_batch_size: int = int(os.getenv("MAIL_RAG_EMBEDDING_BATCH_SIZE", "64"))
    gmail_quota_units_per_minute: int = int(os.getenv("MAIL_RAG_GMAIL_QUOTA_PER_MINUTE", "5400"))
    gmail_message_get_quota_units: int = int(os.getenv("MAIL_RAG_GMAIL_GET_QUOTA_UNITS", "20"))
    public_url: str = os.getenv("MAIL_RAG_PUBLIC_URL", "http://127.0.0.1:8787")


settings = Settings()
