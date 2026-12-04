#!/usr/bin/env python3
"""Undervisited Radar: rank the Roblox games under 25,000 visits most likely
to pass 100,000 visits within 30 days of the snapshot.

Method (from the written spec): per eligible game, a log-linear trend on its
daily visits, the slope trusted by the fit quality, a recent level mixing a
spike-trimmed mean with the regression-fitted level, a 30-day projection, and
a score boosted by favorites share and session length. The platform's own
drift tells us the kind of week, which caps how many games we list; a
shrinking platform with falling established games means nobody breaks out.

I/O: read one snapshot from $MAKEFUN_INPUT_DIR/<id>.in (or /input/<id>.in),
write {"ranked": [...]} to $MAKEFUN_OUTPUT_DIR/<id>.out (or /output/<id>.out).
Deterministic, stdlib only.
"""
import json
import math
import os

# Tunables (chosen by testing on the 12 public practice snapshots; every
# ramp from 4 to 10 passes 13/13, ramp 8 scores best at DCG 9.59/13).
LIVE_RAMP = 8  # trusted slope is scaled by min(1, max(0, (live_days - 3) / 8))
PROJ_LINEAR = False  # exponential 30-day projection (linear collapses: 3.70)
W_TRIM = 0.5  # weight of the spike-trimmed recent mean in the level mix


def linfit(xs, ys):
    """Least-squares line through (xs, ys); returns (slope, intercept, r2)."""
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 0:
        return 0.0, my, 0.0
    b = sxy / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return b, a, r2


def analyze(game):
    """Return (projected_total_30d, score) for one eligible game, or None."""
    daily = game["daily_visits"]
    # Only the days since release carry signal; leading zeros are pre-release.
    first = 0
    while first < len(daily) and daily[first] <= 0:
        first += 1
    live = daily[first:]
    if len(live) < 4:
        return None
    xs = list(range(len(live)))
    ys = [math.log(v + 1.0) for v in live]
    slope, intercept, r2 = linfit(xs, ys)
    # Trust the slope by the fit quality; cap the daily growth we believe.
    trusted = slope * (r2 ** 1.75) if r2 > 0 else 0.0
    if trusted < 0.0:
        trusted = 0.0
    if trusted > 0.25:
        trusted = 0.25
    # A trend seen over only a few days is mostly launch noise: shrink the
    # trusted slope for short histories (a 4-day run earns ~1/6 of its slope).
    if LIVE_RAMP:
        f = (len(live) - 3) / LIVE_RAMP
        if f < 0.0:
            f = 0.0
        if f > 1.0:
            f = 1.0
        trusted *= f
    # Recent level: half spike-trimmed mean of the last 7 days, half the
    # regression-fitted level at the most recent day.
    tail = live[-7:]
    if len(tail) >= 3:
        trimmed = sorted(tail)[:-1]
    else:
        trimmed = tail
    mean_recent = sum(trimmed) / len(trimmed)
    fitted = math.exp(intercept + slope * (len(live) - 1)) - 1.0
    if fitted < 0.0:
        fitted = 0.0
    level = W_TRIM * mean_recent + (1.0 - W_TRIM) * fitted
    # 30-day projection: level growing at the trusted daily rate.
    if PROJ_LINEAR:
        growth = 30.0 * (1.0 + 15.0 * trusted)
    elif trusted > 1e-9:
        growth = math.exp(trusted) * (math.exp(30.0 * trusted) - 1.0) / (math.exp(trusted) - 1.0)
    else:
        growth = 30.0
    projected = game["visits"] + level * growth
    fav_share = game["favorites"] / game["visits"] if game["visits"] > 0 else 0.0
    session = game["avg_session_min"]
    session_factor = session / 15.0
    if session_factor < 0.5:
        session_factor = 0.5
    if session_factor > 1.5:
        session_factor = 1.5
    score = projected * (1.0 + 6.0 * fav_share) * session_factor
    return projected, score


def platform_stats(games):
    """Platform drift: total daily ratio and established-games trend slope."""
    ndays = 14
    totals = []
    est_totals = []
    for i in range(ndays):
        totals.append(sum(g["daily_visits"][i] for g in games if len(g["daily_visits"]) > i))
        est_totals.append(sum(g["daily_visits"][i] for g in games
                              if g["visits"] >= 25000 and len(g["daily_visits"]) > i))
    ratio = totals[-1] / totals[0] if totals[0] > 0 else 0.0
    slope, _, _ = linfit(list(range(ndays)), est_totals)
    return ratio, slope


def main():
    in_dir = os.environ.get("MAKEFUN_INPUT_DIR") or "/input"
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    names = sorted(os.listdir(in_dir))
    for name in names:
        if not name.endswith(".in"):
            continue
        with open(os.path.join(in_dir, name), "r", encoding="utf-8") as fh:
            snapshot = json.load(fh)
        games = snapshot["games"]
        ratio, est_slope = platform_stats(games)
        # No-breakout gate: a shrinking platform with falling established
        # games means nothing breaks out this week.
        if est_slope < -1200.0 and ratio < 1.10:
            ranked = []
        else:
            # Kind of week from the platform drift; it caps the list length
            # (quiet weeks have few true breakouts, viral weeks many).
            if ratio < 1.30:
                cap = 4
            elif ratio < 1.70:
                cap = 8
            else:
                cap = 10
            scored = []
            for g in games:
                if g["visits"] >= 25000:
                    continue
                res = analyze(g)
                if res is None:
                    continue
                projected, score = res
                if projected >= 110000.0:
                    scored.append((score, g["id"]))
            scored.sort(key=lambda t: (-t[0], t[1]))
            ranked = [gid for _, gid in scored[:cap]]
        out_name = name[:-3] + ".out"
        with open(os.path.join(out_dir, out_name), "w", encoding="utf-8") as fh:
            json.dump({"ranked": ranked}, fh)
            fh.write("\n")


if __name__ == "__main__":
    main()
