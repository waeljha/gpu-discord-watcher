"""Plausibility filtering, contextual price parsing, AIB tiering, and deal scoring."""

from __future__ import annotations

from dataclasses import dataclass
import re

from benchmarks import PerfMetrics, compute_perf_metrics
from config import Config, GpuTarget, build_gpu_pattern


@dataclass(frozen=True)
class Offer:
    offer_id: str
    source: str
    title: str
    price_eur: float | None
    url: str
    model: str = ""
    details: str = ""
    shipping_eur: float | None = None
    image_url: str = ""
    merchant: str = ""
    condition: str = ""
    location: str = ""
    temperature: int | None = None
    promo_code: str = ""

    @property
    def effective_price_eur(self) -> float | None:
        if self.price_eur is None:
            return None
        if self.shipping_eur is not None and self.shipping_eur > 0:
            return round(self.price_eur + self.shipping_eur, 2)
        return self.price_eur


@dataclass(frozen=True)
class AibInfo:
    brand: str
    series: str
    tier: str  # "S", "A", "B", or ""

    @property
    def label(self) -> str:
        parts = [p for p in (self.brand, self.series) if p]
        base = " ".join(parts) if parts else "Modèle standard / Référence"
        return f"{base} (Tier {self.tier})" if self.tier else base


@dataclass(frozen=True)
class TrustInfo:
    level: str  # "HIGH", "NORMAL", "WARN"
    badge: str
    notes: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        if not self.notes:
            return self.badge
        return f"{self.badge} ({', '.join(self.notes[:3])})"


@dataclass(frozen=True)
class DealAssessment:
    is_valid: bool
    reason: str
    model: str | None
    effective_price: float | None = None
    max_price: float | None = None
    discount_eur: float = 0.0
    discount_pct: float = 0.0
    score: int = 0  # 0..100
    verdict: str = ""  # "PEPITE", "TRES_BON", "BON", "PRESQUE", or ""
    verdict_label: str = ""
    is_near_miss: bool = False
    aib: AibInfo = AibInfo("", "", "")
    perf: PerfMetrics | None = None
    trust: TrustInfo = TrustInfo("NORMAL", "🔎 Standard")


# Vintage / mobile traps removed prior to target GPU matching
_RETRO_OR_MOBILE_NOISE = re.compile(
    r"\b(?:geforce|nvidia)\s*(?:fx\s*|go\s*)?6800(?:\s*(?:xt|gt|ultra|gs|le))?\b",
    re.IGNORECASE,
)

# Default targets when detect_target_model() is called standalone without Config
_DEFAULT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("RX 7800 XT", build_gpu_pattern("RX 7800 XT")),
    ("RX 6800 XT", build_gpu_pattern("RX 6800 XT")),
)

# Word-boundary regexes prevent false rejections like "RoHS", "backplate métal",
# "carte très recherchée", or multi-item HFR sales mentioning an RTX card alongside an RX card.
_TITLE_ONLY_EXCLUSIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("annonce déjà vendue/expirée", re.compile(r"\[\s*(?:vendu|vendue|termine|terminé|clos|annule|annulé|abgelaufen|agotado|scaduto|expired)\s*\]|\bvendu[es]?\b\s*!?", re.IGNORECASE)),
    ("annonce de recherche ([ACH]/[RECH])", re.compile(r"\[\s*(?:ach|rech|ech|suche)\s*\]|(?:^|\b)(?:je\s+)?(?:cherche|recherche|ach[eè]te|suche)\s+(?:une?\s+|des?\s+|eine?\s+)?(?:carte|gpu|rx|radeon|rtx|grafikkarte)", re.IGNORECASE)),
    ("échange ou retrait local uniquement", re.compile(r"\b[eé]change\s+(?:uniquement|seul)\b|\bnur\s+abholung\b|\blokal\s+abholung\b", re.IGNORECASE)),
)

_FULL_TEXT_EXCLUSIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("carte HS / en panne", re.compile(r"\b(?:h\.?s\.?|en\s+panne|d[eé]fectueu(?:x|se)|artefacts?|[eé]cran\s+noir|ne\s+d[eé]marre\s+(?:pas|plus)|court[- ]circuit|non\s+fonctionnel(?:le)?|defekt|bastler(?:ware)?|f[uü]r\s+bastler|defectuos[ao]|averiad[ao]|difettos[ao]|guast[ao]|not\s+working|broken)\b", re.IGNORECASE)),
    ("pour pièces / non testée", re.compile(r"\b(?:pour\s+pi[eè]ces?|vendu[es]?\s+en\s+l'[eé]tat|non\s+test[eé]e?s?|sans\s+garantie\s+de\s+fonctionnement|ersatzteil(?:spender)?|para\s+piezas|per\s+pezzi|for\s+parts|untested)\b", re.IGNORECASE)),
    ("waterblock / refroidissement seul", re.compile(r"\bwaterblock\b|\bwasserk[uü]hler\b|\bbackplate\s+seule?\b|\bventilateur(?:s)?\s+(?:seul|de\s+remplacement)\b|\bradiateur\s+seul\b|\bcooler\s+only\b", re.IGNORECASE)),
    ("boîte / carton vide", re.compile(r"\b(?:bo[iî]te|carton|emballage)\s+(?:vide|seul|d'origine\s+seul)\b|\bsans\s+(?:la\s+)?carte\s+graphique\b|\b(?:nur|leere?)\s+(?:ovp|verpackung|karton)\b|\bleerkarton\b|\bsolo\s+(?:caja|scatola)\b|\bcaja\s+vac[ií]a\b|\bscatola\s+vuota\b|\b(?:empty\s+box|box\s+only)\b", re.IGNORECASE)),
    ("accessoire seul (support/câble/riser)", re.compile(r"^\s*(?:support|riser|c[aâ]ble|adaptateur|gpu[- ]halterung)\s+(?:gpu|carte|pcie|vertical)\b", re.IGNORECASE)),
    ("PC complet / Unité centrale", re.compile(r"\b(?:pc\s+(?:gamer|complet|fixe|mont[eé]|bureau)|unit[eé]\s+centrale|tour\s+(?:gamer|compl[eè]te)|config(?:uration)?\s+(?:gamer|compl[eè]te)|komplett[- ]?pc|gaming[- ]?pc|pc\s+completo|ordenador\s+(?:gaming|completo))\b", re.IGNORECASE)),
    ("PC portable / GPU mobile", re.compile(r"\b(?:pc\s+portable|ordinateur\s+portable|laptop|notebook|port[aá]til|portatile|egpu\s+bo[iî]tier\s+seul)\b", re.IGNORECASE)),
    ("carte rétro GeForce 6800 (AGP/256Mo)", re.compile(r"\b(?:geforce|nvidia)\s*(?:fx\s*)?6800\b|\b(?:agp\s*8x|128\s*mo|256\s*mo|512\s*mo|256\s*mb)\b", re.IGNORECASE)),
    ("abonnement / prix mensuel", re.compile(r"\b\d+\s*(?:€|eur)\s*/\s*(?:mois|monat|mes|mese)\b|\bpar\s+mois\b|\ben\s+location\b", re.IGNORECASE)),
)

# AIB Brand detection
_BRANDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Sapphire", re.compile(r"\bsapphire\b", re.IGNORECASE)),
    ("PowerColor", re.compile(r"\bpower\s*color\b", re.IGNORECASE)),
    ("XFX", re.compile(r"\bxfx\b", re.IGNORECASE)),
    ("ASUS", re.compile(r"\basus\b", re.IGNORECASE)),
    ("MSI", re.compile(r"\bmsi\b", re.IGNORECASE)),
    ("Gigabyte", re.compile(r"\bgigabyte\b|\baorus\b", re.IGNORECASE)),
    ("ASRock", re.compile(r"\basrock\b", re.IGNORECASE)),
    ("Acer", re.compile(r"\bacer\b", re.IGNORECASE)),
    ("AMD", re.compile(r"\b(?:amd\s+reference|mba|founders|radeon\s+edition)\b", re.IGNORECASE)),
)

# Cooling line & Tier classification
_SERIES_TIERS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("Nitro+", "S", re.compile(r"\bnitro\s*\+?\b", re.IGNORECASE)),
    ("Toxic", "S", re.compile(r"\btoxic\b", re.IGNORECASE)),
    ("Red Devil", "S", re.compile(r"\bred\s+devil\b", re.IGNORECASE)),
    ("Liquid Devil", "S", re.compile(r"\bliquid\s+devil\b", re.IGNORECASE)),
    ("MERC 319", "S", re.compile(r"\bmerc\s*319\b", re.IGNORECASE)),
    ("ROG Strix", "S", re.compile(r"\b(?:rog\s+)?strix\b", re.IGNORECASE)),
    ("TUF Gaming", "S", re.compile(r"\btuf\b", re.IGNORECASE)),
    ("Taichi", "S", re.compile(r"\btaichi\b", re.IGNORECASE)),
    ("Aorus Master", "S", re.compile(r"\baorus\s*(?:master|elite)?\b", re.IGNORECASE)),
    ("Gaming Z Trio", "S", re.compile(r"\bgaming\s+[xz]\s+trio\b", re.IGNORECASE)),
    ("Pulse", "A", re.compile(r"\bpulse\b", re.IGNORECASE)),
    ("Pure", "A", re.compile(r"\bpure\b", re.IGNORECASE)),
    ("Hellhound", "A", re.compile(r"\bhellhound\b", re.IGNORECASE)),
    ("QICK 319", "A", re.compile(r"\bqick\s*319\b", re.IGNORECASE)),
    ("Phantom Gaming", "A", re.compile(r"\bphantom\s+gaming\b", re.IGNORECASE)),
    ("Steel Legend", "A", re.compile(r"\bsteel\s+legend\b", re.IGNORECASE)),
    ("Gaming OC", "A", re.compile(r"\bgaming\s+oc\b", re.IGNORECASE)),
    ("Predator BiFrost", "A", re.compile(r"\b(?:predator|bifrost)\b", re.IGNORECASE)),
    ("SWFT", "B", re.compile(r"\bswft\s*\d*\b", re.IGNORECASE)),
    ("Fighter", "B", re.compile(r"\bfighter\b", re.IGNORECASE)),
    ("Red Dragon", "B", re.compile(r"\bred\s+dragon\b", re.IGNORECASE)),
    ("Challenger", "B", re.compile(r"\bchallenger\b", re.IGNORECASE)),
    ("Dual", "B", re.compile(r"\bdual\b", re.IGNORECASE)),
    ("Mech", "B", re.compile(r"\bmech\s*(?:2x)?\b", re.IGNORECASE)),
)


def detect_aib_info(text: str) -> AibInfo:
    """Detect GPU board partner (AIB) brand, custom model, and cooling tier."""
    brand = ""
    for b_name, b_pat in _BRANDS:
        if b_pat.search(text):
            brand = b_name
            break

    series = ""
    tier = ""
    for s_name, s_tier, s_pat in _SERIES_TIERS:
        if s_pat.search(text):
            series = s_name
            tier = s_tier
            break

    # Infer brand from exclusive series if brand wasn't written explicitly
    if not brand and series:
        inferred = {
            "Nitro+": "Sapphire",
            "Toxic": "Sapphire",
            "Pulse": "Sapphire",
            "Pure": "Sapphire",
            "Red Devil": "PowerColor",
            "Liquid Devil": "PowerColor",
            "Hellhound": "PowerColor",
            "Fighter": "PowerColor",
            "Red Dragon": "PowerColor",
            "MERC 319": "XFX",
            "QICK 319": "XFX",
            "SWFT": "XFX",
            "ROG Strix": "ASUS",
            "TUF Gaming": "ASUS",
            "Taichi": "ASRock",
            "Phantom Gaming": "ASRock",
            "Steel Legend": "ASRock",
            "Challenger": "ASRock",
            "Aorus Master": "Gigabyte",
            "Gaming Z Trio": "MSI",
            "Mech": "MSI",
            "Predator BiFrost": "Acer",
        }
        brand = inferred.get(series, "")

    return AibInfo(brand=brand, series=series, tier=tier)


def detect_target_model(
    text: str, targets: tuple[GpuTarget, ...] | None = None
) -> str | None:
    """Return the matched target GPU canonical name, or None if not a target card."""
    cleaned = _RETRO_OR_MOBILE_NOISE.sub(" ", text)
    if targets:
        for target in targets:
            if target.pattern.search(cleaned):
                return target.name
        return None

    for name, pat in _DEFAULT_PATTERNS:
        if pat.search(cleaned):
            return name
    return None


# Matches:
# 1) 449,99 € | 1 250 € | 449€95 | 449 € 95 | 450 EUR
# 2) € 449.99 | EUR 449,99
_PRICE_AFTER_SYM = re.compile(
    r"(?<![-\w])(\d{1,2}(?:\s?\d{3})|\d{1,4})(?:[.,](\d{1,2}))?\s*(?:€|eur\b)(?:\s*(\d{2})\b)?",
    re.IGNORECASE,
)
_PRICE_BEFORE_SYM = re.compile(
    r"(?:€|eur)\s*(\d{1,2}(?:\s?\d{3})|\d{1,4})(?:[.,](\d{1,2}))?",
    re.IGNORECASE,
)
_HFR_COLLOQUIAL_PRICE = re.compile(
    r"(?<![-\w])(\d{3,4})\s*(?:€|eur|e)?\s*(?:fdp\s*(?:in|out)|in\b|out\b)",
    re.IGNORECASE,
)
_DISCOUNT_CONTEXT = re.compile(
    r"(?:-\s*$|[eé]conomisez\s*$|remise(?:\s+de)?\s*$|code(?:\s+\w+)?\s*-?\s*$|fdp\s*:?\s*$|port\s*:?\s*$|livraison\s*(?:[aà]|de|:)?\s*$|\+\s*$)",
    re.IGNORECASE,
)


def _extract_price_candidates(text: str, allow_hfr_shorthand: bool = False) -> list[tuple[float, bool]]:
    """Return list of (price_value, is_likely_discount_or_shipping)."""
    cleaned = text.replace("\u202f", " ").replace("\xa0", " ")
    candidates: list[tuple[int, float, bool]] = []

    for m in _PRICE_AFTER_SYM.finditer(cleaned):
        int_part = m.group(1).replace(" ", "")
        dec_part = m.group(2) or m.group(3) or "0"
        if len(dec_part) == 1:
            dec_part = dec_part + "0"
        try:
            val = float(f"{int_part}.{dec_part}")
        except ValueError:
            continue
        prefix = cleaned[max(0, m.start() - 28) : m.start()]
        has_minus = m.start() > 0 and cleaned[m.start() - 1] == "-"
        is_noise = has_minus or bool(_DISCOUNT_CONTEXT.search(prefix))
        candidates.append((m.start(), val, is_noise))

    for m in _PRICE_BEFORE_SYM.finditer(cleaned):
        int_part = m.group(1).replace(" ", "")
        dec_part = m.group(2) or "0"
        try:
            val = float(f"{int_part}.{dec_part}")
        except ValueError:
            continue
        prefix = cleaned[max(0, m.start() - 28) : m.start()]
        is_noise = bool(_DISCOUNT_CONTEXT.search(prefix))
        candidates.append((m.start(), val, is_noise))

    if allow_hfr_shorthand:
        for m in _HFR_COLLOQUIAL_PRICE.finditer(cleaned):
            try:
                val = float(m.group(1))
            except ValueError:
                continue
            candidates.append((m.start(), val, False))

    candidates.sort(key=lambda item: item[0])
    return [(val, is_noise) for _, val, is_noise in candidates]


def parse_price_eur(text: str, allow_hfr_shorthand: bool = False) -> float | None:
    """Extract the best plausible EUR product price from a string, skipping coupon/shipping amounts."""
    candidates = _extract_price_candidates(text, allow_hfr_shorthand=allow_hfr_shorthand)
    if not candidates:
        return None
    # First prefer non-discount/non-shipping prices >= 50 EUR (typical hardware range)
    for val, is_noise in candidates:
        if not is_noise and val >= 50:
            return val
    # Next any non-noise price
    for val, is_noise in candidates:
        if not is_noise:
            return val
    return candidates[0][0]


def extract_contextual_price(
    text: str,
    model_name: str,
    targets: tuple[GpuTarget, ...] | None = None,
    allow_hfr_shorthand: bool = True,
) -> float | None:
    """Extract price closest to the target GPU mention (crucial for multi-item forum posts)."""
    pat = None
    if targets:
        for t in targets:
            if t.name.lower() == model_name.lower():
                pat = t.pattern
                break
    if pat is None:
        pat = build_gpu_pattern(model_name)

    match = pat.search(text)
    if not match:
        return parse_price_eur(text, allow_hfr_shorthand=allow_hfr_shorthand)

    # 1. Check the exact same line as the GPU mention
    line_start = text.rfind("\n", 0, match.start()) + 1
    line_end = text.find("\n", match.end())
    if line_end == -1:
        line_end = len(text)
    same_line = text[line_start:line_end]
    line_price = parse_price_eur(same_line, allow_hfr_shorthand=allow_hfr_shorthand)
    if line_price is not None and line_price >= 80:
        return line_price

    # 2. Check tight window around mention (preferring text right after the GPU name)
    after_window = text[match.start() : min(len(text), match.end() + 160)]
    after_price = parse_price_eur(after_window, allow_hfr_shorthand=allow_hfr_shorthand)
    if after_price is not None and after_price >= 80:
        return after_price

    around_window = text[max(0, match.start() - 100) : min(len(text), match.end() + 180)]
    around_price = parse_price_eur(around_window, allow_hfr_shorthand=allow_hfr_shorthand)
    if around_price is not None and around_price >= 80:
        return around_price

    return parse_price_eur(text, allow_hfr_shorthand=allow_hfr_shorthand)


_PRO_SOURCES = (
    "dealabs",
    "deals europe",
    "amazon europe",
    "ldlc",
    "topachat",
    "materiel.net",
)

_TRUST_RED_FLAGS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("paiement entre proches exigé", re.compile(r"\bpaypal\s+(?:entre\s+proches|amis|famille|gift)\b|\bsans\s+frais\s+paypal\b", re.I)),
    ("virement/mandat risqué", re.compile(r"\b(?:virement\s+(?:uniquement|obligatoire|instantan[eé]\s+uniquement)|western\s+union|pcs\b|transcash|mandat\s+cash)\b", re.I)),
    ("refus paiement sécurisé", re.compile(r"\b(?:pas\s+de\s+paiement\s+(?:leboncoin|lbc|s[eé]curis[eé])|hors\s+(?:plateforme|leboncoin))\b", re.I)),
    ("sans facture", re.compile(r"\bsans\s+facture\b|\bfacture\s+perdue\b", re.I)),
)

_TRUST_POSITIVES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("facture fournie", re.compile(r"\bavec\s+facture\b|\bfacture\s+(?:fournie|pr[eé]sente|dispo(?:nible)?|d'achat)\b", re.I)),
    ("sous garantie", re.compile(r"\bsous\s+garantie\b|\bgarantie\s+(?:constructeur|jusqu'|encore|\d+\s*(?:ans?|mois))\b", re.I)),
    ("boîte complète", re.compile(r"\bbo[iî]te\s+(?:compl[eè]te|d'origine|fournie)\b|\bbundle\s+complet\b", re.I)),
    ("jamais miné", re.compile(r"\bjamais\s+(?:min[eé]|servi\s+pour\s+min|overclock)\b", re.I)),
    ("test / paiement sécurisé", re.compile(r"\b(?:test\s+possible|essai\s+possible|paiement\s+(?:leboncoin|s[eé]curis[eé])|remise\s+en\s+main\s+propre)\b", re.I)),
)


def analyze_trust(
    offer: Offer,
    effective_price: float,
    max_price: float,
) -> TrustInfo:
    """Evaluate seller/listing trustworthiness & scam red flags."""
    src_low = offer.source.lower()
    combined = f"{offer.title} {offer.details}"

    if any(p in src_low for p in _PRO_SOURCES):
        notes = []
        if offer.merchant:
            notes.append(offer.merchant)
        if "recondition" in offer.condition.lower() or "warehouse" in offer.condition.lower():
            notes.append("garantie revendeur")
        else:
            notes.append("vendeur pro")
        return TrustInfo("HIGH", "🛡️ Sûr (Marchand / Pro)", tuple(notes))

    warnings: list[str] = []
    positives: list[str] = []

    # Suspiciously cheap used listing (e.g. < 54% of target ceiling -> classic Leboncoin/Vinted scam)
    if max_price > 0 and effective_price < (max_price * 0.54):
        warnings.append("prix anormalement bas : risque d'arnaque")

    for label, pat in _TRUST_RED_FLAGS:
        if pat.search(combined):
            warnings.append(label)

    for label, pat in _TRUST_POSITIVES:
        if pat.search(combined):
            positives.append(label)

    if "hardware.fr" in src_low:
        positives.append("communauté HFR")

    if warnings:
        return TrustInfo("WARN", "⚠️ Prudence recommandée", tuple(warnings))
    if len(positives) >= 2 or ("hardware.fr" in src_low and positives):
        return TrustInfo("HIGH", "🛡️ Confiance élevée", tuple(positives))
    if positives:
        return TrustInfo("NORMAL", "✅ Bon profil", tuple(positives))
    return TrustInfo("NORMAL", "🔎 Occasion standard", ("privilégie le paiement sécurisé",))


def assess_offer(offer: Offer, config: Config) -> DealAssessment:
    """Perform full plausibility validation, AIB tier detection, and deal scoring."""
    combined = f"{offer.title} {offer.details}".strip()

    # Check title-specific exclusions first ([VENDU], [ACH], Cherche...)
    for reason, pat in _TITLE_ONLY_EXCLUSIONS:
        if pat.search(offer.title):
            return DealAssessment(False, f"exclu ({reason})", None)

    # Check full-text trap exclusions BEFORE or AFTER model detection so GeForce 6800 is clear
    for reason, pat in _FULL_TEXT_EXCLUSIONS:
        if pat.search(combined):
            detected = offer.model or detect_target_model(combined, config.targets)
            return DealAssessment(False, f"exclu ({reason})", detected)

    # Always verify against active config targets if possible
    model = detect_target_model(combined, config.targets) or (
        offer.model if config.max_price_for(offer.model) is not None else None
    )
    if not model:
        return DealAssessment(False, "modele non cible", None)

    effective_price = (
        offer.effective_price_eur if config.include_shipping_in_max else offer.price_eur
    )
    if effective_price is None:
        return DealAssessment(False, "prix introuvable", model)

    if effective_price < config.min_price_eur:
        return DealAssessment(
            False,
            f"prix trop bas ({effective_price:.0f} EUR < {config.min_price_eur:.0f})",
            model,
            effective_price=effective_price,
        )

    max_price = config.max_price_for(model)
    if max_price is None:
        return DealAssessment(False, "plafond inconnu pour ce modele", model)

    aib = detect_aib_info(combined)
    cond_lower = offer.condition.lower()
    is_new_or_tier_s = ("neuf" in cond_lower) or (aib.tier == "S")

    # Near-budget tolerance ("À 2 doigts du budget") ONLY for Neuf or Tier S custom cards!
    near_margin = max(0.0, config.near_budget_eur)
    is_near_miss = False
    if effective_price > max_price:
        if near_margin > 0 and is_new_or_tier_s and effective_price <= (max_price + near_margin):
            is_near_miss = True
        else:
            return DealAssessment(
                False,
                f"trop cher ({effective_price:.0f} EUR > {max_price:.0f})",
                model,
                effective_price=effective_price,
                max_price=max_price,
            )

    discount_eur = round(max_price - effective_price, 2)
    discount_pct = round((discount_eur / max_price) * 100.0, 1) if max_price > 0 else 0.0

    peer_names = tuple(t.name for t in config.targets)
    perf = compute_perf_metrics(model, effective_price, peer_models=peer_names)
    trust = analyze_trust(offer, effective_price, max_price)

    # Compute 0..100 Deal Score combining budget savings, EUR/FPS efficiency, AIB tier, condition & trust
    base_score = min(62.0, max(-10.0, discount_pct * 2.6))
    tier_bonus = {"S": 16.0, "A": 9.0, "B": 3.0}.get(aib.tier, 5.0)
    if "neuf" in cond_lower:
        cond_bonus = 12.0
    elif "recondition" in cond_lower or "ouvert" in cond_lower or "warehouse" in cond_lower:
        cond_bonus = 6.0
    else:
        cond_bonus = 0.0

    perf_bonus = 0.0
    if perf is not None:
        if perf.eur_per_fps <= 3.15:
            perf_bonus = 12.0
        elif perf.eur_per_fps <= 3.55:
            perf_bonus = 7.0
        elif perf.eur_per_fps <= 3.90:
            perf_bonus = 3.0

    trust_penalty = -18.0 if trust.level == "WARN" else (4.0 if trust.level == "HIGH" else 0.0)
    score = max(5, min(100, int(round(base_score + tier_bonus + cond_bonus + perf_bonus + trust_penalty))))

    super_pct = config.super_deal_discount_pct
    if is_near_miss:
        over_eur = round(effective_price - max_price, 2)
        why_kept = "Modèle Tier S" if aib.tier == "S" else "Carte Neuve"
        verdict = "PRESQUE"
        verdict_label = f"👀 À 2 DOIGTS (+{over_eur:.0f} € au-dessus • {why_kept})"
    elif trust.level != "WARN" and (
        discount_pct >= super_pct
        or (aib.tier == "S" and discount_pct >= max(6.0, super_pct - 4.0))
        or ("neuf" in cond_lower and discount_pct >= max(5.0, super_pct - 5.0))
        or (perf is not None and perf.eur_per_fps <= 3.10 and discount_pct >= 5.0)
    ):
        verdict = "PEPITE"
        verdict_label = f"🔥 PÉPITE (-{discount_eur:.0f} € / -{discount_pct:.0f}%)"
    elif discount_pct >= max(5.0, super_pct * 0.5) or score >= 48:
        verdict = "TRES_BON"
        verdict_label = f"✨ Très bon prix (-{discount_eur:.0f} € / -{discount_pct:.0f}%)"
    else:
        verdict = "BON"
        verdict_label = f"✅ Dans le budget (-{discount_eur:.0f} €)"

    return DealAssessment(
        is_valid=True,
        reason="ok",
        model=model,
        effective_price=effective_price,
        max_price=max_price,
        discount_eur=discount_eur,
        discount_pct=discount_pct,
        score=score,
        verdict=verdict,
        verdict_label=verdict_label,
        is_near_miss=is_near_miss,
        aib=aib,
        perf=perf,
        trust=trust,
    )


def is_plausible_offer(offer: Offer, config: Config) -> tuple[bool, str, str | None]:
    """Backward-compatible wrapper returning (is_valid, reason, detected_model)."""
    res = assess_offer(offer, config)
    return res.is_valid, res.reason, res.model
