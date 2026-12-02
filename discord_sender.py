"""Discord Webhook sender with rich embeds, rate-limit handling, price-drop badges, and health alerts."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from config import Config
from filters import DealAssessment, Offer
from storage import MarketContext

logger = logging.getLogger("gpu_watcher.discord")


def _post_discord_payload(webhook_url: str, payload: dict, max_retries: int = 3) -> bool:
    if not webhook_url:
        return False

    body = json.dumps(payload).encode("utf-8")
    for attempt in range(max_retries):
        req = Request(
            webhook_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "gpu-discord-watcher/2.0",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=12) as resp:
                if 200 <= resp.status < 300:
                    return True
        except HTTPError as exc:
            if exc.code == 429 and attempt < max_retries - 1:
                retry_after = 2.0
                try:
                    err_json = json.loads(exc.read().decode("utf-8", errors="replace"))
                    retry_after = float(err_json.get("retry_after", 2.0))
                except Exception:
                    hdr = exc.headers.get("Retry-After")
                    if hdr:
                        try:
                            retry_after = float(hdr)
                        except ValueError:
                            pass
                sleep_s = min(15.0, max(0.5, retry_after))
                logger.warning("[Discord] Rate-limit 429, nouvel essai dans %.1fs...", sleep_s)
                time.sleep(sleep_s)
                continue
            if exc.code in (500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            logger.error("[Discord] HTTP %d lors de l'envoi webhook: %s", exc.code, exc)
            return False
        except (URLError, TimeoutError, OSError) as exc:
            if attempt < max_retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            logger.error("[Discord] Échec réseau webhook: %s", exc)
            return False
    return False


def send_discord_alert(
    webhook_url: str,
    offer: Offer,
    model: str,
    *,
    assessment: DealAssessment | None = None,
    market_ctx: MarketContext | None = None,
    is_price_drop: bool = False,
    previous_price: float | None = None,
    config: Config | None = None,
) -> bool:
    """Post a rich formatted GPU offer embed to Discord via Webhook."""
    if not webhook_url:
        return False

    eff_price = offer.effective_price_eur
    if eff_price is not None:
        if is_price_drop and previous_price is not None:
            diff = previous_price - eff_price
            price_str = f"~~{previous_price:.2f} €~~ ➡️ **{eff_price:.2f} €** (-{diff:.0f} €)"
        elif offer.shipping_eur is not None and offer.shipping_eur > 0 and offer.price_eur is not None:
            price_str = f"**{eff_price:.2f} €** ({offer.price_eur:.2f} € + {offer.shipping_eur:.2f} € port)"
        elif offer.shipping_eur == 0.0:
            price_str = f"**{eff_price:.2f} €** (port gratuit)"
        else:
            price_str = f"**{eff_price:.2f} €**"
    else:
        price_str = "Prix inconnu"

    if market_ctx and market_ctx.is_record_low and market_ctx.previous_record_eur is not None:
        price_str += f"\n🏆 **RECORD BATTU** *(ex-min : {market_ctx.previous_record_eur:.0f} €)*"

    # Dynamic embed color & prefix
    if market_ctx and market_ctx.is_record_low:
        color = 0xFFD700  # Gold for All-Time Record Low
        prefix = f"🏆 [RECORD • {model}]"
    elif is_price_drop:
        color = 0x9B59B6  # Purple for price drop
        prefix = f"📉 [BAISSE DE PRIX • {model}]"
    elif assessment and assessment.verdict == "PRESQUE":
        color = 0xF1C40F  # Amber for near-budget
        prefix = f"👀 [À 2 DOIGTS • {model}]"
    elif assessment and assessment.verdict == "PEPITE":
        color = 0xFF6B35  # Vibrant orange/gold for super deals
        prefix = f"🔥 [{model}]"
    elif assessment and assessment.verdict == "TRES_BON":
        color = 0x2ECC71  # Emerald green
        prefix = f"✨ [{model}]"
    else:
        color = 0x3498DB if "6800" in model else 0x2ECC71
        prefix = f"[{model}]"

    source_val = f"{offer.source} ({offer.merchant})" if offer.merchant else offer.source
    if offer.temperature is not None:
        source_val += f" • 🌡️ {offer.temperature}°"

    fields: list[dict[str, object]] = [
        {"name": "💰 Prix", "value": price_str, "inline": True},
        {"name": "🏪 Source", "value": source_val, "inline": True},
    ]

    if assessment:
        fields.append(
            {
                "name": "📊 Évaluation",
                "value": f"{assessment.verdict_label}\nScore : **{assessment.score}/100**",
                "inline": True,
            }
        )
        if assessment.perf is not None:
            perf_val = f"**{assessment.perf.eur_per_fps:.2f} €/FPS** (~{assessment.perf.fps_1440p:.0f} FPS)"
            if assessment.perf.equivalent_note:
                perf_val += f"\n*{assessment.perf.equivalent_note}*"
            fields.append(
                {
                    "name": "⚡ Perf/Prix 1440p",
                    "value": perf_val,
                    "inline": True,
                }
            )
        if assessment.aib.brand or assessment.aib.series:
            fields.append(
                {
                    "name": "🛠️ Modèle Custom",
                    "value": assessment.aib.label,
                    "inline": True,
                }
            )
        fields.append(
            {
                "name": "🛡️ Confiance",
                "value": assessment.trust.summary,
                "inline": True,
            }
        )

    if offer.condition:
        fields.append({"name": "📦 État", "value": offer.condition, "inline": True})

    if offer.promo_code:
        fields.append({"name": "🎟️ Code Promo", "value": f"`{offer.promo_code}`", "inline": True})

    if market_ctx and market_ctx.new_vs_used_note:
        fields.append(
            {
                "name": "🧠 Comparateur Neuf vs Occasion",
                "value": market_ctx.new_vs_used_note,
                "inline": False,
            }
        )

    embed: dict[str, object] = {
        "title": f"{prefix} {offer.title[:190]}",
        "url": offer.url,
        "color": color,
        "fields": fields,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {
            "text": "GPU Watcher • Vérifie toujours l'annonce et le vendeur avant achat"
        },
    }

    if offer.image_url and offer.image_url.startswith(("https://", "http://")):
        embed["thumbnail"] = {"url": offer.image_url}

    # Ping on any valid deal in budget (BON, TRES_BON, PEPITE, Price Drop, Record) — silent on PRESQUE near-misses
    content = ""
    is_good_deal = (
        is_price_drop
        or (market_ctx is not None and market_ctx.is_record_low)
        or (assessment is None)
        or (assessment.verdict in ("PEPITE", "TRES_BON", "BON"))
    )
    if config and config.ping_on_super_deal and is_good_deal:
        uid = (config.discord_ping_user_id or "@everyone").strip()
        mention = uid if uid.startswith(("<@", "@")) else f"<@{uid}>"
        if assessment and assessment.verdict == "PEPITE":
            content = f"{mention} 🔥 **Pépite GPU détectée !**"
        elif is_price_drop:
            content = f"{mention} 📉 **Baisse de prix GPU !**"
        else:
            content = f"{mention} 🎯 **Bonne offre GPU dans ton budget !**"

    payload: dict[str, object] = {
        "username": "GPU Watcher FR",
        "embeds": [embed],
        "allowed_mentions": {"parse": ["everyone", "users"]},
    }
    if content:
        payload["content"] = content

    return _post_discord_payload(webhook_url, payload)


def send_startup_ping(
    webhook_url: str,
    max_6800xt: float,
    max_7800xt: float,
    config: Config | None = None,
) -> bool:
    """Send a startup confirmation message to Discord."""
    if not webhook_url:
        return False

    targets_desc = (
        config.targets_summary()
        if config
        else f"RX 6800 XT <= {max_6800xt:.0f} EUR | RX 7800 XT <= {max_7800xt:.0f} EUR"
    )
    sources_desc = ", ".join(config.enabled_sources) if config else "dealabs, hfr, ldlc, ebay"

    payload = {
        "username": "GPU Watcher FR",
        "embeds": [
            {
                "title": "🟢 GPU Watcher v2 démarré (Connecté)",
                "description": (
                    f"**Cibles actives :** {targets_desc}\n"
                    f"**Sources parallèles :** `{sources_desc}`\n"
                    "Suivi des **pépites Custom AIB**, **frais de port** et **baisses de prix** activé."
                ),
                "color": 0x2ECC71,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
    }
    return _post_discord_payload(webhook_url, payload)


def send_scan_summary(
    webhook_url: str,
    *,
    sources_ok: int,
    sources_total: int,
    raw_offers: int,
    sent_count: int,
    next_scan_seconds: int | None = None,
    config: Config | None = None,
) -> bool:
    """Send a compact status embed to Discord after each scan cycle."""
    if not webhook_url:
        return False

    if sent_count > 0:
        title = f"✅ Scan terminé — {sent_count} nouvelle(s) alerte(s) envoyée(s)"
        color = 0x2ECC71
    else:
        title = "🔄 Scan terminé — Aucune nouvelle offre dans le budget"
        color = 0x5865F2

    targets_desc = config.targets_summary() if config else "RX 6800 XT / RX 7800 XT"
    lines = [
        f"**Sources OK :** {sources_ok}/{sources_total} • **Annonces analysées :** {raw_offers}",
        f"**Cibles :** {targets_desc}",
    ]
    if next_scan_seconds and next_scan_seconds > 0:
        next_ts = int(time.time()) + int(next_scan_seconds)
        quiet_note = (
            f" • 🌙 Silence auto `{config.quiet_hours}`"
            if (config and config.quiet_hours)
            else ""
        )
        lines.append(f"⏳ **Prochain scan :** <t:{next_ts}:R> (à <t:{next_ts}:T>){quiet_note}")

    payload = {
        "username": "GPU Watcher FR",
        "embeds": [
            {
                "title": title,
                "description": "\n".join(lines),
                "color": color,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "footer": {"text": "GPU Watcher • Compte-rendu automatique de scan"},
            }
        ],
    }
    return _post_discord_payload(webhook_url, payload)


def send_daily_digest(
    webhook_url: str,
    digest_data: dict,
    config: Config | None = None,
) -> bool:
    """Send the 20:00 evening market recap embed to Discord."""
    if not webhook_url:
        return False

    count_24h = int(digest_data.get("count_24h") or 0)
    floors = digest_data.get("floors") or []
    top_deals = digest_data.get("top_deals") or []

    floor_lines = []
    for f in floors:
        w_low = f"{f['week_low']:.0f} €" if f.get("week_low") is not None else "—"
        floor_lines.append(
            f"• **{f['model']}** : Record **{f['all_time_low']:.0f} €** | 7j : {w_low} ({f['total_seen']} vues)"
        )
    floors_text = "\n".join(floor_lines) if floor_lines else "Pas encore d'historique enregistré."

    deal_lines = []
    for idx, d in enumerate(top_deals, start=1):
        ratio_txt = f" • {d['eur_per_fps']:.2f} €/FPS" if d.get("eur_per_fps") else ""
        deal_lines.append(
            f"{idx}. **[{d['model']}]** [{d['title'][:55]}]({d['url']}) — "
            f"**{d['price_eur']:.0f} €**{ratio_txt} *(Score {d['score']}/100)*"
        )
    deals_text = "\n".join(deal_lines) if deal_lines else "Aucune pépite enregistrée sur les dernières 24h."

    payload = {
        "username": "GPU Watcher FR",
        "embeds": [
            {
                "title": f"🌆 Bilan Quotidien GPU Watcher — {count_24h} offre(s) sur 24h",
                "description": (
                    f"Récapitulatif du marché sur tes cibles (**{config.targets_summary() if config else ''}**)."
                ),
                "color": 0x1ABC9C,
                "fields": [
                    {"name": "📉 Prix Planchers Observés", "value": floors_text, "inline": False},
                    {"name": "🏆 Meilleures Offres Récentes", "value": deals_text, "inline": False},
                ],
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "footer": {"text": "GPU Watcher • Rapport quotidien automatique de 20h"},
            }
        ],
    }
    return _post_discord_payload(webhook_url, payload)


def send_source_health_warning(webhook_url: str, source_name: str, failures: int, error: str) -> bool:
    """Notify Discord once if a source fails repeatedly (e.g., 5 consecutive failures)."""
    if not webhook_url:
        return False
    payload = {
        "username": "GPU Watcher FR",
        "embeds": [
            {
                "title": f"⚠️ Source dégradée : {source_name}",
                "description": (
                    f"La source **{source_name}** a échoué **{failures} fois de suite**.\n"
                    f"Dernière erreur : `{error[:220]}`\n"
                    "Les autres sources continuent de fonctionner normalement."
                ),
                "color": 0xE67E22,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
    }
    return _post_discord_payload(webhook_url, payload)
