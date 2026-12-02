"""Optional interactive Discord Bot with Slash Commands (/scan, /stats, /budget, /ajouter, /silence)
and interactive '🔕 Ignorer cette annonce' buttons.

Usage (when running 24/7 on a PC or VPS):
  1. pip install discord.py
  2. Add DISCORD_BOT_TOKEN=... and DISCORD_CHANNEL_ID=... to .env
  3. python discord_bot.py
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

from config import Config, is_quiet_time, save_runtime_overrides
from filters import DealAssessment, Offer, assess_offer
from sources import collect_all_offers_detailed
from storage import MarketContext, OfferStore

try:
    import discord
    from discord import app_commands
    from discord.ext import tasks
except ImportError:  # pragma: no cover
    discord = None  # type: ignore[assignment]


def _require_discord_py() -> None:
    if discord is None:
        print(
            "Le mode Bot Discord interactif nécessite la bibliothèque 'discord.py'.\n"
            "Installe-la en 5 secondes avec : pip install discord.py\n"
            "(Le mode Webhook automatique via main.py / GitHub Actions continue de fonctionner sans installation.)"
        )
        raise SystemExit(1)


if discord is not None:

    class IgnoreOfferButton(discord.ui.Button):
        def __init__(self, store: OfferStore, offer_id: str) -> None:
            super().__init__(
                style=discord.ButtonStyle.secondary,
                label="Ignorer cette annonce",
                emoji="🔕",
            )
            self.store = store
            self.offer_id = offer_id

        async def callback(self, interaction: discord.Interaction) -> None:
            self.store.ignore_offer(self.offer_id)
            self.disabled = True
            self.label = "Annonce ignorée"
            await interaction.response.edit_message(view=self.view)
            await interaction.followup.send(
                f"🔕 L'annonce `{self.offer_id[:60]}` ne sera plus jamais notifiée.",
                ephemeral=True,
            )

    class OfferActionView(discord.ui.View):
        def __init__(self, store: OfferStore, offer: Offer) -> None:
            super().__init__(timeout=None)
            self.add_item(
                discord.ui.Button(
                    label="Voir l'annonce",
                    style=discord.ButtonStyle.link,
                    url=offer.url,
                    emoji="🔗",
                )
            )
            self.add_item(IgnoreOfferButton(store, offer.offer_id))

    def _build_bot_embed(
        offer: Offer,
        model: str,
        assessment: DealAssessment,
        market_ctx: MarketContext,
        is_price_drop: bool,
        previous_price: float | None,
    ) -> discord.Embed:
        eff = offer.effective_price_eur or 0.0
        if is_price_drop and previous_price is not None:
            price_str = f"~~{previous_price:.2f} €~~ ➡️ **{eff:.2f} €** (-{previous_price - eff:.0f} €)"
            color = 0x9B59B6
            prefix = f"📉 [BAISSE • {model}]"
        elif market_ctx.is_record_low:
            price_str = f"**{eff:.2f} €**\n🏆 **RECORD BATTU**"
            color = 0xFFD700
            prefix = f"🏆 [RECORD • {model}]"
        elif assessment.verdict == "PRESQUE":
            price_str = f"**{eff:.2f} €**"
            color = 0xF1C40F
            prefix = f"👀 [À 2 DOIGTS • {model}]"
        elif assessment.verdict == "PEPITE":
            price_str = f"**{eff:.2f} €**"
            color = 0xFF6B35
            prefix = f"🔥 [{model}]"
        else:
            price_str = f"**{eff:.2f} €**"
            color = 0x2ECC71
            prefix = f"[{model}]"

        embed = discord.Embed(
            title=f"{prefix} {offer.title[:190]}",
            url=offer.url,
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="💰 Prix", value=price_str, inline=True)
        embed.add_field(
            name="🏪 Source",
            value=f"{offer.source} ({offer.merchant})" if offer.merchant else offer.source,
            inline=True,
        )
        embed.add_field(
            name="📊 Score",
            value=f"{assessment.verdict_label}\n**{assessment.score}/100**",
            inline=True,
        )
        if assessment.perf:
            perf_txt = f"**{assessment.perf.eur_per_fps:.2f} €/FPS** (~{assessment.perf.fps_1440p:.0f} FPS)"
            if assessment.perf.equivalent_note:
                perf_txt += f"\n*{assessment.perf.equivalent_note}*"
            embed.add_field(name="⚡ Perf/Prix 1440p", value=perf_txt, inline=True)
        embed.add_field(name="🛡️ Confiance", value=assessment.trust.summary, inline=True)
        if offer.condition:
            embed.add_field(name="📦 État", value=offer.condition, inline=True)
        if market_ctx.new_vs_used_note:
            embed.add_field(
                name="🧠 Neuf vs Occasion", value=market_ctx.new_vs_used_note, inline=False
            )
        if offer.image_url.startswith(("http://", "https://")):
            embed.set_thumbnail(url=offer.image_url)
        return embed

    class GpuWatcherBot(discord.Client):
        def __init__(self, base_dir: Path) -> None:
            intents = discord.Intents.default()
            super().__init__(intents=intents)
            self.base_dir = base_dir
            self.tree = app_commands.CommandTree(self)
            self.config = Config.load(base_dir)
            self.store = OfferStore(self.config.db_path)

        def reload_config(self) -> Config:
            self.config = Config.load(self.base_dir)
            return self.config

        async def setup_hook(self) -> None:
            await self.tree.sync()
            self.background_scan.start()

        async def run_scan_cycle(self) -> tuple[int, int]:
            cfg = self.reload_config()
            offers, _ = await asyncio.to_thread(
                collect_all_offers_detailed, cfg, self.store, False
            )
            channel = (
                self.get_channel(cfg.discord_channel_id)
                if cfg.discord_channel_id
                else None
            )
            sent = 0
            for offer in offers:
                res = assess_offer(offer, cfg)
                if not res.is_valid or not res.model:
                    continue
                dec = self.store.evaluate_notification(
                    offer.offer_id, res.effective_price, cfg.price_drop_alert_eur
                )
                if not dec.should_notify:
                    continue

                mctx = self.store.get_market_context(
                    res.model, res.effective_price, offer.condition, offer.offer_id
                )
                if channel is not None and isinstance(channel, discord.abc.Messageable):
                    embed = _build_bot_embed(
                        offer, res.model, res, mctx, dec.is_price_drop, dec.previous_price
                    )
                    view = OfferActionView(self.store, offer)
                    await channel.send(embed=embed, view=view)
                    self.store.mark_seen(
                        offer.offer_id,
                        offer.source,
                        offer.title,
                        offer.price_eur,
                        offer.url,
                        model=res.model,
                        shipping_eur=offer.shipping_eur,
                        score=res.score,
                        verdict=res.verdict,
                        condition=offer.condition,
                        image_url=offer.image_url,
                        fps_1440p=res.perf.fps_1440p if res.perf else None,
                        eur_per_fps=res.perf.eur_per_fps if res.perf else None,
                    )
                    sent += 1
            return len(offers), sent

        @tasks.loop(minutes=5)
        async def background_scan(self) -> None:
            await self.wait_until_ready()
            raw_count, sent = await self.run_scan_cycle()
            cfg = self.config
            if cfg.discord_channel_id and cfg.heartbeat_on_run:
                if sent == 0 and is_quiet_time(cfg.quiet_hours):
                    return
                channel = self.get_channel(cfg.discord_channel_id)
                if channel is not None and isinstance(channel, discord.abc.Messageable):
                    await channel.send(
                        f"🔄 Scan terminé ({raw_count} annonces lues, {sent} alerte(s))."
                    )


def run_interactive_bot() -> None:
    _require_discord_py()
    root = Path(__file__).resolve().parent
    cfg = Config.load(root)
    if not cfg.discord_bot_token:
        print(
            "ERREUR: DISCORD_BOT_TOKEN manquant dans .env.\n"
            "Crée un bot sur https://discord.com/developers/applications et ajoute DISCORD_BOT_TOKEN=... + DISCORD_CHANNEL_ID=..."
        )
        raise SystemExit(1)

    bot = GpuWatcherBot(root)

    @bot.tree.command(name="scan", description="Forcer un scan GPU immédiat")
    async def cmd_scan(interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        raw_count, sent = await bot.run_scan_cycle()
        await interaction.followup.send(
            f"✅ Scan immédiat terminé : **{raw_count}** annonces analysées, **{sent}** nouvelle(s) offre(s) envoyée(s)."
        )

    @bot.tree.command(name="stats", description="Afficher les records et statistiques GPU")
    async def cmd_stats(interaction: discord.Interaction) -> None:
        stats = bot.store.get_stats()
        cfg_now = bot.reload_config()
        lines = [
            f"**Cibles :** {cfg_now.targets_summary()}",
            f"**Silence nocturne :** `{cfg_now.quiet_hours}`",
            f"**Offres enregistrées :** {stats['total_offers']}",
        ]
        for row in stats["by_model"]:
            lines.append(
                f"• **{row['model']}** : plus bas **{row['min_price']} €** (moy. {row['avg_price']} €, {row['count']} vues)"
            )
        await interaction.response.send_message("\n".join(lines))

    @bot.tree.command(name="budget", description="Modifier le budget max d'une RX 6800 XT ou RX 7800 XT")
    async def cmd_budget(interaction: discord.Interaction, modele: str, prix_max: float) -> None:
        ov_path = root / "overrides.json"
        norm = modele.lower().replace(" ", "")
        if "6800" in norm:
            save_runtime_overrides(ov_path, {"max_price_6800xt": prix_max})
        elif "7800" in norm:
            save_runtime_overrides(ov_path, {"max_price_7800xt": prix_max})
        else:
            await interaction.response.send_message(
                "Utilise `/ajouter` pour les autres modèles (ex: `/ajouter RX 7900 GRE 550`).",
                ephemeral=True,
            )
            return
        updated = bot.reload_config()
        await interaction.response.send_message(
            f"✅ Budget mis à jour ! Cibles actives : **{updated.targets_summary()}**"
        )

    @bot.tree.command(name="ajouter", description="Ajouter ou modifier n'importe quel modèle GPU à surveiller")
    async def cmd_ajouter(interaction: discord.Interaction, modele: str, prix_max: float) -> None:
        ov_path = root / "overrides.json"
        existing = bot.reload_config().extra_targets_raw
        merged = f"{existing}, {modele}:{prix_max:.0f}".strip(", ")
        save_runtime_overrides(ov_path, {"extra_targets": merged})
        updated = bot.reload_config()
        await interaction.response.send_message(
            f"🎯 Nouveau modèle ajouté ! Cibles actives : **{updated.targets_summary()}**"
        )

    @bot.tree.command(name="silence", description="Configurer les heures de silence nocturne (ex: 02:00-06:30 ou off)")
    async def cmd_silence(interaction: discord.Interaction, plage: str) -> None:
        ov_path = root / "overrides.json"
        save_runtime_overrides(ov_path, {"quiet_hours": plage.strip()})
        updated = bot.reload_config()
        await interaction.response.send_message(
            f"🌙 Mode silence nocturne réglé sur : `{updated.quiet_hours}` (heure de Paris)."
        )

    bot.run(cfg.discord_bot_token)


if __name__ == "__main__":
    run_interactive_bot()
