"""Configuration loader for gpu-discord-watcher."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import os
import re


def _strip_inline_comment(raw_value: str) -> str:
    """Strip unquoted inline `# ...` comments while preserving URLs and quoted values."""
    val = raw_value.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1].strip()
    # Only treat ` #` (preceded by whitespace) as an inline comment so URLs with `#` stay intact
    match = re.search(r"\s+#", val)
    if match:
        val = val[: match.start()].strip()
    return val.strip('"').strip("'")


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        cleaned = _strip_inline_comment(value)
        if key and key not in os.environ:
            os.environ[key] = cleaned


def _parse_bool(val: str, default: bool = False) -> bool:
    if not val:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on", "oui")


@dataclass(frozen=True)
class GpuTarget:
    """Target GPU specification with price ceiling and matching regex."""

    name: str
    max_price_eur: float
    min_price_eur: float
    pattern: re.Pattern[str]


def build_gpu_pattern(model_name: str) -> re.Pattern[str]:
    """Build a safe regex for a GPU model name (distinguishing XT / XTX / GRE / Super / Ti / M)."""
    tokens = model_name.strip().lower().split()
    # Strip optional leading brand prefixes so "RX 7800 XT" matches "7800 XT" or "RX7800XT"
    optional_prefixes = {"amd", "radeon", "nvidia", "geforce", "intel", "arc"}
    core_tokens = [t for t in tokens if t not in optional_prefixes]
    if not core_tokens:
        core_tokens = tokens

    parts: list[str] = []
    for idx, tok in enumerate(core_tokens):
        escaped = re.escape(tok)
        if idx == 0 and tok in ("rx", "rtx", "gtx"):
            # Make 'rx' optional for Radeon numbers like 6800 XT / 7800 XT, required for RTX/GTX
            if tok == "rx":
                parts.append(r"(?:rx\s*)?")
            else:
                parts.append(rf"{escaped}\s*")
        else:
            parts.append(escaped)

    joined = r"\s*".join(p for p in parts if not p.endswith(r"\s*"))
    if parts and parts[0].endswith(r"\s*"):
        rest = r"\s*".join(parts[1:])
        joined = f"{parts[0]}{rest}" if rest else parts[0]

    # Negative lookahead prevents:
    # - "6800" matching "6800 XT", or "7900 XT" matching "7900 XTX"
    # - desktop cards matching laptop variants like "6800M" / "6800S"
    suffix_guard = r"(?!\s*(?:xtx|xt|gre|super|ti)\b)(?![ms]\b)"
    if core_tokens[-1] in ("xt", "xtx", "gre", "super", "ti"):
        # Still block "XT" from matching "XTX" or "Ti" from matching "Ti Super"
        if core_tokens[-1] == "xt":
            suffix_guard = r"(?!\s*xtx\b)(?![a-z0-9])"
        elif core_tokens[-1] == "ti":
            suffix_guard = r"(?!\s*super\b)(?![a-z0-9])"
        else:
            suffix_guard = r"(?![a-z0-9])"

    return re.compile(rf"\b{joined}{suffix_guard}", re.IGNORECASE)


def _parse_targets(
    min_price_eur: float,
    max_price_6800xt: float,
    max_price_7800xt: float,
    extra_targets_raw: str,
) -> tuple[GpuTarget, ...]:
    targets: dict[str, GpuTarget] = {}

    if max_price_7800xt > 0:
        targets["RX 7800 XT"] = GpuTarget(
            name="RX 7800 XT",
            max_price_eur=max_price_7800xt,
            min_price_eur=min_price_eur,
            pattern=build_gpu_pattern("RX 7800 XT"),
        )
    if max_price_6800xt > 0:
        targets["RX 6800 XT"] = GpuTarget(
            name="RX 6800 XT",
            max_price_eur=max_price_6800xt,
            min_price_eur=min_price_eur,
            pattern=build_gpu_pattern("RX 6800 XT"),
        )

    # Format: EXTRA_TARGETS="RX 7900 GRE:550, RX 6950 XT:490, RTX 4070 Super:540"
    if extra_targets_raw.strip():
        for entry in extra_targets_raw.split(","):
            entry = entry.strip()
            if not entry or ":" not in entry:
                continue
            raw_name, _, raw_price = entry.partition(":")
            name = " ".join(raw_name.strip().split())
            try:
                max_p = float(raw_price.strip())
            except ValueError:
                continue
            if name and max_p > 0:
                targets[name] = GpuTarget(
                    name=name,
                    max_price_eur=max_p,
                    min_price_eur=min_price_eur,
                    pattern=build_gpu_pattern(name),
                )

    # Sort longest/most specific names first (e.g. "RX 7900 XTX" before "RX 7900 XT")
    ordered = sorted(targets.values(), key=lambda t: len(t.name), reverse=True)
    return tuple(ordered)


DEFAULT_SOURCES = (
    "dealabs",
    "amazon_eu",
    "hfr",
    "ldlc",
    "topachat",
    "materielnet",
    "imap",
)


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
    # v2/v3 settings (all with sensible defaults for 100% backward compatibility)
    extra_targets_raw: str = ""
    discord_ping_user_id: str = ""
    ping_on_super_deal: bool = True
    heartbeat_on_run: bool = True
    super_deal_discount_pct: float = 12.0
    price_drop_alert_eur: float = 15.0
    include_shipping_in_max: bool = True
    enabled_sources: tuple[str, ...] = DEFAULT_SOURCES
    amazon_rss_urls: tuple[str, ...] = ()
    eu_strict_ship_fr: bool = True
    amazon_eu_shipping_buffer_eur: float = 5.5
    http_timeout_seconds: int = 15
    log_path: Path | None = None
    targets: tuple[GpuTarget, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.targets:
            computed = _parse_targets(
                self.min_price_eur,
                self.max_price_6800xt,
                self.max_price_7800xt,
                self.extra_targets_raw,
            )
            object.__setattr__(self, "targets", computed)

    def max_price_for(self, model: str) -> float | None:
        for t in self.targets:
            if t.name.lower() == model.lower():
                return t.max_price_eur
        if model == "RX 7800 XT":
            return self.max_price_7800xt
        if model == "RX 6800 XT":
            return self.max_price_6800xt
        return None

    def targets_summary(self) -> str:
        return " | ".join(f"{t.name} <= {t.max_price_eur:.0f} EUR" for t in self.targets)

    @classmethod
    def load(cls, base_dir: Path | None = None) -> "Config":
        root = base_dir or Path(__file__).resolve().parent
        _load_dotenv(root / ".env")

        min_price = float(os.getenv("MIN_PRICE_EUR", "200") or "200")
        max_6800 = float(os.getenv("MAX_PRICE_6800XT", "450") or "450")
        max_7800 = float(os.getenv("MAX_PRICE_7800XT", "530") or "530")
        extra_raw = os.getenv("EXTRA_TARGETS", "").strip()

        raw_sources = os.getenv("ENABLED_SOURCES", "").strip()
        if raw_sources:
            enabled_sources = tuple(
                s.strip().lower() for s in raw_sources.split(",") if s.strip()
            )
        else:
            enabled_sources = DEFAULT_SOURCES

        raw_amz_rss = os.getenv("AMAZON_RSS_URLS", "").strip()
        amazon_rss_urls = tuple(
            u.strip() for u in re.split(r"[,;]", raw_amz_rss) if u.strip()
        )

        return cls(
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
            check_interval_seconds=max(30, int(os.getenv("CHECK_INTERVAL_SECONDS", "300") or "300")),
            min_price_eur=min_price,
            max_price_6800xt=max_6800,
            max_price_7800xt=max_7800,
            imap_host=os.getenv("IMAP_HOST", "imap.gmail.com").strip() or "imap.gmail.com",
            imap_port=int(os.getenv("IMAP_PORT", "993") or "993"),
            imap_email=os.getenv("IMAP_EMAIL", "").strip(),
            imap_password=os.getenv("IMAP_PASSWORD", "").strip(),
            db_path=root / "seen_offers.db",
            extra_targets_raw=extra_raw,
            discord_ping_user_id=os.getenv("DISCORD_PING_USER_ID", "").strip(),
            ping_on_super_deal=_parse_bool(os.getenv("PING_ON_SUPER_DEAL", "true"), default=True),
            heartbeat_on_run=_parse_bool(os.getenv("DISCORD_HEARTBEAT_ON_RUN", "true"), default=True),
            super_deal_discount_pct=float(os.getenv("SUPER_DEAL_DISCOUNT_PCT", "12") or "12"),
            price_drop_alert_eur=float(os.getenv("PRICE_DROP_ALERT_EUR", "15") or "15"),
            include_shipping_in_max=_parse_bool(
                os.getenv("INCLUDE_SHIPPING_IN_MAX", "true"), default=True
            ),
            enabled_sources=enabled_sources,
            amazon_rss_urls=amazon_rss_urls,
            eu_strict_ship_fr=_parse_bool(os.getenv("EU_STRICT_SHIP_FR", "true"), default=True),
            amazon_eu_shipping_buffer_eur=float(
                os.getenv("AMAZON_EU_SHIPPING_BUFFER_EUR", "5.5") or "5.5"
            ),
            http_timeout_seconds=int(os.getenv("HTTP_TIMEOUT_SECONDS", "15") or "15"),
            log_path=root / "logs" / "watcher.log",
        )
