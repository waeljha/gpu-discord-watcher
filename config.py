"""Configuration loader for gpu-discord-watcher."""

from dataclasses import dataclass
from pathlib import Path
import os


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Config:
    discord_webhook_url: str
    check_interval_seconds: int
    min_price_eur: float
    max_price_6800xt: float
    max_price_7800xt: float
    imap_host: str
    imap_port: int
    imap_email: str
    imap_password: str
    db_path: Path

    @classmethod
    def load(cls, base_dir: Path | None = None) -> "Config":
        root = base_dir or Path(__file__).resolve().parent
        _load_dotenv(root / ".env")
        return cls(
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
            check_interval_seconds=int(os.getenv("CHECK_INTERVAL_SECONDS", "300")),
            min_price_eur=float(os.getenv("MIN_PRICE_EUR", "200")),
            max_price_6800xt=float(os.getenv("MAX_PRICE_6800XT", "450")),
            max_price_7800xt=float(os.getenv("MAX_PRICE_7800XT", "530")),
            imap_host=os.getenv("IMAP_HOST", "imap.gmail.com").strip(),
            imap_port=int(os.getenv("IMAP_PORT", "993")),
            imap_email=os.getenv("IMAP_EMAIL", "").strip(),
            imap_password=os.getenv("IMAP_PASSWORD", "").strip(),
            db_path=root / "seen_offers.db",
        )
