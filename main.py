"""Main runner & CLI for gpu-discord-watcher v2."""

from __future__ import annotations

import argparse
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sys
import time
import webbrowser

from config import Config, is_digest_due, is_quiet_time
from dashboard import generate_dashboard_html
from discord_sender import (
    send_daily_digest,
    send_discord_alert,
    send_scan_summary,
    send_source_health_warning,
    send_startup_ping,
)
from filters import Offer, assess_offer
from sources import collect_all_offers_detailed
from storage import OfferStore

logger = logging.getLogger("gpu_watcher")


def _setup_logging(log_path: Path | None, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    root_logger = logging.getLogger("gpu_watcher")
    root_logger.setLevel(level)
    root_logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Ensure UTF-8 console output on Windows
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(level)
    console.setFormatter(fmt)
    root_logger.addHandler(console)

    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
            )
            file_handler.setLevel(level)
            file_handler.setFormatter(fmt)
            root_logger.addHandler(file_handler)
        except OSError as exc:
            root_logger.warning("Impossible d'ouvrir le fichier de log %s: %s", log_path, exc)


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


class SingleInstanceLock:
    """Prevent duplicate background watcher processes from spamming Discord."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self.acquired = False

    def __enter__(self) -> "SingleInstanceLock":
        if self.lock_path.exists():
            try:
                old_pid = int(self.lock_path.read_text(encoding="utf-8").strip())
                if old_pid != os.getpid() and _is_pid_running(old_pid):
                    raise RuntimeError(
                        f"Une instance de GPU Watcher tourne déjà en arrière-plan (PID {old_pid}). "
                        "Utilise stop.bat pour l'arrêter avant d'en relancer une."
                    )
            except ValueError:
                pass
        self.lock_path.write_text(str(os.getpid()), encoding="utf-8")
        self.acquired = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.acquired and self.lock_path.exists():
            try:
                current = self.lock_path.read_text(encoding="utf-8").strip()
                if current == str(os.getpid()):
                    self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass


def run_once(
    config: Config,
    store: OfferStore,
    dry_run: bool = False,
    verbose: bool = False,
) -> int:
    """Scan all enabled sources concurrently, assess deals, and notify Discord."""
    offers, reports = collect_all_offers_detailed(config, store=store, dry_run=dry_run)

    # Log per-source summary & alert if a source fails 5 times consecutively
    summary_parts = []
    for rep in reports:
        if rep.error:
            summary_parts.append(f"{rep.source_key}:ERR")
            if not dry_run and config.discord_webhook_url:
                stats_health = {
                    h["source"]: h for h in store.get_stats().get("source_health", [])
                }
                h_row = stats_health.get(rep.display_name)
                if h_row and int(h_row.get("consecutive_failures") or 0) == 5:
                    send_source_health_warning(
                        config.discord_webhook_url,
                        rep.display_name,
                        5,
                        rep.error,
                    )
        else:
            summary_parts.append(f"{rep.source_key}:{len(rep.offers)} ({rep.duration_ms}ms)")

    logger.info("Sources scannées [%s] -> %d annonces brutes", ", ".join(summary_parts), len(offers))

    # Sort best deals first so highest-scoring deals notify first!
    valid_candidates: list[tuple[Offer, object, object]] = []
    rejected_count = 0

    for offer in offers:
        assessment = assess_offer(offer, config)
        if not assessment.is_valid or not assessment.model:
            rejected_count += 1
            if verbose:
                logger.debug(
                    "[REJET] %-18s | %-28s | %s (%s)",
                    offer.source[:18],
                    assessment.reason,
                    offer.title[:70],
                    f"{offer.price_eur} €" if offer.price_eur is not None else "sans prix",
                )
            continue

        decision = store.evaluate_notification(
            offer.offer_id,
            assessment.effective_price,
            min_drop_eur=config.price_drop_alert_eur,
        )
        if not decision.should_notify:
            if verbose:
                logger.debug("[DEJA VU] %s (%s €)", offer.title[:65], assessment.effective_price)
            continue

        valid_candidates.append((offer, assessment, decision))

    valid_candidates.sort(key=lambda item: item[1].score, reverse=True)
    sent_count = 0

    for offer, assessment, decision in valid_candidates:
        tag = "BAISSE DE PRIX" if decision.is_price_drop else assessment.verdict
        perf_str = (
            f" | {assessment.perf.eur_per_fps:.2f} EUR/FPS"
            if assessment.perf is not None
            else ""
        )
        logger.info(
            "[%s] %s | %s | %.2f EUR%s | Score %d/100 | %s -> %s",
            tag,
            offer.source,
            assessment.model,
            assessment.effective_price or 0.0,
            perf_str,
            assessment.score,
            offer.title,
            offer.url,
        )
        if dry_run:
            sent_count += 1
            continue

        market_ctx = store.get_market_context(
            assessment.model,
            assessment.effective_price,
            offer.condition,
            exclude_offer_id=offer.offer_id,
        )

        if send_discord_alert(
            config.discord_webhook_url,
            offer,
            assessment.model,
            assessment=assessment,
            market_ctx=market_ctx,
            is_price_drop=decision.is_price_drop,
            previous_price=decision.previous_price,
            config=config,
        ):
            store.mark_seen(
                offer.offer_id,
                offer.source,
                offer.title,
                offer.price_eur,
                offer.url,
                model=assessment.model,
                shipping_eur=offer.shipping_eur,
                aib_label=assessment.aib.label if (assessment.aib.brand or assessment.aib.series) else "",
                score=assessment.score,
                verdict=assessment.verdict,
                condition=offer.condition,
                image_url=offer.image_url,
                fps_1440p=assessment.perf.fps_1440p if assessment.perf else None,
                eur_per_fps=assessment.perf.eur_per_fps if assessment.perf else None,
            )
            sent_count += 1
            time.sleep(1.0)  # polite pacing for Discord webhooks

    if verbose:
        logger.debug("Bilan filtrage : %d retenue(s), %d écartée(s).", sent_count, rejected_count)

    if not dry_run and config.discord_webhook_url:
        # 1. Evening 20:00 Daily Digest (once per day, Europe/Paris time)
        digest_due, today_paris = is_digest_due(
            config.daily_digest_time, store.get_meta("last_digest_date")
        )
        if digest_due and today_paris:
            if send_daily_digest(
                config.discord_webhook_url, store.get_daily_digest_data(), config=config
            ):
                store.set_meta("last_digest_date", today_paris)
                logger.info("[Discord] Bilan quotidien de 20h envoyé (%s).", today_paris)

        # 2. Scan summary heartbeat (muted when 0 offers during 02:00-06:30 quiet hours, UNLESS triggered manually)
        if config.heartbeat_on_run:
            is_manual_trigger = os.getenv("GITHUB_EVENT_NAME", "").strip() == "workflow_dispatch"
            in_quiet = is_quiet_time(config.quiet_hours)
            if sent_count == 0 and in_quiet and not is_manual_trigger:
                logger.info(
                    "Mode nuit calme (%s, heure de Paris) : compte-rendu '0 offre' masqué.",
                    config.quiet_hours,
                )
            else:
                sources_ok = sum(1 for rep in reports if not rep.error)
                send_scan_summary(
                    config.discord_webhook_url,
                    sources_ok=sources_ok,
                    sources_total=len(reports),
                    raw_offers=len(offers),
                    sent_count=sent_count,
                    next_scan_seconds=config.check_interval_seconds,
                    config=config,
                )

    return sent_count


def _print_stats(config: Config, store: OfferStore) -> None:
    stats = store.get_stats()
    print("\n=== 📊 STATISTIQUES GPU DISCORD WATCHER ===")
    print(f"Base SQLite      : {config.db_path}")
    print(f"Cibles actives   : {config.targets_summary()}")
    print(f"Offres envoyées  : {stats['total_offers']}")
    best_r = stats.get("best_ratio")
    if best_r and best_r.get("eur_per_fps") is not None:
        print(
            f"Meilleur €/FPS   : {best_r['eur_per_fps']:.2f} €/FPS "
            f"({best_r['model']} à {best_r['price_eur']:.0f} €)"
        )

    if stats["by_model"]:
        print("\n--- Par modèle GPU ---")
        for row in stats["by_model"]:
            print(
                f"  • {row['model']:<16} : {row['count']:>3} offre(s) | "
                f"Min: {row['min_price']} € | Moy: {row['avg_price']} € | Max: {row['max_price']} €"
            )

    if stats["by_source"]:
        print("\n--- Par source ---")
        for row in stats["by_source"]:
            print(
                f"  • {row['source']:<28} : {row['count']:>3} offre(s) (dès {row['min_price']} €)"
            )

    if stats["source_health"]:
        print("\n--- Santé des sources ---")
        for h in stats["source_health"]:
            state = "OK" if int(h["consecutive_failures"] or 0) == 0 else f"ERR x{h['consecutive_failures']}"
            print(
                f"  • {h['source']:<30} : {state:<8} | {h['offers_count']:>3} lues | "
                f"{h['duration_ms']:>4} ms | {h['last_run_at']}"
            )
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Surveillance multi-sources GPU -> Discord (avec AIB Tiering, Score & Dashboard)"
    )
    parser.add_argument("--once", action="store_true", help="Exécute un seul scan puis quitte")
    parser.add_argument("--dry-run", action="store_true", help="Affiche les offres sans envoyer sur Discord")
    parser.add_argument("--verbose", "-v", action="store_true", help="Affiche le détail des offres rejetées")
    parser.add_argument("--test-webhook", action="store_true", help="Envoie une alerte de démonstration sur Discord")
    parser.add_argument("--stats", action="store_true", help="Affiche les statistiques de la base SQLite")
    parser.add_argument("--export-csv", metavar="FICHIER", help="Exporte l'historique des offres en CSV")
    parser.add_argument("--report", action="store_true", help="Génère le tableau de bord interactif dashboard.html")
    parser.add_argument("--open", action="store_true", help="Ouvre dashboard.html dans le navigateur (avec --report)")
    args = parser.parse_args()

    config = Config.load()
    _setup_logging(config.log_path, verbose=args.verbose)
    store = OfferStore(config.db_path)

    if args.stats:
        _print_stats(config, store)
        return

    if args.export_csv:
        out = Path(args.export_csv)
        count = store.export_csv(out)
        logger.info("Export CSV terminé : %d offre(s) exportée(s) vers %s", count, out.resolve())
        return

    if args.report:
        html_path = generate_dashboard_html(config, store)
        logger.info("Tableau de bord généré : %s", html_path.resolve())
        if args.open:
            webbrowser.open(html_path.resolve().as_uri())
        return

    if not args.dry_run and not config.discord_webhook_url:
        logger.error("DISCORD_WEBHOOK_URL manquant dans .env (copie .env.example en .env).")
        raise SystemExit(1)

    if args.test_webhook:
        test_offer = Offer(
            offer_id="test:demo",
            source="Dealabs",
            title="Sapphire Nitro+ AMD Radeon RX 7800 XT 16 Go GDDR6",
            price_eur=439.99,
            shipping_eur=0.0,
            url="https://www.dealabs.com/groupe/cartes-graphiques",
            merchant="Amazon.fr",
            condition="Neuf",
            temperature=245,
            promo_code="GPU10",
        )
        demo_assessment = assess_offer(test_offer, config)
        ok = send_discord_alert(
            config.discord_webhook_url,
            test_offer,
            demo_assessment.model or "RX 7800 XT",
            assessment=demo_assessment,
            config=config,
        )
        logger.info("Webhook test envoyé avec succès !" if ok else "Échec du webhook test.")
        return

    if args.once:
        count = run_once(config, store, dry_run=args.dry_run, verbose=args.verbose)
        generate_dashboard_html(config, store)
        logger.info("Scan unique terminé : %d offre(s) retenue(s).", count)
        return

    lock_file = config.db_path.parent / ".watcher.pid"
    try:
        with SingleInstanceLock(lock_file):
            logger.info(
                "Démarrage GPU Watcher v2 (%s | intervalle %ds)...",
                config.targets_summary(),
                config.check_interval_seconds,
            )
            if not args.dry_run and send_startup_ping(
                config.discord_webhook_url,
                config.max_price_6800xt,
                config.max_price_7800xt,
                config=config,
            ):
                logger.info("[Discord] Message de démarrage envoyé.")

            while True:
                try:
                    count = run_once(config, store, dry_run=args.dry_run, verbose=args.verbose)
                    generate_dashboard_html(config, store)
                    logger.info("[Cycle terminé] %d nouvelle(s) alerte(s) envoyée(s).", count)
                except KeyboardInterrupt:
                    logger.info("Arrêt demandé par l'utilisateur.")
                    break
                except Exception as exc:
                    logger.exception("[Erreur cycle] %s", exc)
                try:
                    time.sleep(config.check_interval_seconds)
                except KeyboardInterrupt:
                    logger.info("Arrêt demandé par l'utilisateur.")
                    break
    except RuntimeError as lock_err:
        logger.error(str(lock_err))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
