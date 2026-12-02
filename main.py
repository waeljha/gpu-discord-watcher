"""Main runner for gpu-discord-watcher."""

import argparse
import time

from config import Config
from discord_sender import send_discord_alert, send_startup_ping
from filters import is_plausible_offer
from sources import collect_all_offers
from storage import OfferStore


def run_once(config: Config, store: OfferStore, dry_run: bool = False) -> int:
    """Scan all sources once, filter plausible offers, and notify Discord."""
    offers = collect_all_offers(config)
    sent_count = 0

    for offer in offers:
        if store.has_seen(offer.offer_id):
            continue

        valid, reason, model = is_plausible_offer(offer, config)
        if not valid or not model:
            continue

        print(f"[MATCH] {offer.source} | {model} | {offer.price_eur} EUR | {offer.title} -> {offer.url}")
        if dry_run:
            sent_count += 1
            continue

        if send_discord_alert(config.discord_webhook_url, offer, model):
            store.mark_seen(offer.offer_id, offer.source, offer.title, offer.price_eur, offer.url)
            sent_count += 1
            time.sleep(1)  # respect Discord webhook rate limits

    return sent_count


def main() -> None:
    parser = argparse.ArgumentParser(description="Surveillance RX 6800 XT / RX 7800 XT -> Discord")
    parser.add_argument("--once", action="store_true", help="Execute un seul scan puis quitte")
    parser.add_argument("--dry-run", action="store_true", help="Affiche les offres sans envoyer sur Discord")
    parser.add_argument("--test-webhook", action="store_true", help="Envoie un message test sur Discord")
    args = parser.parse_args()

    config = Config.load()
    if not args.dry_run and not config.discord_webhook_url:
        print("ERREUR: DISCORD_WEBHOOK_URL manquant dans .env (copie .env.example en .env).")
        raise SystemExit(1)

    if args.test_webhook:
        from filters import Offer
        test_offer = Offer(
            offer_id="test",
            source="Test Webhook",
            title="GPU Watcher est bien connecte a ton salon Discord !",
            price_eur=450.0,
            url="https://www.dealabs.com/groupe/cartes-graphiques",
        )
        ok = send_discord_alert(config.discord_webhook_url, test_offer, "RX 7800 XT")
        print("Webhook test OK !" if ok else "Echec du webhook test.")
        return

    store = OfferStore(config.db_path)

    if args.once:
        count = run_once(config, store, dry_run=args.dry_run)
        print(f"Scan termine: {count} offre(s) plausible(s) trouvee(s).")
        return

    print(
        f"Demarrage GPU Watcher (RX 6800 XT <= {config.max_price_6800xt:.0f} EUR, "
        f"RX 7800 XT <= {config.max_price_7800xt:.0f} EUR, intervalle {config.check_interval_seconds}s)..."
    )
    if send_startup_ping(config.discord_webhook_url, config.max_price_6800xt, config.max_price_7800xt):
        print("[Discord] Message de test au demarrage envoye !")
    while True:
        try:
            count = run_once(config, store, dry_run=args.dry_run)
            print(f"[Cycle] {count} nouvelle(s) alerte(s) envoyee(s).")
        except KeyboardInterrupt:
            print("Arret demande par l'utilisateur.")
            break
        except Exception as exc:
            print(f"[Erreur cycle] {exc}")
        time.sleep(config.check_interval_seconds)


if __name__ == "__main__":
    main()
