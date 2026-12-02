"""Discord Webhook notification sender."""

import json
from urllib.error import URLError
from urllib.request import Request, urlopen

from filters import Offer


def send_discord_alert(webhook_url: str, offer: Offer, model: str) -> bool:
    """Post a formatted GPU offer embed to Discord via Webhook."""
    if not webhook_url:
        return False

    price_str = f"{offer.price_eur:.2f} EUR" if offer.price_eur is not None else "Prix inconnu"
    color = 0x2ECC71 if model == "RX 7800 XT" else 0x3498DB

    payload = {
        "username": "GPU Watcher FR",
        "embeds": [
            {
                "title": f"[{model}] {offer.title[:200]}",
                "url": offer.url,
                "color": color,
                "fields": [
                    {"name": "Prix", "value": price_str, "inline": True},
                    {"name": "Source", "value": offer.source, "inline": True},
                ],
                "footer": {"text": "Offre filtree automatiquement (verifie toujours le vendeur avant achat)"},
            }
        ],
    }

    req = Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "gpu-discord-watcher/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except (URLError, TimeoutError, OSError) as exc:
        print(f"[Discord] Echec envoi webhook: {exc}")
        return False


def send_startup_ping(webhook_url: str, max_6800xt: float, max_7800xt: float) -> bool:
    """Send a startup confirmation message to Discord."""
    if not webhook_url:
        return False

    payload = {
        "username": "GPU Watcher FR",
        "embeds": [
            {
                "title": "GPU Watcher demarre (Test OK)",
                "description": (
                    "Le bot est bien connecte a Discord !\n"
                    f"Cibles : **RX 6800 XT <= {max_6800xt:.0f} EUR** | "
                    f"**RX 7800 XT <= {max_7800xt:.0f} EUR**\n"
                    "Je vais maintenant scanner les annonces recentes (y compris celles de la veille pas encore vues)."
                ),
                "color": 0x95A5A6,
            }
        ],
    }

    req = Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "gpu-discord-watcher/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except (URLError, TimeoutError, OSError) as exc:
        print(f"[Discord] Echec message demarrage: {exc}")
        return False
