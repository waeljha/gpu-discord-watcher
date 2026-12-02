"""Parallel multi-source fetchers: Dealabs, Hardware.fr, LDLC/TopAchat/Materiel.net, eBay.fr, and IMAP."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from email import message_from_bytes
from email.header import decode_header
import gzip
from html import unescape
import imaplib
import json
import logging
import re
import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import zlib

from config import Config
from filters import Offer, detect_target_model, extract_contextual_price, parse_price_eur
from storage import OfferStore

logger = logging.getLogger("gpu_watcher.sources")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
)

PEPPER_NS = "{http://www.pepper.com/rss}"
MEDIA_NS = "{http://search.yahoo.com/mrss/}"


@dataclass(frozen=True)
class SourceReport:
    source_key: str
    display_name: str
    offers: list[Offer]
    duration_ms: int
    error: str = ""


def _fetch_text(url: str, timeout: int = 15, retries: int = 1) -> str:
    """Fetch URL with gzip/deflate decompression, charset detection, and transient retry."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.7",
        "Accept-Encoding": "gzip, deflate",
    }
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        req = Request(url, headers=headers)
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
                if encoding == "gzip":
                    raw = gzip.decompress(raw)
                elif encoding == "deflate":
                    try:
                        raw = zlib.decompress(raw)
                    except zlib.error:
                        raw = zlib.decompress(raw, -zlib.MAX_WBITS)

                content_type = resp.headers.get("Content-Type") or ""
                charset_match = re.search(r"charset=([\w-]+)", content_type, re.IGNORECASE)
                charset = charset_match.group(1) if charset_match else "utf-8"
                try:
                    return raw.decode(charset, errors="replace")
                except LookupError:
                    return raw.decode("utf-8", errors="replace")
        except HTTPError as exc:
            last_exc = exc
            if exc.code in (502, 503, 504) and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
        except (URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _clean_html_text(raw_html: str) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw_html))).strip()


# ---------------------------------------------------------------------------
# 1. Dealabs RSS (Cartes Graphiques + Composants PC)
# ---------------------------------------------------------------------------

def fetch_dealabs(config: Config | None = None) -> list[Offer]:
    """Fetch recent GPU deals from Dealabs RSS feeds with Pepper/MRSS metadata."""
    offers_by_id: dict[str, Offer] = {}
    timeout = config.http_timeout_seconds if config else 15
    targets = config.targets if config else None

    rss_urls = (
        "https://www.dealabs.com/rss/groupe/cartes-graphiques",
    )

    last_err: Exception | None = None
    any_ok = False

    for url in rss_urls:
        try:
            xml_text = _fetch_text(url, timeout=timeout)
            root = ET.fromstring(xml_text)
            any_ok = True
        except (URLError, ET.ParseError, TimeoutError, OSError) as exc:
            last_err = exc
            logger.warning("[Dealabs] Erreur sur %s: %s", url, exc)
            continue

        for item in root.findall("./channel/item"):
            title = unescape((item.findtext("title") or "").strip())
            link = (item.findtext("link") or "").strip().split("?")[0]
            desc_html = unescape((item.findtext("description") or "").strip())
            if not title or not link:
                continue

            offer_id = f"dealabs:{link}"
            if offer_id in offers_by_id:
                continue

            clean_desc = _clean_html_text(desc_html)

            # Extract Pepper merchant & structured price if present
            merchant_el = item.find(f"{PEPPER_NS}merchant")
            merchant = ""
            pepper_price: float | None = None
            if merchant_el is not None:
                merchant = (merchant_el.attrib.get("name") or "").strip()
                raw_p = merchant_el.attrib.get("price") or ""
                if raw_p:
                    pepper_price = parse_price_eur(raw_p)

            media_el = item.find(f"{MEDIA_NS}content")
            image_url = (media_el.attrib.get("url") or "").strip() if media_el is not None else ""

            # Extract temperature if embedded (e.g. "125°")
            temp_match = re.search(r"(-?\d+)\s*°", title)
            temperature = int(temp_match.group(1)) if temp_match else None

            # Extract promo code if mentioned
            code_match = re.search(
                r"(?:code(?:\s+promo)?|coupon)\s*[:«\"]?\s*([A-Z0-9_-]{4,20})\b",
                f"{title} {clean_desc}",
                re.IGNORECASE,
            )
            promo_code = code_match.group(1) if code_match else ""

            price = pepper_price or parse_price_eur(title) or parse_price_eur(clean_desc)
            model = detect_target_model(f"{title} {clean_desc}", targets) or ""

            lowered = f"{title} {clean_desc}".lower()
            if "reconditionn" in lowered:
                condition = "Reconditionné"
            elif "occasion" in lowered or "seconde main" in lowered or "warehouse" in lowered:
                condition = "Occasion / Seconde main"
            else:
                condition = "Neuf"

            offers_by_id[offer_id] = Offer(
                offer_id=offer_id,
                source="Dealabs",
                title=title,
                price_eur=price,
                url=link,
                model=model,
                details=clean_desc[:350],
                image_url=image_url,
                merchant=merchant,
                condition=condition,
                temperature=temperature,
                promo_code=promo_code,
            )

    if not any_ok and last_err is not None:
        raise last_err
    return list(offers_by_id.values())


# ---------------------------------------------------------------------------
# 1b. Amazon Europe (DE / ES / IT / FR) via EU Pepper RSS + Keepa / CamelCamelCamel RSS
# ---------------------------------------------------------------------------

ATOM_NS = "{http://www.w3.org/2005/Atom}"

# Merchants on EU Pepper networks known to ship GPUs directly to France (or Amazon EU locales)
_FR_SHIPPABLE_EU_MERCHANTS = re.compile(
    r"\b(?:amazon|amzn|caseking|pccomponentes|coolmod|computeruniverse|alternate|asus|amd|ldlc)\b",
    re.IGNORECASE,
)


def _detect_amazon_locale(url_or_text: str, default_flag: str = "🇪🇺") -> tuple[str, str]:
    """Return (flag, merchant_label) for Amazon / EU URLs."""
    low = url_or_text.lower()
    if "amazon.de" in low or "de.camelcamelcamel" in low:
        return "🇩🇪", "Amazon.de"
    if "amazon.es" in low or "es.camelcamelcamel" in low:
        return "🇪🇸", "Amazon.es"
    if "amazon.it" in low or "it.camelcamelcamel" in low:
        return "🇮🇹", "Amazon.it"
    if "amazon.fr" in low or "fr.camelcamelcamel" in low:
        return "🇫🇷", "Amazon.fr"
    if "amazon.com.be" in low:
        return "🇧🇪", "Amazon.com.be"
    return default_flag, ""


def parse_keepa_or_ccc_xml(
    xml_text: str,
    config: Config | None = None,
) -> list[Offer]:
    """Parse Keepa Deals RSS or CamelCamelCamel RSS 2.0 / Atom feeds into Offer objects."""
    results: list[Offer] = []
    targets = config.targets if config else None
    ship_buffer = config.amazon_eu_shipping_buffer_eur if config else 5.5

    root = ET.fromstring(xml_text)

    # Collect items from either RSS 2.0 (./channel/item) or Atom (./entry)
    raw_entries: list[tuple[str, str, str, str]] = []
    for item in root.findall("./channel/item"):
        title = unescape((item.findtext("title") or "").strip())
        link = (item.findtext("link") or "").strip()
        desc = unescape((item.findtext("description") or "").strip())
        media_el = item.find(f"{MEDIA_NS}content")
        img = (media_el.attrib.get("url") or "").strip() if media_el is not None else ""
        if not img:
            enc_el = item.find("enclosure")
            if enc_el is not None:
                img = (enc_el.attrib.get("url") or "").strip()
        raw_entries.append((title, link, desc, img))

    for entry in root.findall(f"./{ATOM_NS}entry"):
        title = unescape((entry.findtext(f"{ATOM_NS}title") or "").strip())
        link_el = entry.find(f"{ATOM_NS}link")
        link = (link_el.attrib.get("href") or "").strip() if link_el is not None else ""
        desc = unescape(
            (
                entry.findtext(f"{ATOM_NS}summary")
                or entry.findtext(f"{ATOM_NS}content")
                or ""
            ).strip()
        )
        raw_entries.append((title, link, desc, ""))

    for title, link, desc_html, img_url in raw_entries:
        if not title or not link:
            continue
        clean_desc = _clean_html_text(desc_html)
        if not img_url:
            img_m = re.search(r'https://m\.media-amazon\.com/images/[^\s"\'<>]+', desc_html)
            if img_m:
                img_url = img_m.group(0)

        flag, detected_amz = _detect_amazon_locale(f"{link} {title} {clean_desc}")
        asin_m = re.search(r"/(?:dp|gp/product|product)/([A-Z0-9]{10})\b", f"{link} {desc_html}")
        if asin_m:
            offer_id = f"amzeu:{detected_amz or 'EU'}:{asin_m.group(1)}"
        else:
            offer_id = f"amzrss:{link.split('?')[0]}"

        price = parse_price_eur(title) or parse_price_eur(clean_desc)
        model = detect_target_model(f"{title} {clean_desc}", targets) or ""

        lowered = f"{title} {clean_desc}".lower()
        if "warehouse" in lowered or "gebraucht" in lowered or "usado" in lowered or "usato" in lowered or "seconde main" in lowered:
            condition = "Amazon Seconde Main / Warehouse"
        else:
            condition = "Neuf"

        is_foreign_amz = detected_amz in ("Amazon.de", "Amazon.es", "Amazon.it")
        shipping = ship_buffer if is_foreign_amz else 0.0

        results.append(
            Offer(
                offer_id=offer_id,
                source=f"Amazon Europe {flag}",
                title=title,
                price_eur=price,
                shipping_eur=shipping,
                url=link,
                model=model,
                details=clean_desc[:350],
                image_url=img_url,
                merchant=detected_amz or "Keepa / CCC",
                condition=condition,
            )
        )
    return results


def parse_eu_pepper_xml(
    xml_text: str,
    country_flag: str,
    portal_name: str,
    config: Config | None = None,
) -> list[Offer]:
    """Parse European Pepper RSS (mydealz.de, Chollometro, Pepper.it) for Amazon EU & FR-shippable deals."""
    results: list[Offer] = []
    targets = config.targets if config else None
    strict_fr = config.eu_strict_ship_fr if config else True
    ship_buffer = config.amazon_eu_shipping_buffer_eur if config else 5.5

    root = ET.fromstring(xml_text)
    for item in root.findall("./channel/item"):
        title = unescape((item.findtext("title") or "").strip())
        link = (item.findtext("link") or "").strip().split("?")[0]
        desc_html = unescape((item.findtext("description") or "").strip())
        if not title or not link:
            continue

        clean_desc = _clean_html_text(desc_html)
        merchant_el = item.find(f"{PEPPER_NS}merchant")
        merchant = (merchant_el.attrib.get("name") or "").strip() if merchant_el is not None else ""
        pepper_price_raw = (merchant_el.attrib.get("price") or "") if merchant_el is not None else ""

        haystack_merchant = f"{merchant} {title} {clean_desc}"
        if strict_fr and not _FR_SHIPPABLE_EU_MERCHANTS.search(haystack_merchant):
            continue

        flag, amz_label = _detect_amazon_locale(haystack_merchant, default_flag=country_flag)
        effective_merchant = amz_label or merchant or portal_name

        media_el = item.find(f"{MEDIA_NS}content")
        image_url = (media_el.attrib.get("url") or "").strip() if media_el is not None else ""

        price = (
            (parse_price_eur(pepper_price_raw) if pepper_price_raw else None)
            or parse_price_eur(title)
            or parse_price_eur(clean_desc)
        )
        model = detect_target_model(f"{title} {clean_desc}", targets) or ""

        lowered = f"{title} {clean_desc}".lower()
        if any(w in lowered for w in ("warehouse", "retourenkauf", "gebraucht", "reacondicionado", "ricondizionato")):
            condition = "Reconditionné / Warehouse"
        else:
            condition = "Neuf"

        is_foreign_eu = country_flag in ("🇩🇪", "🇪🇸", "🇮🇹") and effective_merchant != "Amazon.fr"
        shipping = ship_buffer if is_foreign_eu else None

        code_match = re.search(
            r"(?:code|gutschein|cup[oó]n|codice)\s*[:«\"]?\s*([A-Z0-9_-]{4,20})\b",
            f"{title} {clean_desc}",
            re.IGNORECASE,
        )
        promo_code = code_match.group(1) if code_match else ""

        results.append(
            Offer(
                offer_id=f"eupepper:{link}",
                source=f"Deals Europe {flag}",
                title=title,
                price_eur=price,
                shipping_eur=shipping,
                url=link,
                model=model,
                details=clean_desc[:350],
                image_url=image_url,
                merchant=f"{effective_merchant} via {portal_name}",
                condition=condition,
                promo_code=promo_code,
            )
        )
    return results


def fetch_amazon_eu(config: Config | None = None) -> list[Offer]:
    """Monitor Amazon DE/ES/IT/FR & EU GPU flash deals via EU Pepper RSS + custom Keepa/CCC RSS."""
    offers_by_id: dict[str, Offer] = {}
    timeout = config.http_timeout_seconds if config else 15

    eu_feeds = (
        ("🇩🇪", "mydealz.de", "https://www.mydealz.de/rss/gruppe/grafikkarten"),
    )

    any_ok = False
    last_err: Exception | None = None

    for flag, portal, feed_url in eu_feeds:
        try:
            xml_text = _fetch_text(feed_url, timeout=timeout)
            for offer in parse_eu_pepper_xml(xml_text, flag, portal, config):
                if offer.offer_id not in offers_by_id:
                    offers_by_id[offer.offer_id] = offer
            any_ok = True
        except (URLError, ET.ParseError, TimeoutError, OSError) as exc:
            last_err = exc
            logger.warning("[%s] Erreur flux EU %s: %s", portal, feed_url, exc)

    custom_rss = config.amazon_rss_urls if config else ()
    for rss_url in custom_rss:
        try:
            xml_text = _fetch_text(rss_url, timeout=timeout)
            for offer in parse_keepa_or_ccc_xml(xml_text, config):
                if offer.offer_id not in offers_by_id:
                    offers_by_id[offer.offer_id] = offer
            any_ok = True
        except (URLError, ET.ParseError, TimeoutError, OSError) as exc:
            last_err = exc
            logger.warning("[Keepa/CCC RSS] Erreur sur %s: %s", rss_url, exc)

    if not any_ok and last_err is not None:
        raise last_err
    return list(offers_by_id.values())


# ---------------------------------------------------------------------------
# 2. Hardware.fr Forum Achats / Ventes ([VDS])
# ---------------------------------------------------------------------------

def fetch_hardware_fr(
    config: Config | None = None, store: OfferStore | None = None
) -> list[Offer]:
    """Fetch recent GPU selling threads ([VDS]) from Hardware.fr with contextual price parsing."""
    offers: list[Offer] = []
    timeout = config.http_timeout_seconds if config else 15
    targets = config.targets if config else None

    pattern = re.compile(
        r'href="(/hfr/AchatsVentes/Hardware/[^"]+?_1\.htm)"[^>]*class="cCatTopic"[^>]*>([^<]+)</a>'
    )

    any_ok = False
    last_err: Exception | None = None

    for page in (1, 2, 3):
        list_url = f"https://forum.hardware.fr/hfr/AchatsVentes/Hardware/liste_sujet-{page}.htm"
        try:
            html = _fetch_text(list_url, timeout=timeout)
            any_ok = True
        except (URLError, TimeoutError, OSError) as exc:
            last_err = exc
            logger.warning("[Hardware.fr] Erreur page %d: %s", page, exc)
            continue

        for rel_url, raw_title in pattern.findall(html):
            title = unescape(raw_title).strip()
            lowered = title.lower()

            # Skip pure buying ([ACH]), estimation ([EST]), or closed/sold ([VENDU]/[TERMINE]) threads
            if ("[ach]" in lowered or "[est]" in lowered or "[rech]" in lowered) and "[vds]" not in lowered:
                continue
            if any(closed in lowered for closed in ("[vendu]", "[vendue]", "[termine]", "[terminé]", "[clos]")):
                continue

            model = detect_target_model(title, targets)
            if not model:
                continue

            full_url = f"https://forum.hardware.fr{rel_url}"
            price = extract_contextual_price(title, model, targets, allow_hfr_shorthand=True)
            details = ""

            if price is None:
                cached = store.get_cached_page(full_url, ttl_seconds=1800) if store else None
                if cached is not None:
                    price, details = cached
                else:
                    try:
                        topic_html = _fetch_text(full_url, timeout=timeout)
                        msg_match = re.search(
                            r'<div id="para\d+"[^>]*>(.*?)</div>', topic_html, re.DOTALL
                        )
                        if msg_match:
                            raw_post = msg_match.group(1)
                            # Preserve line breaks (<br>) so contextual line-by-line price extraction shines!
                            with_lines = re.sub(r"<br\s*/?>", "\n", raw_post, flags=re.IGNORECASE)
                            details = unescape(re.sub(r"<[^>]+>", " ", with_lines))
                            details = re.sub(r"[ \t]+", " ", details).strip()
                            price = extract_contextual_price(
                                details, model, targets, allow_hfr_shorthand=True
                            )
                        if store is not None:
                            store.set_cached_page(full_url, price, details)
                    except (URLError, TimeoutError, OSError):
                        pass

            offers.append(
                Offer(
                    offer_id=f"hfr:{full_url}",
                    source="Hardware.fr",
                    title=title,
                    price_eur=price,
                    url=full_url,
                    model=model,
                    details=details[:350],
                    condition="Occasion (Forum HFR)",
                )
            )

    if not any_ok and last_err is not None:
        raise last_err
    return offers


# ---------------------------------------------------------------------------
# 3. Groupe LDLC (LDLC, TopAchat, Materiel.net) — HTML + JSON-LD Product Parser
# ---------------------------------------------------------------------------

def _extract_jsonld_offers(
    html: str,
    source_name: str,
    base_domain: str,
    prefix: str,
    condition_default: str,
    targets: tuple | None,
) -> list[Offer]:
    """Extract schema.org Product / ItemList entries embedded in JSON-LD script blocks."""
    results: list[Offer] = []
    scripts = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    for raw_json in scripts:
        try:
            data = json.loads(raw_json.strip())
        except json.JSONDecodeError:
            continue

        nodes = data if isinstance(data, list) else [data]
        products: list[dict] = []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            ntype = node.get("@type")
            if ntype == "Product":
                products.append(node)
            elif ntype == "ItemList" and isinstance(node.get("itemListElement"), list):
                for elem in node["itemListElement"]:
                    if isinstance(elem, dict):
                        if elem.get("@type") == "Product":
                            products.append(elem)
                        elif isinstance(elem.get("item"), dict):
                            products.append(elem["item"])

        for prod in products:
            name = unescape(str(prod.get("name") or "")).strip()
            offer_block = prod.get("offers")
            if isinstance(offer_block, list):
                offer_block = offer_block[0] if offer_block else {}
            if not isinstance(offer_block, dict):
                continue

            availability = str(offer_block.get("availability") or "")
            if "OutOfStock" in availability or "SoldOut" in availability:
                continue

            url = str(offer_block.get("url") or prod.get("url") or "").strip()
            if url.startswith("/"):
                url = f"{base_domain}{url}"
            if not name or not url:
                continue

            raw_price = offer_block.get("price")
            price: float | None = None
            if raw_price is not None:
                try:
                    price = float(str(raw_price).replace(",", ".").replace(" ", ""))
                except ValueError:
                    price = parse_price_eur(str(raw_price))

            img = prod.get("image")
            if isinstance(img, list):
                image_url = str(img[0]) if img else ""
            elif isinstance(img, dict):
                image_url = str(img.get("url") or "")
            else:
                image_url = str(img or "")

            results.append(
                Offer(
                    offer_id=f"{prefix}:{url.split('?')[0]}",
                    source=source_name,
                    title=name,
                    price_eur=price,
                    url=url,
                    model=detect_target_model(name, targets) or "",
                    image_url=image_url,
                    condition=condition_default,
                )
            )
    return results


def fetch_ldlc(config: Config | None = None) -> list[Offer]:
    """Fetch refurbished / outlet GPUs from LDLC public category pages."""
    offers_by_id: dict[str, Offer] = {}
    timeout = config.http_timeout_seconds if config else 15
    targets = config.targets if config else None

    urls = (
        ("LDLC Coin des Affaires", "Occasion (Garantie LDLC)", "https://www.ldlc.com/coin-des-affaires/c4684/"),
        (
            "LDLC Reconditionné",
            "Reconditionné",
            "https://www.ldlc.com/informatique/pieces-informatique/carte-graphique-reconditionnee/c9141/",
        ),
    )

    any_ok = False
    last_err: Exception | None = None

    for source_name, condition, page_url in urls:
        try:
            html = _fetch_text(page_url, timeout=timeout)
            any_ok = True
        except (URLError, TimeoutError, OSError) as exc:
            last_err = exc
            logger.warning("[%s] Erreur: %s", source_name, exc)
            continue

        # 1. JSON-LD products if available
        for j_offer in _extract_jsonld_offers(
            html, source_name, "https://www.ldlc.com", "ldlc", condition, targets
        ):
            offers_by_id[j_offer.offer_id] = j_offer

        # 2. Classic HTML product cards
        cards = re.findall(
            r'<li[^>]*class="[^"]*pdt-item[^"]*"[^>]*>(.*?)</li>',
            html,
            re.DOTALL,
        )
        for card in cards[:40]:
            if "rupture" in card.lower() and "en stock" not in card.lower():
                continue
            link_match = re.search(r'href="(/fiche/[^"]+\.html)"', card)
            title_match = re.search(r'class="title-3"[^>]*>.*?<a[^>]*>(.*?)</a>', card, re.DOTALL)
            price_match = re.search(r'class="price"[^>]*>(.*?)</div>', card, re.DOTALL)
            if not (link_match and title_match and price_match):
                continue

            full_url = f"https://www.ldlc.com{link_match.group(1)}"
            offer_id = f"ldlc:{full_url}"
            title = _clean_html_text(title_match.group(1))
            # Convert 449€<sup>95</sup> cleanly into 449,95€
            raw_price_html = re.sub(r"€\s*<sup[^>]*>(\d{1,2})</sup>", r",\1 €", price_match.group(1))
            raw_price = _clean_html_text(raw_price_html)
            price = parse_price_eur(raw_price)

            img_match = re.search(r'<img[^>]+(?:data-src|src)="(https://media\.ldlc\.com/[^"]+)"', card)
            image_url = img_match.group(1) if img_match else ""

            offers_by_id[offer_id] = Offer(
                offer_id=offer_id,
                source=source_name,
                title=title,
                price_eur=price,
                url=full_url,
                model=detect_target_model(title, targets) or "",
                image_url=image_url,
                condition=condition,
            )

    if not any_ok and last_err is not None:
        raise last_err
    return list(offers_by_id.values())


def fetch_topachat(config: Config | None = None) -> list[Offer]:
    """Fetch refurbished / outlet GPUs from TopAchat."""
    offers_by_id: dict[str, Offer] = {}
    timeout = config.http_timeout_seconds if config else 15
    targets = config.targets if config else None

    url = "https://www.topachat.com/pages/produits_cat_est_micro_puis_rubrique_est_wgfx_pcie_puis_f_est_58-11575.html"
    html = _fetch_text(url, timeout=timeout)

    for j_offer in _extract_jsonld_offers(
        html, "TopAchat Reconditionné", "https://www.topachat.com", "topachat", "Reconditionné", targets
    ):
        offers_by_id[j_offer.offer_id] = j_offer

    # Fallback HTML card extraction
    cards = re.findall(
        r'<article[^>]*class="[^"]*grille-produit[^"]*"[^>]*>(.*?)</article>',
        html,
        re.DOTALL,
    )
    for card in cards[:40]:
        link_m = re.search(r'href="(/pages/detail2_cat_est_micro[^"]+\.html)"', card)
        title_m = re.search(r'<h[23][^>]*>(.*?)</h[23]>', card, re.DOTALL)
        price_m = re.search(r'(\d[\d\s]*(?:[.,€]\s*\d{0,2})?\s*€)', _clean_html_text(card))
        if not (link_m and title_m):
            continue
        full_url = f"https://www.topachat.com{link_m.group(1).split('#')[0]}"
        oid = f"topachat:{full_url}"
        if oid in offers_by_id:
            continue
        title = _clean_html_text(title_m.group(1))
        price = parse_price_eur(price_m.group(1)) if price_m else None
        offers_by_id[oid] = Offer(
            offer_id=oid,
            source="TopAchat Reconditionné",
            title=title,
            price_eur=price,
            url=full_url,
            model=detect_target_model(title, targets) or "",
            condition="Reconditionné",
        )

    return list(offers_by_id.values())


def fetch_materielnet(config: Config | None = None) -> list[Offer]:
    """Fetch refurbished GPUs from Materiel.net."""
    offers_by_id: dict[str, Offer] = {}
    timeout = config.http_timeout_seconds if config else 15
    targets = config.targets if config else None

    url = "https://www.materiel.net/carte-graphique/l426/+fdi-1/"
    html = _fetch_text(url, timeout=timeout)

    for j_offer in _extract_jsonld_offers(
        html, "Materiel.net Outlet", "https://www.materiel.net", "matnet", "Reconditionné", targets
    ):
        offers_by_id[j_offer.offer_id] = j_offer

    cards = re.findall(
        r'<li[^>]*class="[^"]*c-products-list__item[^"]*"[^>]*>(.*?)</li>',
        html,
        re.DOTALL,
    )
    for card in cards[:40]:
        link_m = re.search(r'href="(/produit/[^"]+\.html)"', card)
        title_m = re.search(r'class="[^"]*c-product__title[^"]*"[^>]*>(.*?)</', card, re.DOTALL)
        price_m = re.search(r'class="[^"]*o-product__price[^"]*"[^>]*>(.*?)</', card, re.DOTALL)
        if not (link_m and title_m and price_m):
            continue
        full_url = f"https://www.materiel.net{link_m.group(1)}"
        oid = f"matnet:{full_url}"
        if oid in offers_by_id:
            continue
        title = _clean_html_text(title_m.group(1))
        raw_p = re.sub(r"€\s*<sup[^>]*>(\d{1,2})</sup>", r",\1 €", price_m.group(1))
        price = parse_price_eur(_clean_html_text(raw_p))
        offers_by_id[oid] = Offer(
            offer_id=oid,
            source="Materiel.net Outlet",
            title=title,
            price_eur=price,
            url=full_url,
            model=detect_target_model(title, targets) or "",
            condition="Reconditionné",
        )

    return list(offers_by_id.values())


# ---------------------------------------------------------------------------
# 4. eBay.fr — Achat Immédiat (Buy It Now), France / UE
# ---------------------------------------------------------------------------

def fetch_ebay_fr(config: Config | None = None) -> list[Offer]:
    """Fetch newly listed Buy-It-Now GPU listings on eBay.fr (France/EU)."""
    offers_by_id: dict[str, Offer] = {}
    timeout = config.http_timeout_seconds if config else 15
    targets = config.targets if config else None
    query_names = [t.name for t in targets] if targets else ["RX 7800 XT", "RX 6800 XT"]

    any_ok = False
    last_err: Exception | None = None

    for gpu_name in query_names:
        encoded = quote_plus(gpu_name)
        # _sacat=27386 (Cartes graphiques), LH_BIN=1 (Achat immédiat), LH_PrefLoc=3 (Europe), _sop=10 (Plus récents)
        search_url = (
            f"https://www.ebay.fr/sch/27386/i.html?_nkw={encoded}&LH_BIN=1&LH_PrefLoc=3&_sop=10"
        )
        try:
            html = _fetch_text(search_url, timeout=timeout)
            any_ok = True
        except (URLError, TimeoutError, OSError) as exc:
            last_err = exc
            logger.warning("[eBay.fr] Erreur pour %s: %s", gpu_name, exc)
            continue

        # Split by s-item blocks
        blocks = re.split(r'<li[^>]*class="[^"]*\bs-item\b[^"]*"[^>]*>', html)[1:30]
        for block in blocks:
            id_match = re.search(r"https://www\.ebay\.fr/itm/(?:[^/\"'?]+/)?(\d{9,15})", block)
            if not id_match:
                continue
            item_id = id_match.group(1)
            offer_id = f"ebay:{item_id}"
            if offer_id in offers_by_id:
                continue

            title_m = re.search(
                r'class="[^"]*s-item__title[^"]*"[^>]*>(.*?)</div>|'
                r'class="[^"]*s-item__title[^"]*"[^>]*>(.*?)</span>',
                block,
                re.DOTALL,
            )
            if not title_m:
                continue
            raw_title = title_m.group(1) or title_m.group(2) or ""
            # Remove "Nouvelle annonce" badge span
            raw_title = re.sub(r"<span[^>]*>Nouvelle annonce</span>", "", raw_title, flags=re.IGNORECASE)
            title = _clean_html_text(raw_title)
            if not title or title.lower() in ("shop on ebay", "acheter sur ebay"):
                continue

            price_m = re.search(r'class="[^"]*s-item__price[^"]*"[^>]*>(.*?)</span>', block, re.DOTALL)
            if not price_m:
                continue
            price_text = _clean_html_text(price_m.group(1))
            # Skip price ranges like "200,00 EUR à 500,00 EUR" (multi-variant traps)
            if " à " in price_text.lower():
                continue
            price = parse_price_eur(price_text)

            ship_m = re.search(
                r'class="[^"]*s-item__(?:shipping|logisticsCost)[^"]*"[^>]*>(.*?)</span>',
                block,
                re.DOTALL,
            )
            shipping_eur: float | None = None
            if ship_m:
                ship_txt = _clean_html_text(ship_m.group(1)).lower()
                if "gratuit" in ship_txt or "free" in ship_txt:
                    shipping_eur = 0.0
                else:
                    shipping_eur = parse_price_eur(ship_txt)

            cond_m = re.search(r'class="[^"]*SECONDARY_INFO[^"]*"[^>]*>(.*?)</span>', block, re.DOTALL)
            condition = _clean_html_text(cond_m.group(1)) if cond_m else "Occasion"

            img_m = re.search(r'<img[^>]+src="(https://i\.ebayimg\.com/[^"]+)"', block)
            image_url = img_m.group(1) if img_m else ""

            canonical_url = f"https://www.ebay.fr/itm/{item_id}"
            offers_by_id[offer_id] = Offer(
                offer_id=offer_id,
                source="eBay.fr",
                title=title,
                price_eur=price,
                shipping_eur=shipping_eur,
                url=canonical_url,
                model=detect_target_model(title, targets) or "",
                condition=condition,
                image_url=image_url,
            )

    if not any_ok and last_err is not None:
        raise last_err
    return list(offers_by_id.values())


# ---------------------------------------------------------------------------
# 5. IMAP Alert Emails (Leboncoin multi-annonces, Vinted, eBay)
# ---------------------------------------------------------------------------

def _decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts = decode_header(value)
    decoded: list[str] = []
    for chunk, encoding in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(encoding or "utf-8", errors="replace"))
        else:
            decoded.append(chunk)
    return "".join(decoded)


def parse_leboncoin_email_body(
    subject: str, html_or_text_body: str, targets: tuple | None = None
) -> list[Offer]:
    """Extract individual Leboncoin ads from single-ad or multi-ad digest alert emails."""
    offers: list[Offer] = []
    url_pattern = re.compile(r"https://www\.leboncoin\.fr/ad/[a-zA-Z0-9_/-]+")
    matches = list(url_pattern.finditer(html_or_text_body))
    if not matches:
        return offers

    # Group occurrences by clean URL (first appearance + last appearance of the same ad link)
    grouped: dict[str, list[re.Match[str]]] = {}
    ordered_urls: list[str] = []
    for m in matches:
        clean_url = m.group(0).split("?")[0].rstrip("/")
        if clean_url not in grouped:
            grouped[clean_url] = [m]
            ordered_urls.append(clean_url)
        else:
            grouped[clean_url].append(m)

    multi_ad = len(ordered_urls) > 1

    for u_idx, clean_url in enumerate(ordered_urls):
        ad_matches = grouped[clean_url]
        first_m = ad_matches[0]
        last_m = ad_matches[-1]

        prev_end = grouped[ordered_urls[u_idx - 1]][-1].end() if u_idx > 0 else 0
        next_start = (
            grouped[ordered_urls[u_idx + 1]][0].start()
            if (u_idx + 1) < len(ordered_urls)
            else len(html_or_text_body)
        )

        # Primary block: from this ad's first link up to the next ad's first link
        forward_html = html_or_text_body[first_m.start() : min(next_start, last_m.end() + 700)]
        before_mid = (prev_end + first_m.start()) // 2 if u_idx > 0 else max(0, first_m.start() - 500)
        backward_html = html_or_text_body[before_mid : first_m.start()]

        forward_text = _clean_html_text(forward_html)
        backward_text = _clean_html_text(backward_html)
        snippet_html = forward_html if forward_text else (backward_html + forward_html)
        snippet_text = (forward_text + " " + backward_text).strip()

        img_m = re.search(
            r'https://img\.leboncoin\.fr/[^\s"\'<>]+', backward_html + forward_html
        )
        image_url = img_m.group(0) if img_m else ""

        # Extract price from forward block first (card body), then backward block ("Voir l'annonce" layout)
        price = parse_price_eur(forward_text)
        if price is None:
            price = parse_price_eur(backward_text)
        if price is None and not multi_ad:
            price = parse_price_eur(subject)

        # Try to extract a meaningful title inside the ad block for multi-ad digests
        ad_title = ""
        if multi_ad:
            # Look for anchor text pointing to this URL or a line mentioning a target GPU
            anchor_m = re.search(
                rf'href="{re.escape(clean_url)}[^"]*"[^>]*>(.*?)</a>',
                snippet_html,
                re.DOTALL | re.IGNORECASE,
            )
            if anchor_m:
                cand = _clean_html_text(anchor_m.group(1))
                if len(cand) >= 6 and not cand.lower().startswith("voir"):
                    ad_title = cand
            if not ad_title:
                ad_title = snippet_text[:110]
        else:
            ad_title = subject or snippet_text[:110]

        ad_title = ad_title or subject or "Nouvelle annonce Leboncoin"
        combined = f"{ad_title} {snippet_text}"
        model = detect_target_model(combined, targets) or ""

        offers.append(
            Offer(
                offer_id=f"lbc:{clean_url}",
                source="Leboncoin (Alerte Email)",
                title=ad_title[:200],
                price_eur=price,
                url=clean_url,
                model=model,
                details=snippet_text[:300],
                image_url=image_url,
                condition="Occasion (Leboncoin)",
            )
        )

    return offers


def fetch_leboncoin_from_imap(config: Config, dry_run: bool = False) -> list[Offer]:
    """Read unread Leboncoin / Vinted alert emails via IMAP without marking read on dry-run."""
    offers: list[Offer] = []
    if not config.imap_email or not config.imap_password:
        return offers

    fetch_spec = "(BODY.PEEK[])" if dry_run else "(RFC822)"

    with imaplib.IMAP4_SSL(config.imap_host, config.imap_port, timeout=config.http_timeout_seconds) as mail:
        mail.login(config.imap_email, config.imap_password)
        mail.select("INBOX", readonly=dry_run)

        for sender_kw, source_label in (("leboncoin", "Leboncoin"), ("vinted", "Vinted")):
            status, data = mail.search(None, f'(UNSEEN FROM "{sender_kw}")')
            if status != "OK" or not data or not data[0]:
                continue

            for msg_id in data[0].split()[-25:]:
                _, msg_data = mail.fetch(msg_id, fetch_spec)
                if not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                msg = message_from_bytes(msg_data[0][1])
                subject = _decode_mime_header(msg.get("Subject"))
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        ctype = part.get_content_type()
                        if ctype in ("text/html", "text/plain"):
                            payload = part.get_payload(decode=True)
                            if payload:
                                body += "\n" + payload.decode(
                                    part.get_content_charset() or "utf-8", errors="replace"
                                )
                else:
                    payload = msg.get_payload(decode=True)
                    if payload:
                        body = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")

                if sender_kw == "leboncoin":
                    offers.extend(parse_leboncoin_email_body(subject, body, config.targets))
                else:
                    vinted_urls = re.findall(r"https://www\.vinted\.fr/items/\d+[^\s\"'<>]*", body)
                    plain = _clean_html_text(body)
                    for v_url in dict.fromkeys(u.split("?")[0] for u in vinted_urls):
                        offers.append(
                            Offer(
                                offer_id=f"vinted:{v_url}",
                                source=f"{source_label} (Alerte Email)",
                                title=subject or "Nouvelle annonce Vinted",
                                price_eur=parse_price_eur(f"{subject} {plain}"),
                                url=v_url,
                                model=detect_target_model(f"{subject} {plain}", config.targets) or "",
                                details=plain[:300],
                                condition="Occasion (Vinted)",
                            )
                        )
    return offers


# ---------------------------------------------------------------------------
# Concurrent Orchestrator
# ---------------------------------------------------------------------------

def collect_all_offers_detailed(
    config: Config,
    store: OfferStore | None = None,
    dry_run: bool = False,
) -> tuple[list[Offer], list[SourceReport]]:
    """Run all enabled source fetchers concurrently and record source health metrics."""
    registry: list[tuple[str, str, Callable[[], list[Offer]]]] = [
        ("dealabs", "Dealabs RSS", lambda: fetch_dealabs(config)),
        ("amazon_eu", "Amazon Europe (DE/ES/IT + Keepa)", lambda: fetch_amazon_eu(config)),
        ("hfr", "Hardware.fr [VDS]", lambda: fetch_hardware_fr(config, store)),
        ("ldlc", "LDLC Reconditionné / Affaires", lambda: fetch_ldlc(config)),
        ("topachat", "TopAchat Reconditionné", lambda: fetch_topachat(config)),
        ("materielnet", "Materiel.net Outlet", lambda: fetch_materielnet(config)),
        ("ebay", "eBay.fr Achat Immédiat", lambda: fetch_ebay_fr(config)),
    ]
    if config.imap_email and config.imap_password:
        registry.append(
            ("imap", "Alertes Email IMAP", lambda: fetch_leboncoin_from_imap(config, dry_run=dry_run))
        )

    enabled_set = set(config.enabled_sources)
    active_jobs = [item for item in registry if item[0] in enabled_set]

    reports: list[SourceReport] = []

    def _run_one(key: str, label: str, fn: Callable[[], list[Offer]]) -> SourceReport:
        t0 = time.perf_counter()
        try:
            items = fn()
            elapsed = int((time.perf_counter() - t0) * 1000)
            if store is not None:
                store.record_source_run(label, len(items), elapsed, error="")
            return SourceReport(key, label, items, elapsed, error="")
        except Exception as exc:
            elapsed = int((time.perf_counter() - t0) * 1000)
            err_str = f"{type(exc).__name__}: {exc}"
            logger.warning("[%s] Échec (%d ms): %s", label, elapsed, err_str)
            if store is not None:
                store.record_source_run(label, 0, elapsed, error=err_str)
            return SourceReport(key, label, [], elapsed, error=err_str)

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(active_jobs)))) as pool:
        future_map = {
            pool.submit(_run_one, key, label, fn): (idx, key)
            for idx, (key, label, fn) in enumerate(active_jobs)
        }
        indexed_reports: list[tuple[int, SourceReport]] = []
        for fut in as_completed(future_map):
            idx, _ = future_map[fut]
            indexed_reports.append((idx, fut.result()))

    indexed_reports.sort(key=lambda pair: pair[0])
    reports = [rep for _, rep in indexed_reports]

    # Deduplicate across sources while preserving priority order
    deduped: dict[str, Offer] = {}
    for rep in reports:
        for offer in rep.offers:
            if offer.offer_id not in deduped:
                deduped[offer.offer_id] = offer

    return list(deduped.values()), reports


def collect_all_offers(config: Config) -> list[Offer]:
    """Backward-compatible helper returning flat list of offers."""
    offers, _ = collect_all_offers_detailed(config)
    return offers
