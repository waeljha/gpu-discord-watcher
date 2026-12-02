"""Configuration loader, Europe/Paris time helpers, and runtime overrides for gpu-discord-watcher."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import os
import re
from typing import Any

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment]


def _last_sunday(year: int, month: int) -> int:
    cal = calendar.monthcalendar(year, month)
    for week in reversed(cal):
        if week[calendar.SUNDAY] != 0:
            return week[calendar.SUNDAY]
    return 28


def now_paris(utc_now: datetime | None = None) -> datetime:
    """Return current datetime in Europe/Paris (works on Ubuntu GitHub Actions & Windows without tzdata)."""
    base_utc = utc_now or datetime.now(timezone.utc)
    if base_utc.tzinfo is None:
        base_utc = base_utc.replace(tzinfo=timezone.utc)
    else:
        base_utc = base_utc.astimezone(timezone.utc)

    if ZoneInfo is not None:
        try:
            return base_utc.astimezone(ZoneInfo("Europe/Paris"))
        except ZoneInfoNotFoundError:
            pass

    # Exact EU DST rule: last Sunday of March 01:00 UTC -> last Sunday of October 01:00 UTC
    y = base_utc.year
    dst_start = datetime(y, 3, _last_sunday(y, 3), 1, 0, tzinfo=timezone.utc)
    dst_end = datetime(y, 10, _last_sunday(y, 10), 1, 0, tzinfo=timezone.utc)
    offset_hours = 2 if dst_start <= base_utc < dst_end else 1
    return base_utc.astimezone(timezone(timedelta(hours=offset_hours)))


def _parse_hhmm(raw: str) -> int | None:
    """Parse 'HH:MM' or 'HHhMM' into minutes since midnight (0..1439)."""
    m = re.match(r"^\s*(\d{1,2})\s*[:hH]\s*(\d{1,2})?\s*$", raw)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2) or "0")
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh * 60 + mm


def is_quiet_time(quiet_window: str, dt: datetime | None = None) -> bool:
    """Check if `dt` (default: Europe/Paris now) falls inside `HH:MM-HH:MM` (e.g. '02:00-06:30')."""
    raw = quiet_window.strip()
    if not raw or raw.lower() in ("off", "none", "false", "0") or "-" not in raw:
        return False
    start_s, _, end_s = raw.partition("-")
    start_m = _parse_hhmm(start_s)
    end_m = _parse_hhmm(end_s)
    if start_m is None or end_m is None or start_m == end_m:
        return False

    cur = dt or now_paris()
    cur_m = cur.hour * 60 + cur.minute
    if start_m < end_m:
        return start_m <= cur_m < end_m
    # Cross-midnight window (e.g. 23:30-06:30)
    return cur_m >= start_m or cur_m < end_m


def is_digest_due(
    digest_time: str,
    last_digest_date: str,
    dt: datetime | None = None,
) -> tuple[bool, str]:
    """Return (should_send_digest, today_yyyy_mm_dd) for the evening recap in Europe/Paris."""
    raw = digest_time.strip()
    if not raw or raw.lower() in ("off", "none", "false", "0"):
        return False, ""
    target_m = _parse_hhmm(raw)
    if target_m is None:
        return False, ""

    cur = dt or now_paris()
    today_str = cur.strftime("%Y-%m-%d")
    if last_digest_date == today_str:
        return False, today_str

    cur_m = cur.hour * 60 + cur.minute
    # Trigger within a 90-minute window after target_m (e.g. 20:00..21:30) so a 15-min cron never misses
    if target_m <= cur_m <= min(1439, target_m + 90):
        return True, today_str
    return False, today_str


def _strip_inline_comment(raw_value: str) -> str:
    """Strip unquoted inline `# ...` comments while preserving URLs and quoted values."""
    val = raw_value.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1].strip()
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


def load_runtime_overrides(overrides_path: Path) -> dict[str, Any]:
    if not overrides_path.exists():
        return {}
    try:
        data = json.loads(overrides_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_runtime_overrides(overrides_path: Path, updates: dict[str, Any]) -> dict[str, Any]:
    current = load_runtime_overrides(overrides_path)
    current.update(updates)
    overrides_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return current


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
    optional_prefixes = {"amd", "radeon", "nvidia", "geforce", "intel", "arc"}
    core_tokens = [t for t in tokens if t not in optional_prefixes]
    if not core_tokens:
        core_tokens = tokens

    parts: list[str] = []
    for idx, tok in enumerate(core_tokens):
        escaped = re.escape(tok)
        if idx == 0 and tok in ("rx", "rtx", "gtx"):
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

    suffix_guard = r"(?!\s*(?:xtx|xt|gre|super|ti)\b)(?![ms]\b)"
    if core_tokens[-1] in ("xt", "xtx", "gre", "super", "ti"):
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
                # Case-insensitive replace if user overrides an existing target
                existing_key = next((k for k in targets if k.lower() == name.lower()), name)
                targets[existing_key] = GpuTarget(
                    name=existing_key,
                    max_price_eur=max_p,
                    min_price_eur=min_price_eur,
                    pattern=build_gpu_pattern(existing_key),
                )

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
    extra_targets_raw: str = ""
    discord_ping_user_id: str = "@everyone"
    ping_on_super_deal: bool = True
    heartbeat_on_run: bool = True
    quiet_hours: str = "off"
    daily_digest_time: str = "20:00"
    near_budget_eur: float = 25.0
    super_deal_discount_pct: float = 12.0
    price_drop_alert_eur: float = 15.0
    include_shipping_in_max: bool = True
    enabled_sources: tuple[str, ...] = DEFAULT_SOURCES
    amazon_rss_urls: tuple[str, ...] = ()
    eu_strict_ship_fr: bool = True
    amazon_eu_shipping_buffer_eur: float = 5.5
    http_timeout_seconds: int = 15
    discord_bot_token: str = ""
    discord_channel_id: int = 0
    overrides_path: Path | None = None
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
        overrides_file = root / "overrides.json"
        ov = load_runtime_overrides(overrides_file)

        min_price = float(ov.get("min_price_eur") or os.getenv("MIN_PRICE_EUR", "200") or "200")
        max_6800 = float(ov.get("max_price_6800xt") or os.getenv("MAX_PRICE_6800XT", "450") or "450")
        max_7800 = float(ov.get("max_price_7800xt") or os.getenv("MAX_PRICE_7800XT", "530") or "530")

        env_extra = os.getenv("EXTRA_TARGETS", "").strip()
        ov_extra = str(ov.get("extra_targets") or "").strip()
        extra_raw = ", ".join(p for p in (env_extra, ov_extra) if p)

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

        quiet_hours = str(ov.get("quiet_hours") or os.getenv("QUIET_HOURS", "off")).strip()
        daily_digest = str(
            ov.get("daily_digest_time") or os.getenv("DAILY_DIGEST_TIME", "20:00")
        ).strip()

        raw_chan = os.getenv("DISCORD_CHANNEL_ID", "0").strip()
        try:
            channel_id = int(raw_chan) if raw_chan else 0
        except ValueError:
            channel_id = 0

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
            discord_ping_user_id=os.getenv("DISCORD_PING_USER_ID", "@everyone").strip() or "@everyone",
            ping_on_super_deal=_parse_bool(os.getenv("PING_ON_SUPER_DEAL", "true"), default=True),
            heartbeat_on_run=_parse_bool(os.getenv("DISCORD_HEARTBEAT_ON_RUN", "true"), default=True),
            quiet_hours=quiet_hours,
            daily_digest_time=daily_digest,
            near_budget_eur=float(os.getenv("NEAR_BUDGET_EUR", "25") or "25"),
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
            discord_bot_token=os.getenv("DISCORD_BOT_TOKEN", "").strip(),
            discord_channel_id=channel_id,
            overrides_path=overrides_file,
            log_path=root / "logs" / "watcher.log",
        )
