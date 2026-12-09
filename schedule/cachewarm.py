"""schedule/cachewarm — prompt-cache keep-warm cost decision.

EH 0.4.2 refinement #4 (hardening series:):
  Best practice: keep a chat's cache warm ONLY while that is cheaper than
  re-sending the prompt. The status bar shows a countdown.

EH keeps 430 lawyer agents' sessions. Re-sending a long case context on
every turn is the dominant cost. This module makes keep-warm a *computed*
decision per session, not a habit:

  decision = keep_warm(session)  →  WARM  |  LET_EXPIRE

  keep_warm_cost    ≈ warm_price * cached_tokens / TTL_seconds * refresh_cost
  resend_cost       ≈ miss_price * cached_tokens  (next turn re-reads all)

  warm if  keep_warm_cost <= resend_probability * resend_cost
  where resend_probability is estimated from session activity recency.

All prices are per-1M-token inputs; defaults are conservative placeholders
that can be overridden by config or environment.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# ── price defaults (per 1M tokens, CNY) ──
# 0.4.3: aligned with DeepSeek official pricing (2026-12) and GLM flash tier.
# DeepSeek: cache-hit input ¥0.5/M, cache-miss input ¥2/M (chat model).
# GLM flash: input ¥0.1/M class. Values are per-provider configurable —
# never quote "saved X%" without loading the real provider prices.
@dataclass
class CachePrices:
    provider: str = "deepseek-chat"
    #: cache-hit (warm) input price per 1M
    warm_hit: float = 0.5         # deepseek cache-hit input
    #: cache-miss (cold) input price per 1M
    miss_read: float = 2.0        # deepseek cache-miss input
    #: cache write usually charged at cold price on first turn (implicit)
    warm_write: float = 2.0
    #: keep-warm refresh cost = a minimal ping turn's cached-input cost
    warm_refresh: float = 0.5
    ttl_seconds: int = 300        # deepseek server-side cache window

    @classmethod
    def for_provider(cls, provider: str) -> "CachePrices":
        """Load prices for a known provider; falls back to defaults."""
        if provider.startswith("deepseek"):
            return cls(provider="deepseek-chat")
        return cls(provider=provider)


@dataclass
class SessionActivity:
    session_id: str
    cached_tokens: int
    last_turn_ts: float           # epoch seconds of last user/agent turn
    turns_recent: int = 0         # turns in the last activity window
    window_seconds: int = 3600


@dataclass
class WarmDecision:
    session_id: str
    decision: str                 # "warm" | "expire"
    keep_warm_cost: float
    expected_resend_cost: float
    reason: str


class CacheWarmer:
    """Per-session keep-warm decision maker with a decision ledger."""

    def __init__(self, prices: Optional[CachePrices] = None,
                 ledger: str | Path | None = None) -> None:
        self.prices = prices or CachePrices()
        self.ledger = Path(ledger) if ledger else Path("var/cachewarm.jsonl")

    # ── core math ──
    def resend_probability(self, act: SessionActivity, now: Optional[float] = None) -> float:
        """Estimate the chance this session gets another turn soon enough
        that a cache miss would hurt.

        Model: base activity rate, decaying with idle time, floored for
        very large contexts (a 120k-token case context is expensive to
        re-read no matter how idle it looks).
        """
        now = now or time.time()
        idle = max(0.0, now - act.last_turn_ts)
        window = max(60, act.window_seconds)
        # turns per minute in the recent window (8 turns/hour ≈ 0.13/min)
        base = min(1.0, act.turns_recent / max(1, act.window_seconds / 60))
        # half-life decay: 50% at window/2 idle
        decay = 0.5 ** (idle / (window / 2))
        # floor for large contexts: re-reading is the expensive part
        floor = min(0.9, act.cached_tokens / 150_000)
        return min(1.0, max(base * decay, floor if act.cached_tokens > 20_000 else 0.0))

    def keep_warm_cost(self, act: SessionActivity) -> float:
        p = self.prices
        # refresh once per remaining TTL (simple model: one refresh decision)
        return p.warm_refresh * (act.cached_tokens / 1_000_000)

    def resend_cost(self, act: SessionActivity) -> float:
        p = self.prices
        return p.miss_read * (act.cached_tokens / 1_000_000)

    def decide(self, act: SessionActivity, now: Optional[float] = None) -> WarmDecision:
        if act.cached_tokens <= 0:
            d = WarmDecision(act.session_id, "expire", 0.0, 0.0, "no cached content")
            self._ledger(d)
            return d
        p_keep = self.keep_warm_cost(act)
        p_resend = self.resend_probability(act, now) * self.resend_cost(act)
        if p_keep <= p_resend:
            d = WarmDecision(act.session_id, "warm", p_keep, p_resend,
                             f"keep {p_keep:.6f} <= expected miss {p_resend:.6f}")
        else:
            d = WarmDecision(act.session_id, "expire", p_keep, p_resend,
                             f"keep {p_keep:.6f} > expected miss {p_resend:.6f}")
        self._ledger(d)
        return d

    def decide_batch(self, sessions: list[SessionActivity],
                     now: Optional[float] = None) -> list[WarmDecision]:
        return [self.decide(s, now=now) for s in sessions]

    def _ledger(self, d: WarmDecision) -> None:
        try:
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with open(self.ledger, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.time(), "session": d.session_id,
                    "decision": d.decision,
                    "keep": round(d.keep_warm_cost, 8),
                    "miss": round(d.expected_resend_cost, 8),
                    "reason": d.reason,
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass
