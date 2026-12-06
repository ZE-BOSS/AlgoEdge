"""
backend/services/tp_sync.py

Demo -> live take-profit follow (6 Dec 2026).

Live's spread on Deriv is wider than demo's. A trade both accounts hold often
reaches its take profit on demo and stops a few points short of it on live,
then turns and gives the move back. So when a leg that BOTH instances hold
closes at its take profit on demo, live closes its own matching leg at market.

A demo STOP never does anything here: live keeps its leg and lets it run.

What counts as "the same leg":
  * strategy trades - the same strategy, symbol, direction and signal bar
    (the key signal_sync already uses), and a live leg whose TP level is at or
    below the level demo reached (demo reaching TP2 also means TP1's price);
  * copy trades - the same Telegram message (chat id + message id) and side,
    and a live leg whose target is at or nearer than the target demo filled.

Guards (a sync close must never turn into a loss the stop would not have made):
  * only a leg that is open and in profit right now is closed;
  * only within TP_SYNC_WINDOW_S of demo's fill (default 600 s); after that the
    live leg is left to its own target and stop;
  * a live leg that opened after demo's take profit filled (a late limit
    fill, say) is left alone.

Transport: one JSON file per take-profit fill in a directory both instances
read (they run on the same server), like signal_sync:
    <TP_SYNC_DIR>/<instance>/<file>.json

Environment:
    TP_SYNC            "0" turns it off (publishing and following)
    TP_SYNC_FROM       comma list of instances whose take profits this one
                       follows (default: live follows demo; demo follows none)
    TP_SYNC_DIR        default /opt/algoedge/shared/tp_sync
    TP_SYNC_WINDOW_S   act on a peer's take profit for this long (default 600)
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_FOLLOW = {"live": ["demo"]}
CLOSE_COMMENT = "AE_TPSYNC"          # stamped on the closing deal, so the journal can say why
KEEP_FILES_S = 2 * 86400


def _instance_name() -> str:
    from backend.services.signal_sync import _instance_name as _name
    return _name()


def _safe(text: Any) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(text))


def strategy_key(strategy_id: str, symbol: str, direction: str, bar_time: float | int | None) -> str:
    return f"S|{strategy_id}|{symbol}|{str(direction).upper()}|{int(float(bar_time or 0))}"


def copy_key(chat_id: int | None, msg_id: int | None, side: str) -> str:
    return f"C|{int(chat_id or 0)}|{int(msg_id or 0)}|{str(side).upper()}"


def target_reached(side: str, leg_tp: float | None, hit_tp: float, tol: float) -> bool:
    """A leg aiming at `leg_tp` was reached by a fill at `hit_tp`: its target is
    at or nearer than the one demo filled (within `tol`)."""
    if leg_tp is None or not leg_tp:
        return False
    if str(side).upper() in ("BUY", "LONG", "BULLISH"):
        return float(leg_tp) <= float(hit_tp) + tol
    return float(leg_tp) >= float(hit_tp) - tol


@dataclass
class TpSync:
    self_name: str = ""
    follow: list[str] = field(default_factory=list)
    root: Path = Path("/opt/algoedge/shared/tp_sync")
    window_s: float = 600.0
    enabled: bool = False
    # key -> list of peer records (refreshed by refresh())
    _peer: dict[str, list[dict]] = field(default_factory=dict)
    _refreshed_at: float = 0.0
    # tickets this instance already closed (or decided against) for a peer TP
    _done: dict[int, float] = field(default_factory=dict)
    # tickets closed by this module this run (the journal labels them)
    closed_tickets: set = field(default_factory=set)

    @classmethod
    def from_env(cls) -> TpSync:
        name = _instance_name()
        env = os.getenv("TP_SYNC_FROM")
        follow = [p.strip() for p in env.split(",") if p.strip()] if env is not None else DEFAULT_FOLLOW.get(name, [])
        return cls(self_name=name, follow=[p for p in follow if p != name],
                   root=Path(os.getenv("TP_SYNC_DIR", "/opt/algoedge/shared/tp_sync")),
                   window_s=float(os.getenv("TP_SYNC_WINDOW_S", "600")),
                   enabled=os.getenv("TP_SYNC", "1") != "0" and bool(name))

    @property
    def following(self) -> bool:
        return self.enabled and bool(self.follow)

    # -- this instance's take profits -------------------------------------------------
    def _publish(self, rec: dict, name: str) -> Path | None:
        if not self.enabled:
            return None
        rec = {**rec, "instance": self.self_name, "published_at": time.time()}
        d = self.root / self.self_name
        try:
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f".{name}.tmp"
            tmp.write_text(json.dumps(rec))
            os.replace(tmp, d / name)
            return d / name
        except OSError as e:
            logger.warning(f"[TP_SYNC] could not publish {rec.get('key')}: {e}")
            return None

    def publish_strategy_tp(self, *, strategy_id: str, symbol: str, direction: str, bar_time: float | int,
                            tp_level: int, tp_price: float | None, ticket: int, deal_time: float | int | None) -> Path | None:
        key = strategy_key(strategy_id, symbol, direction, bar_time)
        rec = {"kind": "strategy", "key": key, "strategy_id": strategy_id, "symbol": symbol,
               "direction": str(direction).upper(), "bar_time": int(float(bar_time or 0)),
               "tp_level": int(tp_level or 1), "tp_price": float(tp_price) if tp_price else None,
               "ticket": int(ticket or 0), "deal_time": float(deal_time or 0)}
        return self._publish(rec, _safe(f"S_{ticket}") + ".json")

    def publish_copy_tp(self, *, chat_id: int, msg_id: int, side: str, symbol: str, leg: int,
                        tp_price: float, ticket: int, deal_time: float | int | None) -> Path | None:
        key = copy_key(chat_id, msg_id, side)
        rec = {"kind": "copy", "key": key, "chat_id": int(chat_id), "msg_id": int(msg_id),
               "side": str(side).upper(), "symbol": symbol, "leg": int(leg or 1),
               "tp_price": float(tp_price), "ticket": int(ticket or 0), "deal_time": float(deal_time or 0)}
        return self._publish(rec, _safe(f"C_{ticket}") + ".json")

    # -- the followed peers' take profits ---------------------------------------------
    def refresh(self, now: float | None = None, min_interval_s: float = 2.0) -> int:
        """Re-read the followed peers' records published within the window."""
        if not self.following:
            return 0
        now = now or time.time()
        if now - self._refreshed_at < min_interval_s:
            return sum(len(v) for v in self._peer.values())
        self._refreshed_at = now
        peer: dict[str, list[dict]] = {}
        for name in self.follow:
            d = self.root / name
            if not d.is_dir():
                continue
            for f in d.glob("*.json"):
                try:
                    if now - f.stat().st_mtime > self.window_s + 60:
                        continue
                    rec = json.loads(f.read_text())
                except (OSError, ValueError):
                    continue
                if now - float(rec.get("published_at") or 0) > self.window_s:
                    continue
                rec = self._mapped(rec)
                if rec.get("key"):
                    peer.setdefault(str(rec["key"]), []).append(rec)
        self._peer = peer
        for t in [t for t, at in self._done.items() if now - at > KEEP_FILES_S]:
            del self._done[t]
        return sum(len(v) for v in peer.values())

    @staticmethod
    def _mapped(rec: dict) -> dict:
        """A peer's symbol names -> this account's (SIGNAL_SYNC_SYMBOL_MAP), for strategy keys."""
        if rec.get("kind") != "strategy":
            return rec
        try:
            from backend.services.signal_sync import signal_sync
            sym = signal_sync.symbol_map.get(rec.get("symbol")) if signal_sync.symbol_map else None
        except Exception:  # noqa: BLE001
            sym = None
        if sym:
            rec = {**rec, "symbol": sym,
                   "key": strategy_key(rec.get("strategy_id", ""), sym, rec.get("direction", ""), rec.get("bar_time"))}
        return rec

    def strategy_hit(self, strategy_id: str, symbol: str, direction: str, bar_time: float | int | None) -> dict | None:
        """The furthest take profit a followed peer filled for this trade, if any."""
        recs = self._peer.get(strategy_key(strategy_id, symbol, direction, bar_time)) or []
        recs = [r for r in recs if r.get("kind") == "strategy"]
        return max(recs, key=lambda r: int(r.get("tp_level") or 0)) if recs else None

    def copy_hits(self, chat_id: int | None, msg_id: int | None, side: str) -> list[dict]:
        recs = self._peer.get(copy_key(chat_id, msg_id, side)) or []
        return [r for r in recs if r.get("kind") == "copy" and r.get("tp_price")]

    def is_done(self, ticket: int) -> bool:
        return int(ticket or 0) in self._done

    def mark_done(self, ticket: int, closed: bool) -> None:
        self._done[int(ticket or 0)] = time.time()
        if closed:
            self.closed_tickets.add(int(ticket or 0))

    @staticmethod
    def opened_in_time(position_open_time: float | int | None, rec: dict, slack_s: float = 60.0) -> bool:
        """The live leg was already open when the peer's take profit filled."""
        dt = float(rec.get("deal_time") or 0)
        if not dt or not position_open_time:
            return True
        return float(position_open_time) <= dt + slack_s

    def cleanup(self, older_than_s: float = KEEP_FILES_S) -> int:
        """Delete this instance's own published files older than two days."""
        n = 0
        d = self.root / self.self_name
        if not self.self_name or not d.is_dir():
            return 0
        cut = time.time() - older_than_s
        for f in d.glob("*.json"):
            try:
                if f.stat().st_mtime < cut:
                    f.unlink()
                    n += 1
            except OSError:
                pass
        return n


def is_sync_close(comment: str | None) -> bool:
    return str(comment or "").startswith(CLOSE_COMMENT)


tp_sync = TpSync.from_env()
