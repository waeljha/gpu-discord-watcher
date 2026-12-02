"""Plausibility filtering for GPU offers."""

from dataclasses import dataclass
import re

from config import Config


@dataclass(frozen=True)
class Offer:
    offer_id: str
    source: str
    title: str
    price_eur: float | None
    url: str
    model: str = ""
    details: str = ""


EXCLUDE_KEYWORDS = (
    "hs",
    "h.s",
    "panne",
    "defectueux",
    "défectueux",
    "pour piece",
    "pour pièce",
    "pour pieces",
    "pour pièces",
    "waterblock",
    "backplate",
    "boite vide",
    "boîte vide",
    "carton vide",
    "ventilateur seul",
    "ventirad",
    "pc gamer",
    "unite centrale",
    "unité centrale",
    "tour gamer",
    "config complète",
    "config complete",
    "geforce",
    "nvidia",
    "rtx",
    "recherche",
    "cherche ",
)


def detect_target_model(text: str) -> str | None:
    """Return 'RX 7800 XT', 'RX 6800 XT', or None if not a target card."""
    normalized = text.lower()
    if re.search(r"\b(?:rx\s*)?7800\s*xt\b", normalized):
        return "RX 7800 XT"
    if re.search(r"\b(?:rx\s*)?6800\s*xt\b", normalized):
        return "RX 6800 XT"
    return None


def parse_price_eur(text: str) -> float | None:
    """Extract the first plausible EUR price from a string."""
    cleaned = text.replace("\u202f", " ").replace("\xa0", " ")
    match = re.search(r"(\d[\d\s]{0,5}(?:[.,]\d{1,2})?)\s*(?:€|eur)", cleaned, re.IGNORECASE)
    if not match:
        return None
    raw_num = match.group(1).replace(" ", "").replace(",", ".")
    try:
        return float(raw_num)
    except ValueError:
        return None


def is_plausible_offer(offer: Offer, config: Config) -> tuple[bool, str, str | None]:
    """Check whether an offer matches target GPUs, avoids traps, and fits budget.

    Returns (is_valid, reason, detected_model).
    """
    combined = f"{offer.title} {offer.details}".strip()
    lowered = combined.lower()

    model = offer.model or detect_target_model(combined)
    if not model:
        return False, "modele non cible", None

    for kw in EXCLUDE_KEYWORDS:
        if kw in lowered:
            return False, f"mot-cle exclu ({kw})", model

    if offer.price_eur is None:
        return False, "prix introuvable", model

    if offer.price_eur < config.min_price_eur:
        return False, f"prix trop bas ({offer.price_eur:.0f} EUR < {config.min_price_eur:.0f})", model

    max_price = config.max_price_7800xt if model == "RX 7800 XT" else config.max_price_6800xt
    if offer.price_eur > max_price:
        return False, f"trop cher ({offer.price_eur:.0f} EUR > {max_price:.0f})", model

    return True, "ok", model
