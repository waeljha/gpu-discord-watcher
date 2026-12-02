# GPU Discord Watcher (RX 6800 XT & RX 7800 XT)

Bot de surveillance automatique qui scanne **Dealabs**, **eBay.fr** et **LDLC (Coin des Affaires / Reconditionne)** (plus les **alertes email Leboncoin** en option), filtre les offres plausibles (pas de HS, waterblock, boite vide, PC complet ou prix abusifs) et envoie chaque nouvelle offre sur ton Discord sans doublon.

## Installation en 2 minutes (aucun `pip install` requis)

1. **Creer ton Webhook Discord :**
   - Va sur ton serveur Discord > Parametres d'un salon > **Integrations** > **Webhooks** > **Nouveau webhook** > **Copier l'URL du webhook**.
2. **Configurer `.env` :**
   - Copie `.env.example` en `.env`.
   - Colle ton URL apres `DISCORD_WEBHOOK_URL=`.
   - Ajuste `MAX_PRICE_6800XT` (defaut `450`) et `MAX_PRICE_7800XT` (defaut `530`) si besoin.
3. **(Optionnel) Ajouter Leboncoin via alertes email :**
   - Sur Leboncoin, sauvegarde une recherche `RX 6800 XT` / `RX 7800 XT` avec alerte email activee.
   - Renseigne `IMAP_HOST`, `IMAP_EMAIL` et un mot de passe d'application dans `.env`.
4. **Lancer :**
   - Double-clique sur `start.bat` (ou lance `python main.py`).
   - Pour tester sans envoyer sur Discord : `python main.py --once --dry-run`.
