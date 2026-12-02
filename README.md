# GPU Discord Watcher v2 (Multi-GPU, AIB Tiering & Deal Score)

Bot Python **zéro dépendance externe** (100 % bibliothèque standard) qui surveille en parallèle les meilleures offres de cartes graphiques en France, élimine intelligemment les pièges, évalue la qualité du modèle custom (**Tier S / A / B**) et envoie des alertes enrichies sur **Discord**.

## ✨ Nouveautés

- **8 sources scannées en parallèle** (`ThreadPoolExecutor` + compression `gzip`) :
  - **Dealabs RSS** (`cartes-graphiques` + `composants-pc` : marchand, température `°`, miniature produit, code promo)
  - **Amazon Europe & Deals EU (`amazon_eu`)** : capte les baisses de prix et erreurs de prix **15 à 30 min avant la France** via **mydealz.de 🇩🇪**, **Chollometro 🇪🇸**, **Pepper.it 🇮🇹** (filtrés sur les marchands livrant en France : *Amazon.de/.es/.it/.fr, Caseking, PCComponentes, Coolmod, Alternate* + forfait port FR automatique) **ET** accepte tes propres flux **Keepa RSS / CamelCamelCamel RSS** (`AMAZON_RSS_URLS`)
  - **Hardware.fr `[VDS]`** (extraction contextuelle du prix ligne par ligne dans les topics multi-ventes, exclusion `[VENDU]` / `[EST]` + cache HTTP poli)
  - **LDLC** (Coin des Affaires + Reconditionné, lecture HTML & `JSON-LD` avec centimes exacts)
  - **TopAchat** & **Materiel.net** (Reconditionné / Outlet)
  - **eBay.fr** (Achat Immédiat Europe, calcul automatique des frais de livraison + état)
  - **Alertes Email IMAP (Leboncoin & Vinted)** (découpage individuel des emails multi-annonces, mode `BODY.PEEK` sans marquer lu en `--dry-run`)
- **Indice de performance 1440p Ultra (`€/FPS`) & Équivalence Prix** :
  - Base de benchmarks 1440p intégrée (`benchmarks.py` : séries RX 6000/7000/9000 & RTX 3000/4000/5000).
  - Calcule en temps réel le **coût par FPS (`€/FPS`)** et affiche **l'équivalence directe** entre tes cibles (ex: *« RX 6800 XT à 360 € (3.21 €/FPS) ➡️ équivaut en perf/prix à une RX 7800 XT à 383 € »*).
- **Filtrage anti-pièges multilingue (FR / DE / ES / IT / EN)** :
  - Fini les faux rejets sur `RoHS`, `backplate métal`, `carte recherchée` ou les comparatifs `RTX` !
  - Bloque proprement : cartes HS (`defekt`, `bastler`, `averiada`, `difettosa`, `for parts`), boîtes vides (`leere OVP`, `solo caja`, `empty box`), waterblocks seuls, PC complets/portables, annonces `[ACH]`/`[VENDU]` et vieilles `GeForce 6800` AGP.
- **Détection AIB Custom & Deal Score (`/100`)** :
  - Reconnaît automatiquement les meilleurs refroidissements (**Tier S** : *Sapphire Nitro+, PowerColor Red Devil, XFX MERC 319, ASUS TUF/Strix, ASRock Taichi, MSI Gaming X/Z Trio* ; **Tier A** : *Pulse, Pure, Hellhound, QICK 319, Gaming OC*…).
  - Mention Discord optionnelle (`DISCORD_PING_USER_ID`) **uniquement** sur les **🔥 PÉPITES**, **🏆 Records Historiques** ou **📉 Baisses de prix**.
- **👀 Alerte « À 2 doigts du budget » (`NEAR_BUDGET_EUR=25`)** : ne rate plus une carte **Neuve** ou **Tier S** qui dépasse ton plafond de quelques euros seulement.
- **🧠 Comparateur Neuf vs Occasion & 🏆 Record Historique** : compare chaque carte d'occasion aux offres neuves vues sur les 14 derniers jours et signale les records historiques battus.
- **🛡️ Détecteur de Confiance / Anti-Arnaque** : repère les signaux rassurants (*facture, garantie, boîte complète, jamais miné*) et les red flags (*PayPal entre proches, virement imposé, prix anormalement bas*).
- **🌙 Mode Nuit Calme (`02:00-06:30` heure de Paris) & 🌆 Bilan Quotidien à `20:00`** : coupe le compte-rendu « 0 offre » la nuit tout en laissant passer les vraies pépites, et poste chaque soir à 20h le récapitulatif des prix planchers.
- **🎮 Mode Bot Discord Interactif optionnel (`discord_bot.py`)** : Slash commands `/scan`, `/stats`, `/budget`, `/ajouter`, `/silence` + bouton **`🔕 Ignorer cette annonce`** sous chaque carte.
- **Détection des baisses de prix** : re-notifie sur Discord si une annonce déjà vue baisse d'au moins `PRICE_DROP_ALERT_EUR` (défaut : `15 €`) avec l'ancien prix barré.
- **Tableau de bord HTML interactif (`dashboard.html`)**, **export CSV**, **logs rotatifs** (`logs/watcher.log`) et **verrou anti-doublon** (`stop.bat`).

---

## 🚀 Installation rapide (aucun `pip install`)

1. Copie `.env.example` en `.env` et colle ton `DISCORD_WEBHOOK_URL`.
2. Ajuste tes budgets (`MAX_PRICE_6800XT`, `MAX_PRICE_7800XT`, ou ajoute d'autres cartes dans `EXTRA_TARGETS=RX 7900 GRE:560, RTX 4070 Super:540`).
3. Lance au choix :
   - **Mode visible** : double-clique sur `start.bat` (ou `python main.py`)
   - **Mode silencieux en arrière-plan (Windows)** : double-clique sur `start_silent.vbs` (et `stop.bat` pour l'arrêter proprement)

---

## 🛠️ Commandes CLI utiles

```bash
# Tester un scan complet sans rien envoyer sur Discord (avec détail des rejets)
python main.py --once --dry-run --verbose

# Envoyer une fausse offre "Pépite" sur Discord pour vérifier le rendu de l'embed
python main.py --test-webhook

# Afficher les statistiques SQLite (meilleurs prix vus par GPU et santé des sources)
python main.py --stats

# Générer et ouvrir le tableau de bord visuel dans le navigateur
python main.py --report --open

# Exporter tout l'historique en CSV compatible Excel
python main.py --export-csv offres_gpu.csv

# Lancer les tests unitaires
python -m unittest discover -v
```
