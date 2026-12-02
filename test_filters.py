"""Unit tests for GPU plausibility filtering and price parsing."""

from pathlib import Path
import unittest

from config import Config
from filters import Offer, detect_target_model, is_plausible_offer, parse_price_eur


def _test_config() -> Config:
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
    )


class FilterTests(unittest.TestCase):
    def test_detect_target_model(self) -> None:
        self.assertEqual(detect_target_model("Sapphire Nitro+ RX 7800 XT 16GB"), "RX 7800 XT")
        self.assertEqual(detect_target_model("AMD Radeon 6800XT XFX"), "RX 6800 XT")
        self.assertIsNone(detect_target_model("RTX 4070 Super"))

    def test_parse_price_eur(self) -> None:
        self.assertEqual(parse_price_eur("420 €"), 420.0)
        self.assertEqual(parse_price_eur("499,99 EUR"), 499.99)
        self.assertEqual(parse_price_eur("1 250 €"), 1250.0)
        self.assertIsNone(parse_price_eur("Prix a debattre"))

    def test_accepts_valid_offers(self) -> None:
        cfg = _test_config()
        offer = Offer(
            offer_id="1",
            source="eBay.fr",
            title="Sapphire RX 7800 XT 16 Go Tres bon etat",
            price_eur=480.0,
            url="https://example.com/1",
        )
        ok, reason, model = is_plausible_offer(offer, cfg)
        self.assertTrue(ok, reason)
        self.assertEqual(model, "RX 7800 XT")

    def test_rejects_traps_and_overpriced(self) -> None:
        cfg = _test_config()
        traps = [
            Offer("1", "eBay", "RX 6800 XT HS pour pieces", 250.0, "https://example.com/1"),
            Offer("2", "eBay", "Waterblock EKWB RX 6800 XT", 220.0, "https://example.com/2"),
            Offer("3", "eBay", "PC Gamer RX 7800 XT Ryzen 7", 500.0, "https://example.com/3"),
            Offer("4", "eBay", "GeForce 6800 XT collector", 300.0, "https://example.com/4"),
            Offer("5", "eBay", "RX 6800 XT Sapphire", 600.0, "https://example.com/5"),
            Offer("6", "eBay", "RX 6800 XT boite vide", 210.0, "https://example.com/6"),
        ]
        for trap in traps:
            ok, _, _ = is_plausible_offer(trap, cfg)
            self.assertFalse(ok, f"Should reject: {trap.title}")


if __name__ == "__main__":
    unittest.main()
