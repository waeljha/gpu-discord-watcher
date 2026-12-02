"""Comprehensive unit tests for gpu-discord-watcher v2."""

from __future__ import annotations

import contextlib
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import unittest

from benchmarks import compute_perf_metrics, lookup_1440p_fps
from config import Config, _strip_inline_comment, is_digest_due, is_quiet_time, save_runtime_overrides
from dashboard import generate_dashboard_html
from filters import (
    Offer,
    assess_offer,
    detect_aib_info,
    detect_target_model,
    extract_contextual_price,
    is_plausible_offer,
    parse_price_eur,
)
from sources import (
    _extract_jsonld_offers,
    parse_eu_pepper_xml,
    parse_keepa_or_ccc_xml,
    parse_leboncoin_email_body,
)
from storage import OfferStore


def _test_config(extra_targets: str = "") -> Config:
    return Config(
        discord_webhook_url="",
        check_interval_seconds=300,
        min_price_eur=200.0,
        max_price_6800xt=450.0,
        max_price_7800xt=530.0,
        imap_host="imap.gmail.com",
        imap_port=993,
        imap_email="",
        imap_password="",
        db_path=Path("test.db"),
        extra_targets_raw=extra_targets,
    )


class FilterAndScoringTests(unittest.TestCase):
    def test_inline_env_comments(self) -> None:
        self.assertEqual(_strip_inline_comment("450 # plafond 6800XT"), "450")
        self.assertEqual(
            _strip_inline_comment("https://discord.com/api/webhooks/123/abc#frag"),
            "https://discord.com/api/webhooks/123/abc#frag",
        )
        self.assertEqual(_strip_inline_comment('"RX 7900 GRE:550" # test'), "RX 7900 GRE:550")

    def test_detect_target_model_and_extra_targets(self) -> None:
        cfg = _test_config(extra_targets="RX 7900 GRE:560, RX 7900 XT:650, RTX 4070 Super:540")
        self.assertEqual(detect_target_model("Sapphire Nitro+ RX 7800 XT 16GB", cfg.targets), "RX 7800 XT")
        self.assertEqual(detect_target_model("AMD Radeon 6800XT XFX", cfg.targets), "RX 6800 XT")
        self.assertEqual(detect_target_model("PowerColor Hellhound RX 7900 GRE", cfg.targets), "RX 7900 GRE")
        self.assertEqual(detect_target_model("ASUS Dual RTX 4070 Super OC", cfg.targets), "RTX 4070 Super")
        # Ensure RX 7900 XTX does NOT falsely match RX 7900 XT target!
        self.assertIsNone(detect_target_model("Sapphire Pulse RX 7900 XTX 24GB", cfg.targets))
        # Ensure RTX 4070 non-Super does NOT match RTX 4070 Super!
        self.assertIsNone(detect_target_model("MSI Ventus RTX 4070 12GB", cfg.targets))
        # Ensure laptop 6800M does NOT match desktop 6800 XT
        self.assertIsNone(detect_target_model("ASUS ROG Strix RX 6800M", cfg.targets))

    def test_parse_price_eur_advanced_formats(self) -> None:
        self.assertEqual(parse_price_eur("420 €"), 420.0)
        self.assertEqual(parse_price_eur("499,99 EUR"), 499.99)
        self.assertEqual(parse_price_eur("1 250 €"), 1250.0)
        self.assertEqual(parse_price_eur("449€95"), 449.95)
        self.assertEqual(parse_price_eur("€ 435.50"), 435.50)
        # Must skip leading coupon/shipping noise and pick real GPU price!
        self.assertEqual(
            parse_price_eur("[-50€ avec code PROMO] Sapphire RX 7800 XT à 459,99€"),
            459.99,
        )
        self.assertEqual(
            parse_price_eur("Livraison à 5,99€ - XFX RX 6800 XT à 389€"),
            389.0,
        )
        self.assertIsNone(parse_price_eur("Prix a debattre"))

    def test_contextual_price_in_multi_item_hfr_post(self) -> None:
        cfg = _test_config()
        hfr_post = (
            "Bonjour, je vends ma config :\n"
            "- Ventirad Noctua NH-D15 : 65€ in\n"
            "- Kit DDR5 32Go 6000MHz : 85€\n"
            "- Sapphire Nitro+ RX 7800 XT 16 Go boîte complète : 430€ fdpin\n"
            "- Alimentation Corsair 850W : 90€\n"
        )
        price = extract_contextual_price(hfr_post, "RX 7800 XT", cfg.targets)
        self.assertEqual(price, 430.0)

    def test_no_longer_false_rejects_legitimate_listings(self) -> None:
        """Verify fixed false-positive bugs from v1 (RoHS, backplate, RTX comparison, recherchée)."""
        cfg = _test_config()
        legit_offers = [
            Offer(
                "1",
                "Dealabs",
                "Sapphire Pulse RX 7800 XT 16 Go avec backplate métal (concurrente RTX 4070)",
                449.0,
                "https://example.com/1",
                details="Certifiée RoHS, carte très recherchée pour le 1440p, ventirad silencieux.",
            ),
            Offer(
                "2",
                "Hardware.fr",
                "[VDS] RX 6800 XT MERC 319 + RTX 3060 Ti",
                370.0,
                "https://example.com/2",
            ),
        ]
        for offer in legit_offers:
            ok, reason, _ = is_plausible_offer(offer, cfg)
            self.assertTrue(ok, f"Should accept '{offer.title}', got: {reason}")

    def test_rejects_traps_shipping_overflow_and_sold_threads(self) -> None:
        cfg = _test_config()
        traps = [
            Offer("1", "eBay", "RX 6800 XT HS pour pieces", 250.0, "https://example.com/1"),
            Offer("2", "eBay", "Waterblock EKWB RX 6800 XT", 220.0, "https://example.com/2"),
            Offer("3", "eBay", "PC Gamer RX 7800 XT Ryzen 7", 500.0, "https://example.com/3"),
            Offer("4", "eBay", "GeForce 6800 XT collector", 300.0, "https://example.com/4"),
            Offer("5", "eBay", "RX 6800 XT Sapphire", 600.0, "https://example.com/5"),
            Offer("6", "eBay", "RX 6800 XT boite vide", 210.0, "https://example.com/6"),
            Offer("7", "HFR", "[VDS][VENDU] RX 7800 XT Pulse", 400.0, "https://example.com/7"),
            Offer("8", "HFR", "[ACH] Cherche RX 6800 XT max 350€", 350.0, "https://example.com/8"),
            Offer("9", "eBay", "Backplate seule pour RX 7800 XT", 220.0, "https://example.com/9"),
            # 445€ + 20€ shipping = 465€ > 450€ max for RX 6800 XT!
            Offer("10", "eBay", "XFX RX 6800 XT", 445.0, "https://example.com/10", shipping_eur=20.0),
        ]
        for trap in traps:
            ok, _, _ = is_plausible_offer(trap, cfg)
            self.assertFalse(ok, f"Should reject: {trap.title}")

    def test_aib_tier_and_pepite_scoring(self) -> None:
        cfg = _test_config()
        aib = detect_aib_info("Carte graphique Nitro+ RX 7800 XT 16 Go")
        self.assertEqual(aib.brand, "Sapphire")
        self.assertEqual(aib.series, "Nitro+")
        self.assertEqual(aib.tier, "S")

        pepite = Offer(
            "p1",
            "Dealabs",
            "Sapphire Nitro+ RX 7800 XT 16 Go",
            429.0,
            "https://example.com/p1",
            condition="Neuf",
        )
        res = assess_offer(pepite, cfg)
        self.assertTrue(res.is_valid)
        self.assertEqual(res.verdict, "PEPITE")
        self.assertGreaterEqual(res.score, 70)


class StorageAndSourcesTests(unittest.TestCase):
    def test_sqlite_migration_and_price_drop_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "legacy.db"
            # Simulate legacy v1 database schema
            with contextlib.closing(sqlite3.connect(db_file)) as conn, conn:
                conn.execute(
                    """
                    CREATE TABLE seen_offers (
                        offer_id TEXT PRIMARY KEY,
                        source TEXT NOT NULL,
                        title TEXT NOT NULL,
                        price_eur REAL,
                        url TEXT NOT NULL,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO seen_offers (offer_id, source, title, price_eur, url) VALUES (?, ?, ?, ?, ?)",
                    ("id1", "Dealabs", "Sapphire RX 6800 XT", 440.0, "https://example.com/1"),
                )

            store = OfferStore(db_file)
            self.assertTrue(store.has_seen("id1"))

            # Same price -> do not notify
            dec_same = store.evaluate_notification("id1", 440.0, min_drop_eur=15.0)
            self.assertFalse(dec_same.should_notify)

            # Small 5 EUR drop -> do not notify
            dec_small = store.evaluate_notification("id1", 435.0, min_drop_eur=15.0)
            self.assertFalse(dec_small.should_notify)

            # Big 45 EUR drop (440 -> 395) -> notify as price drop!
            dec_drop = store.evaluate_notification("id1", 395.0, min_drop_eur=15.0)
            self.assertTrue(dec_drop.should_notify)
            self.assertTrue(dec_drop.is_price_drop)
            self.assertEqual(dec_drop.previous_price, 440.0)

            store.mark_seen("id1", "Dealabs", "Sapphire RX 6800 XT", 395.0, "https://example.com/1", model="RX 6800 XT", score=82, verdict="PEPITE")
            # Subsequent check at 395 EUR -> already notified at new low!
            dec_after = store.evaluate_notification("id1", 395.0, min_drop_eur=15.0)
            self.assertFalse(dec_after.should_notify)

            # Dashboard & CSV export smoke test
            cfg = _test_config()
            html_out = Path(tmp) / "dashboard.html"
            generate_dashboard_html(cfg, store, html_out)
            self.assertTrue(html_out.exists())
            self.assertIn("Sapphire RX 6800 XT", html_out.read_text(encoding="utf-8"))

            csv_out = Path(tmp) / "export.csv"
            self.assertEqual(store.export_csv(csv_out), 1)

    def test_leboncoin_multi_ad_email_parsing(self) -> None:
        cfg = _test_config()
        sample_email = """
        <div>
          <div>
            <a href="https://www.leboncoin.fr/ad/accessoires_informatique/2800000001?utm=mail">
              Sapphire Pulse RX 6800 XT 16Go
            </a>
            <span>360 €</span>
          </div>
          <hr>
          <div>
            <a href="https://www.leboncoin.fr/ad/accessoires_informatique/2800000002?utm=mail">
              ASUS TUF RX 7800 XT OC
            </a>
            <span>465 €</span>
          </div>
        </div>
        """
        ads = parse_leboncoin_email_body("Nouvelles annonces Leboncoin", sample_email, cfg.targets)
        self.assertEqual(len(ads), 2)
        self.assertEqual(ads[0].model, "RX 6800 XT")
        self.assertEqual(ads[0].price_eur, 360.0)
        self.assertEqual(ads[1].model, "RX 7800 XT")
        self.assertEqual(ads[1].price_eur, 465.0)

    def test_jsonld_extractor(self) -> None:
        cfg = _test_config()
        html = """
        <html><head>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "ItemList",
          "itemListElement": [
            {
              "@type": "Product",
              "name": "XFX Speedster MERC 319 RX 7800 XT",
              "image": "https://example.com/gpu.jpg",
              "offers": {
                "price": "459.95",
                "availability": "https://schema.org/InStock",
                "url": "/fiche/PB001.html"
              }
            }
          ]
        }
        </script>
        </head></html>
        """
        extracted = _extract_jsonld_offers(
            html, "LDLC Reconditionné", "https://www.ldlc.com", "ldlc", "Reconditionné", cfg.targets
        )
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0].price_eur, 459.95)
        self.assertEqual(extracted[0].model, "RX 7800 XT")
        self.assertEqual(extracted[0].url, "https://www.ldlc.com/fiche/PB001.html")

    def test_1440p_fps_and_eur_per_fps_parity(self) -> None:
        cfg = _test_config(extra_targets="RX 7900 GRE:560")
        self.assertEqual(lookup_1440p_fps("RX 6800 XT"), 112.0)
        self.assertEqual(lookup_1440p_fps("RX 7800 XT"), 119.0)
        self.assertEqual(lookup_1440p_fps("RX 7900 GRE"), 131.0)

        perf = compute_perf_metrics("RX 6800 XT", 360.0, ("RX 7800 XT", "RX 6800 XT"))
        self.assertIsNotNone(perf)
        assert perf is not None
        self.assertAlmostEqual(perf.eur_per_fps, 3.21, places=2)
        self.assertIn("RX 7800 XT à 382 €", perf.equivalent_note)

        offer = Offer(
            "eu1",
            "Deals Europe 🇩🇪",
            "XFX Speedster MERC 319 RX 6800 XT",
            350.0,
            "https://example.com/eu1",
            shipping_eur=5.5,
            condition="Neuf",
        )
        res = assess_offer(offer, cfg)
        self.assertTrue(res.is_valid)
        self.assertIsNotNone(res.perf)
        assert res.perf is not None
        self.assertAlmostEqual(res.perf.eur_per_fps, round(355.5 / 112.0, 2), places=2)

    def test_eu_pepper_and_keepa_ccc_parsers_and_multilang_traps(self) -> None:
        cfg = _test_config()
        mydealz_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:pepper="http://www.pepper.com/rss" xmlns:media="http://search.yahoo.com/mrss/">
          <channel>
            <item>
              <title>Sapphire Pulse Radeon RX 7800 XT 16GB - 449,00€</title>
              <link>https://www.mydealz.de/deals/sapphire-rx-7800-xt-12345</link>
              <description>Top Preis bei Amazon.de</description>
              <pepper:merchant name="Amazon.de" price="449,00€"/>
              <media:content url="https://example.com/7800xt.jpg"/>
            </item>
            <item>
              <title>PowerColor RX 7800 XT MindStar - 439€</title>
              <link>https://www.mydealz.de/deals/mindfactory-7800xt-99999</link>
              <description>Nur Versand in Deutschland</description>
              <pepper:merchant name="Mindfactory" price="439,00€"/>
            </item>
          </channel>
        </rss>
        """
        eu_offers = parse_eu_pepper_xml(mydealz_xml, "🇩🇪", "mydealz.de", cfg)
        # Strict FR shipping keeps Amazon.de and drops Mindfactory!
        self.assertEqual(len(eu_offers), 1)
        self.assertEqual(eu_offers[0].price_eur, 449.0)
        self.assertEqual(eu_offers[0].shipping_eur, 5.5)
        self.assertIn("Amazon.de", eu_offers[0].merchant)

        # CamelCamelCamel Atom feed test
        ccc_atom = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>ASUS TUF Gaming Radeon RX 7800 XT OC - 459,99 €</title>
            <link href="https://www.amazon.de/dp/B0CGVQ7800?tag=ccc"/>
            <summary>Amazon price dropped to 459,99 EUR</summary>
          </entry>
        </feed>
        """
        ccc_offers = parse_keepa_or_ccc_xml(ccc_atom, cfg)
        self.assertEqual(len(ccc_offers), 1)
        self.assertEqual(ccc_offers[0].offer_id, "amzeu:Amazon.de:B0CGVQ7800")
        self.assertEqual(ccc_offers[0].price_eur, 459.99)
        self.assertEqual(ccc_offers[0].model, "RX 7800 XT")

        # Multi-language EU traps (DE / ES / IT / EN)
        eu_traps = [
            Offer("t1", "mydealz", "Sapphire RX 6800 XT Defekt für Bastler", 240.0, "https://x/1"),
            Offer("t2", "mydealz", "ASUS RX 7800 XT nur OVP Leerkarton", 210.0, "https://x/2"),
            Offer("t3", "Chollometro", "XFX RX 6800 XT solo caja vacía", 220.0, "https://x/3"),
            Offer("t4", "Pepper.it", "RX 7800 XT difettosa per pezzi", 250.0, "https://x/4"),
            Offer("t5", "eBay", "RX 7800 XT broken for parts only", 260.0, "https://x/5"),
        ]
        for trap in eu_traps:
            ok, _, _ = is_plausible_offer(trap, cfg)
            self.assertFalse(ok, f"Should reject EU trap: {trap.title}")

    def test_quiet_hours_2h_to_6h30_and_20h_digest(self) -> None:
        win = "02:00-06:30"
        self.assertFalse(is_quiet_time(win, datetime(2026, 12, 2, 1, 59)))
        self.assertTrue(is_quiet_time(win, datetime(2026, 12, 2, 2, 0)))
        self.assertTrue(is_quiet_time(win, datetime(2026, 12, 2, 4, 15)))
        self.assertTrue(is_quiet_time(win, datetime(2026, 12, 2, 6, 29)))
        self.assertFalse(is_quiet_time(win, datetime(2026, 12, 2, 6, 30)))

        due_before, _ = is_digest_due("20:00", "", datetime(2026, 12, 2, 19, 55))
        self.assertFalse(due_before)
        due_at, d_str = is_digest_due("20:00", "", datetime(2026, 12, 2, 20, 10))
        self.assertTrue(due_at)
        self.assertEqual(d_str, "2026-12-02")
        # Already sent today -> False
        due_again, _ = is_digest_due("20:00", "2026-12-02", datetime(2026, 12, 2, 20, 25))
        self.assertFalse(due_again)

    def test_near_budget_and_seller_trust_analysis(self) -> None:
        cfg = _test_config()
        # Tier S Nitro+ at 542 EUR (12 EUR over 530 EUR max, within 25 EUR near-budget) -> PRESQUE!
        near_tier_s = Offer(
            "nb1",
            "Dealabs",
            "Sapphire Nitro+ RX 7800 XT 16 Go",
            542.0,
            "https://example.com/nb1",
            condition="Occasion",
        )
        res_near = assess_offer(near_tier_s, cfg)
        self.assertTrue(res_near.is_valid)
        self.assertTrue(res_near.is_near_miss)
        self.assertEqual(res_near.verdict, "PRESQUE")

        # Generic used non-Tier-S card at 542 EUR -> Rejected!
        generic_over = Offer(
            "nb2",
            "Leboncoin (Alerte Email)",
            "Carte RX 7800 XT occasion",
            542.0,
            "https://example.com/nb2",
            condition="Occasion",
        )
        self.assertFalse(assess_offer(generic_over, cfg).is_valid)

        # Red flag scam detection (PayPal entre proches)
        scam_like = Offer(
            "sc1",
            "Leboncoin (Alerte Email)",
            "RX 7800 XT Pulse",
            390.0,
            "https://example.com/sc1",
            details="Paiement PayPal entre proches uniquement, pas de paiement leboncoin.",
            condition="Occasion",
        )
        res_scam = assess_offer(scam_like, cfg)
        self.assertTrue(res_scam.is_valid)
        self.assertEqual(res_scam.trust.level, "WARN")
        self.assertNotEqual(res_scam.verdict, "PEPITE")  # Never crown a shady ad PEPITE!

        # High trust HFR ad with invoice & warranty
        trusted = Offer(
            "tr1",
            "Hardware.fr",
            "[VDS] Sapphire Pulse RX 6800 XT",
            360.0,
            "https://example.com/tr1",
            details="Vendue en boîte complète avec facture fournie, encore sous garantie, jamais miné.",
            condition="Occasion",
        )
        res_trusted = assess_offer(trusted, cfg)
        self.assertEqual(res_trusted.trust.level, "HIGH")

    def test_market_context_new_vs_used_record_and_ignore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            store = OfferStore(tmp_dir / "ctx.db")
            # Seed a Neuf RX 6800 XT at 415 EUR
            store.mark_seen(
                "new1",
                "Dealabs",
                "XFX RX 6800 XT",
                415.0,
                "https://example.com/new1",
                model="RX 6800 XT",
                condition="Neuf",
                score=78,
                verdict="PEPITE",
            )

            # 1) Used RX 6800 XT at 390 EUR -> New-vs-Used note (+25 EUR for Neuf) + All-Time Record Low!
            ctx = store.get_market_context("RX 6800 XT", 390.0, "Occasion", exclude_offer_id="used1")
            self.assertTrue(ctx.is_record_low)
            self.assertEqual(ctx.previous_record_eur, 415.0)
            self.assertIn("415 €", ctx.new_vs_used_note)

            # 2) Ignore button persistence
            store.ignore_offer("spam1")
            self.assertFalse(store.evaluate_notification("spam1", 350.0).should_notify)

            # 3) Runtime overrides (used by /budget & /silence slash commands)
            save_runtime_overrides(
                tmp_dir / "overrides.json",
                {"max_price_7800xt": 495, "quiet_hours": "01:30-07:00"},
            )
            loaded = Config.load(tmp_dir)
            self.assertEqual(loaded.max_price_7800xt, 495.0)
            self.assertEqual(loaded.quiet_hours, "01:30-07:00")


if __name__ == "__main__":
    unittest.main()
