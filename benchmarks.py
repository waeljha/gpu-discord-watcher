"""1440p Ultra Rasterization GPU benchmark reference & EUR/FPS value calculator."""

from __future__ import annotations

from dataclasses import dataclass
import re

# Average 1440p Ultra rasterization FPS (multi-game TechPowerUp / Hardware Unboxed baseline,
# anchored on RX 6800 XT = 112.0 FPS = 100% relative performance).
_GPU_1440P_FPS: tuple[tuple[re.Pattern[str], float], ...] = (
    # AMD RX 9000 series
    (re.compile(r"\b(?:rx\s*)?9070\s*xt\b", re.I), 168.0),
    (re.compile(r"\b(?:rx\s*)?9070(?!\s*xt)\b", re.I), 148.0),
    # AMD RX 7000 series
    (re.compile(r"\b(?:rx\s*)?7900\s*xtx\b", re.I), 175.0),
    (re.compile(r"\b(?:rx\s*)?7900\s*xt(?!\s*x)\b", re.I), 151.0),
    (re.compile(r"\b(?:rx\s*)?7900\s*gre\b", re.I), 131.0),
    (re.compile(r"\b(?:rx\s*)?7800\s*xt\b", re.I), 119.0),
    (re.compile(r"\b(?:rx\s*)?7700\s*xt\b", re.I), 101.0),
    (re.compile(r"\b(?:rx\s*)?7600\s*xt\b", re.I), 76.0),
    # AMD RX 6000 series
    (re.compile(r"\b(?:rx\s*)?6950\s*xt\b", re.I), 128.0),
    (re.compile(r"\b(?:rx\s*)?6900\s*xt\b", re.I), 120.0),
    (re.compile(r"\b(?:rx\s*)?6800\s*xt\b", re.I), 112.0),
    (re.compile(r"\b(?:rx\s*)?6800(?!\s*xt)\b", re.I), 96.0),
    (re.compile(r"\b(?:rx\s*)?6750\s*xt\b", re.I), 85.0),
    (re.compile(r"\b(?:rx\s*)?6700\s*xt\b", re.I), 80.0),
    # NVIDIA RTX 5000 / 4000 / 3000 series
    (re.compile(r"\brtx\s*5080\b", re.I), 198.0),
    (re.compile(r"\brtx\s*5070\s*ti\b", re.I), 166.0),
    (re.compile(r"\brtx\s*5070(?!\s*ti)\b", re.I), 138.0),
    (re.compile(r"\brtx\s*4080\s*super\b", re.I), 178.0),
    (re.compile(r"\brtx\s*4080(?!\s*super)\b", re.I), 174.0),
    (re.compile(r"\brtx\s*4070\s*ti\s*super\b", re.I), 152.0),
    (re.compile(r"\brtx\s*4070\s*ti(?!\s*super)\b", re.I), 140.0),
    (re.compile(r"\brtx\s*4070\s*super\b", re.I), 133.0),
    (re.compile(r"\brtx\s*4070(?!\s*(?:ti|super))\b", re.I), 115.0),
    (re.compile(r"\brtx\s*3090\s*ti\b", re.I), 136.0),
    (re.compile(r"\brtx\s*3090(?!\s*ti)\b", re.I), 126.0),
    (re.compile(r"\brtx\s*3080\s*ti\b", re.I), 124.0),
    (re.compile(r"\brtx\s*3080(?!\s*ti)\b", re.I), 111.0),
)

BASELINE_6800XT_FPS = 112.0


@dataclass(frozen=True)
class PerfMetrics:
    fps_1440p: float
    rel_perf_pct: int  # 100% = RX 6800 XT
    eur_per_fps: float
    equivalent_note: str = ""

    @property
    def summary_short(self) -> str:
        return f"{self.eur_per_fps:.2f} €/FPS (~{self.fps_1440p:.0f} FPS 1440p)"


def lookup_1440p_fps(model_name: str) -> float | None:
    """Return estimated 1440p Ultra average FPS for a GPU model, or None if unknown."""
    if not model_name:
        return None
    for pat, fps in _GPU_1440P_FPS:
        if pat.search(model_name):
            return fps
    return None


def compute_perf_metrics(
    model_name: str,
    effective_price: float,
    peer_models: tuple[str, ...] = ("RX 7800 XT", "RX 6800 XT"),
) -> PerfMetrics | None:
    """Calculate EUR/FPS ratio and equivalent perf/price parity against peer target GPUs."""
    fps = lookup_1440p_fps(model_name)
    if not fps or fps <= 0 or effective_price <= 0:
        return None

    eur_per_fps = round(effective_price / fps, 2)
    rel_pct = int(round((fps / BASELINE_6800XT_FPS) * 100))

    # Pick the primary comparison peer (e.g. compare RX 6800 XT against RX 7800 XT and vice-versa)
    equiv_parts: list[str] = []
    for peer in peer_models:
        if peer.lower() == model_name.lower():
            continue
        peer_fps = lookup_1440p_fps(peer)
        if peer_fps:
            parity_price = round((effective_price / fps) * peer_fps)
            equiv_parts.append(f"{peer} à {parity_price} €")
            if len(equiv_parts) >= 2:
                break

    note = f"Équivaut en perf/prix à : {' | '.join(equiv_parts)}" if equiv_parts else ""
    return PerfMetrics(
        fps_1440p=fps,
        rel_perf_pct=rel_pct,
        eur_per_fps=eur_per_fps,
        equivalent_note=note,
    )
