"""Replay trades on daily candles, many at once. Pure numpy (no pandas, no Streamlit), so every rule can be checked against a plain loop.

THE CONVENTIONS (every one chosen to NOT flatter the setup; a daily bar can not say what happened inside the day)
  entry       at the OPEN of the first session after the signal (the signal is known only after the close). A long is taken only if that open is not above the
              top of the entry zone (no chasing) and is above the stop; a short mirrors this. If the open already sits at or beyond the target, there is no trade.
  stop        a long is stopped when the low reaches the stop, a short when the high does. If a session OPENS beyond the stop (a gap) the exit is at the open, which is
              worse than the stop: R below -1 is possible and is what really happens.
  target      the high (long) or low (short) reaches the target. If the session opens beyond the target the exit is at the open, which is better than the target.
  both        if one session's range touches BOTH the stop and the target, the stop is taken. Without intraday data this is the cautious choice. 'conflict' marks those trades.
  time        a trade still running at the close of its last allowed session (max_hold sessions, the entry session counting as the first) exits at that close.
  open        if the candles stop before the trade has finished (the data is too recent), the trade is 'open' and is marked at the last close, not counted as a result.
  entry day   the entry session counts: after buying at the open, the same day's low can already stop the trade.

R (the risk) is the distance from the entry price to the stop, so a trade that gaps down through the stop loses more than 1 R. r_gross is the result in R before costs (see core/costs.py).

STATUS values: closed, open, pending (the entry session has no candle yet), skip_zone (the open was beyond the entry zone), skip_stop (the open was at or beyond the stop),
skip_target (the open was at or beyond the target), bad (an input was missing or the stop is on the wrong side).
REASON values for closed trades: stop, stop_gap, target, target_gap, time.
"""
from __future__ import annotations

import numpy as np

STATUSES = ("closed", "open", "pending", "skip_zone", "skip_stop", "skip_target", "bad")
REASONS = ("stop", "stop_gap", "target", "target_gap", "time")


def gather_windows(values, start, last, width: int) -> np.ndarray:
    """A (n, width) array: row k holds values[start[k]], values[start[k] + 1], ... up to and including index last[k]; positions beyond last[k] (or beyond the array) are NaN.
    start and last are integer index arrays of the same length."""
    values = np.asarray(values, dtype=float)
    start, last = np.asarray(start, dtype=np.int64), np.asarray(last, dtype=np.int64)
    idx = start[:, None] + np.arange(width, dtype=np.int64)[None, :]
    ok = (idx <= last[:, None]) & (idx >= 0) & (idx < len(values))
    out = values[np.clip(idx, 0, max(len(values) - 1, 0))] if len(values) else np.full(idx.shape, np.nan)
    return np.where(ok, out, np.nan)


def simulate_batch(o, h, l, c, d, zone_lo, zone_hi, stop, target, max_hold: int | None = None) -> dict:
    """Replay n trades. o, h, l, c are (n, W) arrays of the sessions starting with the ENTRY session (column 0) and NaN after the last available candle. d is +1 (long) or -1
    (short); zone_lo, zone_hi, stop and target are prices. Returns a dictionary of arrays of length n: status, reason, entry, exit, risk, held (sessions in the trade),
    exit_col, r_gross (closed trades), r_mark (open trades, marked at the last close), mfe and mae (best and worst excursion in R), conflict, last_close."""
    o, h, l, c = (np.asarray(x, dtype=float) for x in (o, h, l, c))
    if o.ndim != 2 or not (o.shape == h.shape == l.shape == c.shape):
        raise ValueError("o, h, l and c must be 2-dimensional arrays of the same shape")
    n, W = o.shape
    H = W if max_hold is None else int(max_hold)
    if H < 1 or H > W:
        raise ValueError(f"max_hold must be between 1 and the number of columns ({W}), got {max_hold}")
    d, zone_lo, zone_hi, stop, target = (np.broadcast_to(np.asarray(x, dtype=float), (n,)).copy() for x in (d, zone_lo, zone_hi, stop, target))
    status = np.full(n, "", dtype=object)
    reason = np.full(n, "", dtype=object)
    entry = np.full(n, np.nan)
    exit_ = np.full(n, np.nan)
    risk = np.full(n, np.nan)
    held = np.zeros(n, dtype=np.int64)
    exit_col = np.full(n, -1, dtype=np.int64)
    mfe = np.full(n, np.nan)
    mae = np.full(n, np.nan)
    conflict = np.zeros(n, dtype=bool)
    last_close = np.full(n, np.nan)
    if n == 0:
        return dict(status=status, reason=reason, entry=entry, exit=exit_, risk=risk, held=held, exit_col=exit_col, r_gross=np.full(0, np.nan), r_mark=np.full(0, np.nan), mfe=mfe, mae=mae, conflict=conflict, last_close=last_close)
    with np.errstate(invalid="ignore", divide="ignore"):
        inputs_ok = np.isfinite(zone_lo) & np.isfinite(zone_hi) & np.isfinite(stop) & np.isfinite(target) & ((d == 1) | (d == -1))
        status[~inputs_ok] = "bad"
        bar0 = np.isfinite(o[:, 0]) & np.isfinite(h[:, 0]) & np.isfinite(l[:, 0]) & np.isfinite(c[:, 0])
        todo = inputs_ok.copy()
        status[todo & ~bar0] = "pending"
        todo &= bar0
        o0 = o[:, 0]
        long_ = d > 0
        zone_bad = todo & np.where(long_, o0 > zone_hi, o0 < zone_lo)
        status[zone_bad] = "skip_zone"
        todo &= ~zone_bad
        stop_bad = todo & (d * (o0 - stop) <= 0)
        status[stop_bad] = "skip_stop"
        todo &= ~stop_bad
        tgt_bad = todo & (d * (target - o0) <= 0)
        status[tgt_bad] = "skip_target"
        todo &= ~tgt_bad
        active = todo
        entry[active] = o0[active]
        risk[active] = (d * (entry - stop))[active]
        done = np.zeros(n, dtype=bool)
        for j in range(H):
            cur = active & ~done
            if not cur.any():
                break
            ok_j = np.isfinite(o[:, j]) & np.isfinite(h[:, j]) & np.isfinite(l[:, j]) & np.isfinite(c[:, j])
            miss = cur & ~ok_j
            if miss.any():
                status[miss] = "open"
                held[miss] = j
                last_close[miss] = c[miss, j - 1] if j > 0 else np.nan
                done |= miss
            cur &= ok_j
            if not cur.any():
                continue
            oj, hj, lj, cj = o[:, j], h[:, j], l[:, j], c[:, j]
            if j > 0:
                sgap = cur & (d * (oj - stop) <= 0)
                tgap = cur & ~sgap & (d * (oj - target) >= 0)
            else:
                sgap = np.zeros(n, dtype=bool)
                tgap = np.zeros(n, dtype=bool)
            rest = cur & ~sgap & ~tgap
            adv = np.where(long_, lj, hj)
            fav = np.where(long_, hj, lj)
            s_hit = rest & (d * (adv - stop) <= 0)
            t_hit = rest & (d * (fav - target) >= 0)
            conf = s_hit & t_hit
            conflict |= conf
            f_r = d * (fav - entry) / risk
            a_r = d * (entry - adv) / risk
            mfe = np.where(cur, np.fmax(mfe, f_r), mfe)
            mae = np.where(cur, np.fmax(mae, a_r), mae)
            ex_stop, ex_tgt = s_hit, t_hit & ~s_hit
            for mask, price, why in ((sgap, oj, "stop_gap"), (tgap, oj, "target_gap"), (ex_stop, stop, "stop"), (ex_tgt, target, "target")):
                if mask.any():
                    exit_[mask] = price[mask]
                    reason[mask] = why
                    status[mask] = "closed"
                    held[mask] = j + 1
                    exit_col[mask] = j
            exited = sgap | tgap | ex_stop | ex_tgt
            if j == H - 1:
                tm = cur & ~exited
                exit_[tm] = cj[tm]
                reason[tm] = "time"
                status[tm] = "closed"
                held[tm] = j + 1
                exit_col[tm] = j
                exited = exited | tm
            done |= exited
    closed = status == "closed"
    still = (status == "") & active
    status[still] = "open"
    with np.errstate(invalid="ignore", divide="ignore"):
        r_gross = np.where(closed, d * (exit_ - entry) / risk, np.nan)
        r_mark = np.where(status == "open", d * (last_close - entry) / risk, np.nan)
    return dict(status=status, reason=reason, entry=entry, exit=exit_, risk=risk, held=held, exit_col=exit_col, r_gross=r_gross, r_mark=r_mark, mfe=mfe, mae=mae, conflict=conflict, last_close=last_close)
