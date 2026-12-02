"""Zero-dependency static HTML dashboard generator for gpu-discord-watcher."""

from __future__ import annotations

from datetime import datetime
from html import escape
import json
from pathlib import Path

from config import Config
from storage import OfferStore


def generate_dashboard_html(config: Config, store: OfferStore, output_path: Path | None = None) -> Path:
    """Generate a modern dark-mode interactive HTML report of tracked deals and source health."""
    target_path = output_path or (config.db_path.parent / "dashboard.html")
    stats = store.get_stats()
    generated_at = datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    # Build model KPI cards
    model_cards_html = []
    model_stats_map = {m["model"]: m for m in stats["by_model"]}
    for target in config.targets:
        m_stat = model_stats_map.get(target.name)
        best_str = f"{m_stat['min_price']:.0f} €" if m_stat and m_stat["min_price"] is not None else "—"
        count_val = m_stat["count"] if m_stat else 0
        avg_str = f"{m_stat['avg_price']:.0f} €" if m_stat and m_stat["avg_price"] is not None else "—"
        model_cards_html.append(
            f"""
            <div class="kpi-card">
                <div class="kpi-label">{escape(target.name)} (Max {target.max_price_eur:.0f} €)</div>
                <div class="kpi-value">{best_str}</div>
                <div class="kpi-sub">Plus bas vu • Moy: {avg_str} • {count_val} offre(s)</div>
            </div>
            """
        )

    # Source health badges
    health_rows_html = []
    for h in stats["source_health"]:
        ok = int(h.get("consecutive_failures") or 0) == 0
        status_pill = (
            '<span class="pill pill-ok">OK</span>'
            if ok
            else f'<span class="pill pill-err">Échec x{h["consecutive_failures"]}</span>'
        )
        err_txt = escape(str(h.get("last_error") or "—"))
        health_rows_html.append(
            f"""
            <tr>
                <td><strong>{escape(str(h["source"]))}</strong></td>
                <td>{status_pill}</td>
                <td>{int(h.get("offers_count") or 0)}</td>
                <td>{int(h.get("duration_ms") or 0)} ms</td>
                <td>{escape(str(h.get("last_run_at") or "—"))}</td>
                <td class="muted">{err_txt}</td>
            </tr>
            """
        )

    offers_json = json.dumps(stats["recent_offers"], ensure_ascii=False)

    best_ratio = stats.get("best_ratio")
    if best_ratio and best_ratio.get("eur_per_fps") is not None:
        ratio_kpi_html = f"""
        <div class="kpi-card">
          <div class="kpi-label">⚡ Meilleur ratio 1440p Ultra</div>
          <div class="kpi-value" style="color: var(--orange)">{best_ratio['eur_per_fps']:.2f} €/FPS</div>
          <div class="kpi-sub">{escape(str(best_ratio['model']))} à {best_ratio['price_eur']:.0f} €</div>
        </div>
        """
    else:
        ratio_kpi_html = ""

    html_doc = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GPU Discord Watcher — Tableau de Bord</title>
<style>
  :root {{
    --bg: #0f1117;
    --card: #181c26;
    --border: #272d3d;
    --text: #e6e9f0;
    --muted: #8c95aa;
    --accent: #3b82f6;
    --green: #10b981;
    --orange: #f97316;
    --red: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 28px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text);
  }}
  .container {{ max-width: 1240px; margin: 0 auto; }}
  header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; margin-bottom: 24px; padding-bottom: 16px; border-bottom: 1px solid var(--border);
  }}
  h1 {{ margin: 0; font-size: 1.5rem; }}
  .meta {{ color: var(--muted); font-size: 0.9rem; }}
  .kpi-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 16px; margin-bottom: 28px;
  }}
  .kpi-card {{
    background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 18px;
  }}
  .kpi-label {{ color: var(--muted); font-size: 0.85rem; margin-bottom: 6px; }}
  .kpi-value {{ font-size: 1.9rem; font-weight: 700; color: var(--green); }}
  .kpi-sub {{ color: var(--muted); font-size: 0.8rem; margin-top: 6px; }}
  .panel {{
    background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 20px; margin-bottom: 24px;
  }}
  .panel h2 {{ margin-top: 0; font-size: 1.15rem; margin-bottom: 16px; }}
  .controls {{
    display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 16px;
  }}
  input, select {{
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 12px; font-size: 0.9rem;
  }}
  input {{ flex: 1; min-width: 220px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
  th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 600; font-size: 0.8rem; text-transform: uppercase; }}
  tr:hover td {{ background: rgba(255,255,255,0.02); }}
  a {{ color: #60a5fa; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .pill {{
    display: inline-block; padding: 3px 8px; border-radius: 999px;
    font-size: 0.75rem; font-weight: 600;
  }}
  .pill-pepite {{ background: rgba(249,115,22,0.18); color: #fb923c; }}
  .pill-bon {{ background: rgba(16,185,129,0.18); color: #34d399; }}
  .pill-ok {{ background: rgba(59,130,246,0.18); color: #60a5fa; }}
  .pill-err {{ background: rgba(239,68,68,0.18); color: #f87171; }}
  .muted {{ color: var(--muted); font-size: 0.82rem; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>🎯 GPU Discord Watcher — Tableau de Bord</h1>
      <div class="meta">Cibles : {escape(config.targets_summary())}</div>
    </div>
    <div class="meta">Généré le {escape(generated_at)} • {stats["total_offers"]} offre(s) enregistrée(s)</div>
  </header>

  <div class="kpi-grid">
    <div class="kpi-card">
      <div class="kpi-label">Offres qualifiées envoyées</div>
      <div class="kpi-value" style="color: var(--accent)">{stats["total_offers"]}</div>
      <div class="kpi-sub">Sans doublon (SQLite local)</div>
    </div>
    {ratio_kpi_html}
    {"".join(model_cards_html)}
  </div>

  <div class="panel">
    <h2>🔥 Dernières offres détectées</h2>
    <div class="controls">
      <input type="search" id="searchInput" placeholder="Rechercher (Nitro+, Amazon.de, Sapphire, 6800 XT...)">
      <select id="modelFilter">
        <option value="">Tous les GPU</option>
      </select>
      <select id="sortSelect">
        <option value="date">Trier : Plus récentes</option>
        <option value="ratio_asc">Trier : Meilleur €/FPS (1440p)</option>
        <option value="price_asc">Trier : Prix croissant</option>
        <option value="score_desc">Trier : Meilleur Score</option>
      </select>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>Date</th>
            <th>GPU</th>
            <th>Prix</th>
            <th>€/FPS (1440p)</th>
            <th>Score</th>
            <th>Custom AIB</th>
            <th>Source</th>
            <th>Annonce</th>
          </tr>
        </thead>
        <tbody id="offersBody"></tbody>
      </table>
    </div>
  </div>

  <div class="panel">
    <h2>📡 Santé des sources</h2>
    <div style="overflow-x:auto">
      <table>
        <thead>
          <tr>
            <th>Source</th>
            <th>Statut</th>
            <th>Annonces lues</th>
            <th>Latence</th>
            <th>Dernier scan</th>
            <th>Erreur éventuelle</th>
          </tr>
        </thead>
        <tbody>
          {"".join(health_rows_html) or '<tr><td colspan="6" class="muted">Aucun scan enregistré pour le moment.</td></tr>'}
        </tbody>
      </table>
    </div>
  </div>
</div>

<script>
const OFFERS = {offers_json};
const modelSelect = document.getElementById('modelFilter');
const searchInput = document.getElementById('searchInput');
const sortSelect = document.getElementById('sortSelect');
const tbody = document.getElementById('offersBody');

const models = [...new Set(OFFERS.map(o => o.model).filter(Boolean))];
models.forEach(m => {{
  const opt = document.createElement('option');
  opt.value = m; opt.textContent = m;
  modelSelect.appendChild(opt);
}});

function badgeHtml(verdict, score) {{
  const s = score ? `${{score}}/100` : '—';
  if (verdict === 'PEPITE') return `<span class="pill pill-pepite">🔥 ${{s}}</span>`;
  if (verdict === 'TRES_BON') return `<span class="pill pill-bon">✨ ${{s}}</span>`;
  return `<span class="pill pill-ok">${{s}}</span>`;
}}

function escapeHtml(str) {{
  const div = document.createElement('div');
  div.textContent = str || '';
  return div.innerHTML;
}}

function render() {{
  const q = searchInput.value.toLowerCase().trim();
  const m = modelSelect.value;
  const sort = sortSelect.value;

  let filtered = OFFERS.filter(o => {{
    if (m && o.model !== m) return false;
    if (q) {{
      const hay = `${{o.title}} ${{o.source}} ${{o.aib_label}} ${{o.model}} ${{o.condition}}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  if (sort === 'ratio_asc') filtered.sort((a, b) => (a.eur_per_fps ?? 9999) - (b.eur_per_fps ?? 9999));
  else if (sort === 'price_asc') filtered.sort((a, b) => (a.price_eur ?? 9999) - (b.price_eur ?? 9999));
  else if (sort === 'score_desc') filtered.sort((a, b) => (b.score ?? 0) - (a.score ?? 0));

  if (!filtered.length) {{
    tbody.innerHTML = '<tr><td colspan="8" class="muted">Aucune offre correspondante.</td></tr>';
    return;
  }}

  tbody.innerHTML = filtered.map(o => {{
    const p = o.price_eur != null ? `<strong>${{Number(o.price_eur).toFixed(2)}} €</strong>` : '—';
    const ratio = o.eur_per_fps != null
      ? `<strong>${{Number(o.eur_per_fps).toFixed(2)}} €</strong> <span class="muted">(${{Math.round(o.fps_1440p || 0)}} FPS)</span>`
      : '—';
    return `<tr>
      <td class="muted">${{escapeHtml((o.created_at || '').slice(0, 16))}}</td>
      <td><strong>${{escapeHtml(o.model || '—')}}</strong></td>
      <td>${{p}}</td>
      <td>${{ratio}}</td>
      <td>${{badgeHtml(o.verdict, o.score)}}</td>
      <td>${{escapeHtml(o.aib_label || o.condition || '—')}}</td>
      <td>${{escapeHtml(o.source)}}</td>
      <td><a href="${{escapeHtml(o.url)}}" target="_blank" rel="noopener noreferrer">${{escapeHtml(o.title)}}</a></td>
    </tr>`;
  }}).join('');
}}

searchInput.addEventListener('input', render);
modelSelect.addEventListener('change', render);
sortSelect.addEventListener('change', render);
render();
</script>
</body>
</html>
"""
    target_path.write_text(html_doc, encoding="utf-8")
    return target_path
