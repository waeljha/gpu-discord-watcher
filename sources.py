"""Fetchers for eBay.fr, Dealabs RSS, LDLC, and optional Leboncoin IMAP alerts."""

from email import message_from_bytes
from email.header import decode_header
from html import unescape
import imaplib
import re
from urllib.error import URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from config import Config
from filters import Offer, detect_target_model, parse_price_eur

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _fetch_text(url: str, timeout: int = 15) -> str:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "fr-FR,fr;q=0.9"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def fetch_dealabs() -> list[Offer]:
    """Fetch recent GPU deals from Dealabs public RSS feed."""
    offers: list[Offer] = []
    url = "https://www.dealabs.com/rss/groupe/cartes-graphiques"
    try:
        xml_text = _fetch_text(url)
        root = ET.fromstring(xml_text)
    except (URLError, ET.ParseError, TimeoutError, OSError) as exc:
        print(f"[Dealabs] Erreur de recuperation: {exc}")
        return offers

    for item in root.findall("./channel/item"):
        title = unescape((item.findtext("title") or "").strip())
        link = (item.findtext("link") or "").strip()
        desc = unescape((item.findtext("description") or "").strip())
        if not title or not link:
            continue
        price = parse_price_eur(f"{title} {desc}")
        model = detect_target_model(f"{title} {desc}") or ""
        offers.append(
            Offer(
                offer_id=f"dealabs:{link}",
                source="Dealabs",
                title=title,
                price_eur=price,
                url=link,
                model=model,
                details=re.sub(r"<[^>]+>", " ", desc)[:300],
            )
        )
    return offers


def fetch_hardware_fr() -> list[Offer]:
    """Fetch recent GPU selling threads ([VDS]) from Hardware.fr Achats/Ventes."""
    offers: list[Offer] = []
    for page in (1, 2, 3):
        list_url = f"https://forum.hardware.fr/hfr/AchatsVentes/Hardware/liste_sujet-{page}.htm"
        try:
            html = _fetch_text(list_url)
        except (URLError, TimeoutError, OSError) as exc:
            print(f"[Hardware.fr] Erreur page {page}: {exc}")
            continue

        pattern = re.compile(
            r'href="(/hfr/AchatsVentes/Hardware/[^"]+?_1\.htm)"[^>]*class="cCatTopic"[^>]*>([^<]+)</a>'
        )
        for rel_url, raw_title in pattern.findall(html):
            title = unescape(raw_title).strip()
            lowered = title.lower()
            if "[ach]" in lowered and "[vds]" not in lowered:
                continue
            model = detect_target_model(title)
            if not model:
                continue

            full_url = f"https://forum.hardware.fr{rel_url}"
            price = parse_price_eur(title)
            details = ""
            if price is None:
                try:
                    topic_html = _fetch_text(full_url)
                    msg_match = re.search(r'<div id="para\d+"[^>]*>(.*?)</div>', topic_html, re.DOTALL)
                    if msg_match:
                        details = unescape(re.sub(r"<[^>]+>", " ", msg_match.group(1)))
                        price = parse_price_eur(details)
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
                    details=details[:300],
                )
            )
    return offers


def fetch_ldlc() -> list[Offer]:
    """Fetch refurbished / outlet GPUs from LDLC public category pages."""
    offers: list[Offer] = []
    urls = (
        ("LDLC Coin des Affaires", "https://www.ldlc.com/coin-des-affaires/c4684/"),
        (
            "LDLC Reconditionne",
            "https://www.ldlc.com/informatique/pieces-informatique/carte-graphique-reconditionnee/c9141/",
        ),
    )
    for source_name, page_url in urls:
        try:
            html = _fetch_text(page_url)
        except (URLError, TimeoutError, OSError) as exc:
            print(f"[{source_name}] Erreur: {exc}")
            continue

        # Match LDLC product cards
        cards = re.findall(
            r'<li[^>]*class="[^"]*pdt-item[^"]*"[^>]*>(.*?)</li>',
            html,
            re.DOTALL,
        )
        for card in cards[:30]:
            link_match = re.search(r'href="(/fiche/[^"]+\.html)"', card)
            title_match = re.search(r'class="title-3"[^>]*>.*?<a[^>]*>(.*?)</a>', card, re.DOTALL)
            price_match = re.search(r'class="price"[^>]*>(.*?)</div>', card, re.DOTALL)
            if not (link_match and title_match and price_match):
                continue
            full_url = f"https://www.ldlc.com{link_match.group(1)}"
            title = unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
            raw_price = unescape(re.sub(r"<[^>]+>", " ", price_match.group(1))).strip()
            price = parse_price_eur(raw_price)
            offers.append(
                Offer(
                    offer_id=f"ldlc:{full_url}",
                    source=source_name,
                    title=title,
                    price_eur=price,
                    url=full_url,
                    model=detect_target_model(title) or "",
                )
            )
    return offers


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


def fetch_leboncoin_from_imap(config: Config) -> list[Offer]:
    """Read unread Leboncoin alert emails via IMAP and extract GPU offers."""
    offers: list[Offer] = []
    if not config.imap_email or not config.imap_password:
        return offers

    try:
        with imaplib.IMAP4_SSL(config.imap_host, config.imap_port, timeout=15) as mail:
            mail.login(config.imap_email, config.imap_password)
            mail.select("INBOX")
            status, data = mail.search(None, '(UNSEEN FROM "leboncoin")')
            if status != "OK" or not data or not data[0]:
                return offers

            for msg_id in data[0].split()[-20:]:
                _, msg_data = mail.fetch(msg_id, "(RFC822)")
                if not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                msg = message_from_bytes(msg_data[0][1])
                subject = _decode_mime_header(msg.get("Subject"))
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        ctype = part.get_content_type()
                        if ctype in ("text/plain", "text/html"):
                            payload = part.get_payload(decode=True)
                            if payload:
                                body += payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                else:
                    payload = msg.get_payload(decode=True)
                    if payload:
                        body = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")

                ad_urls = re.findall(r"https://www\.leboncoin\.fr/ad/[^\s\"'<>]+", body)
                plain_body = unescape(re.sub(r"<[^>]+>", " ", body))
                price = parse_price_eur(f"{subject} {plain_body}")
                for ad_url in dict.fromkeys(ad_urls):
                    clean_url = ad_url.split("?")[0]
                    offers.append(
                        Offer(
                            offer_id=f"lbc:{clean_url}",
                            source="Leboncoin (Alerte Email)",
                            title=subject or "Nouvelle annonce Leboncoin",
                            price_eur=price,
                            url=clean_url,
                            model=detect_target_model(f"{subject} {plain_body}") or "",
                            details=plain_body[:300],
                        )
                    )
    except Exception as exc:
        print(f"[Leboncoin IMAP] Erreur: {exc}")
    return offers


def collect_all_offers(config: Config) -> list[Offer]:
    """Collect offers from all configured sources."""
    all_offers: list[Offer] = []
    all_offers.extend(fetch_dealabs())
    all_offers.extend(fetch_hardware_fr())
    all_offers.extend(fetch_ldlc())
    all_offers.extend(fetch_leboncoin_from_imap(config))
    return all_offers
