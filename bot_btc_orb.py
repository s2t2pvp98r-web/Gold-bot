"""BTC ORB bot (Toby Crabel Opening Range Breakout) - alertes Telegram seulement.
Usage:  python bot_btc_orb.py            -> mode alerte (a lancer toutes les 5 min)
        python bot_btc_orb.py backtest   -> backtest hors echantillon
Aucune dependance externe. Donnees: Coinbase (public)."""
import os, sys, json, time, statistics as st
import urllib.request, urllib.parse
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

GRAN = 900                                   # bougies 15 min
DAYS = int(os.getenv("ORB_DAYS", "60"))
SESSIONS = os.getenv("ORB_SESSIONS", "00:00,13:30").split(",")   # heures UTC
RANGE_MIN = int(os.getenv("ORB_RANGE_MIN", "60"))                # duree du range
WINDOW_H = float(os.getenv("ORB_WINDOW_H", "8"))                 # duree de vie du trade
STOP_MODE = os.getenv("ORB_STOP", "mid")                         # mid | opposite
COST = float(os.getenv("BTC_COST_PCT", "0.1")) / 100
FRESH_MIN = int(os.getenv("ORB_FRESH_MIN", "7"))
TZ = ZoneInfo("Africa/Algiers")


def http(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "orb-bot"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def fetch():
    end = datetime.now(timezone.utc)
    cur = end - timedelta(days=DAYS)
    out = {}
    while cur < end:
        nxt = min(cur + timedelta(seconds=GRAN * 300), end)
        q = urllib.parse.urlencode({"granularity": GRAN, "start": cur.isoformat(), "end": nxt.isoformat()})
        for r in http("https://api.exchange.coinbase.com/products/BTC-USD/candles?" + q):
            out[r[0]] = r
        cur = nxt
        time.sleep(0.15)
    return [dict(t=r[0], l=r[1], h=r[2], o=r[3], c=r[4]) for _, r in sorted(out.items())]


def analyze(cs, s_ts, now_ts):
    rng_end = s_ts + RANGE_MIN * 60
    rc = [c for c in cs if s_ts <= c["t"] < rng_end]
    if len(rc) < RANGE_MIN * 60 // GRAN or rng_end > now_ts:
        return None
    hi, lo = max(c["h"] for c in rc), min(c["l"] for c in rc)
    win_end = rng_end + WINDOW_H * 3600
    after = [c for c in cs if rng_end <= c["t"] < win_end and c["t"] + GRAN <= now_ts]
    for i, c in enumerate(after):
        side = 1 if c["c"] > hi else -1 if c["c"] < lo else 0
        if side:
            entry = c["c"]
            stop = (hi + lo) / 2 if STOP_MODE == "mid" else (lo if side == 1 else hi)
            rest = after[i + 1:]
            mfe = 0.0
            for r in rest:                    # extension max avant le stop
                if (side == 1 and r["l"] <= stop) or (side == -1 and r["h"] >= stop):
                    break
                mfe = max(mfe, (r["h"] - entry) if side == 1 else (entry - r["l"]))
            return dict(hi=hi, lo=lo, W=hi - lo, side=side, entry=entry, stop=stop,
                        bt=c["t"] + GRAN, rest=rest, ext=mfe / (hi - lo), s=s_ts,
                        done=win_end <= now_ts)
    return dict(hi=hi, lo=lo, side=0, done=win_end <= now_ts, s=s_ts)


def sessions(cs, now_ts):
    d = datetime.fromtimestamp(cs[0]["t"], timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    d += timedelta(days=1)
    while d.timestamp() < now_ts:
        for s in SESSIONS:
            h, m = map(int, s.split(":"))
            yield int(d.replace(hour=h, minute=m).timestamp())
        d += timedelta(days=1)


def collect(cs, now_ts):
    return [a for s in sessions(cs, now_ts) if (a := analyze(cs, s, now_ts)) and a["side"] and a["done"]]


def targets(trades):
    ks = sorted(t["ext"] for t in trades)
    if len(ks) < 10:
        return None
    t1 = ks[int(len(ks) * 0.30)]               # atteint ~70% du temps
    t2 = st.mean(ks)
    t3 = t2 + st.pstdev(ks)
    rate = lambda x: sum(k >= x for k in ks) / len(ks)
    return [(t1, rate(t1)), (t2, rate(t2)), (t3, rate(t3))]


def simulate(t, k):
    risk = abs(t["entry"] - t["stop"])
    tp = t["entry"] + t["side"] * k * t["W"]
    res = None
    for r in t["rest"]:
        stop_hit = r["l"] <= t["stop"] if t["side"] == 1 else r["h"] >= t["stop"]
        tp_hit = r["h"] >= tp if t["side"] == 1 else r["l"] <= tp
        if stop_hit:
            res = -1.0; break
        if tp_hit:
            res = k * t["W"] / risk; break
    if res is None:
        last = t["rest"][-1]["c"] if t["rest"] else t["entry"]
        res = t["side"] * (last - t["entry"]) / risk
    return res - COST * t["entry"] / risk


def stats(trades, k):
    rs = [simulate(t, k) for t in trades]
    if not rs:
        return "aucun trade"
    w = [r for r in rs if r > 0]
    l = -sum(r for r in rs if r <= 0)
    pf = sum(w) / l if l else float("inf")
    return f"{len(rs)} trades | gains {len(w)/len(rs):.0%} | {sum(rs):+.1f}R | PF {pf:.2f}"


def backtest(cs, now_ts):
    tr = collect(cs, now_ts)
    cut = int(len(tr) * 0.7)
    train, test = tr[:cut], tr[cut:]
    tg = targets(train)
    out = [f"BTC ORB backtest | {DAYS}j | sessions {SESSIONS} | range {RANGE_MIN}min | stop={STOP_MODE} | cout {COST:.2%}"]
    if not tg:
        out.append("pas assez de trades")
    else:
        for name, (k, p) in zip(("T1", "T2", "T3"), tg):
            out.append(f"{name} = {k:.2f} x range (atteint {p:.0%})\n  train: {stats(train, k)}\n  TEST: {stats(test, k)}")
    tg_send("\n".join(out))


def tg_send(text):
    tok, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat):
        print(text); return
    http(f"https://api.telegram.org/bot{tok}/sendMessage",
         urllib.parse.urlencode({"chat_id": chat, "text": text}).encode())


def live(cs, now_ts):
    tg = targets(collect(cs, now_ts))
    if not tg:
        print("pas assez d'historique"); return
    for s in sessions(cs, now_ts + 86400):
        a = analyze(cs, s, now_ts)
        if not a or not a["side"] or a["done"] or now_ts - a["bt"] > FRESH_MIN * 60:
            continue
        sd = "شراء BUY 🟢" if a["side"] == 1 else "بيع SELL 🔴"
        lv = [a["entry"] + a["side"] * k * a["W"] for k, _ in tg]
        t = datetime.fromtimestamp(a["bt"], TZ).strftime("%H:%M")
        tg_send(
            f"BTC ORB | {sd} | {t} (الجزائر)\n"
            f"الدخول: {a['entry']:.0f}\nوقف الخسارة: {a['stop']:.0f}\n"
            f"الهدف 1 (الأعلى احتمالاً {tg[0][1]:.0%}): {lv[0]:.0f}\n"
            f"الهدف 2 ({tg[1][1]:.0%}): {lv[1]:.0f}\nالهدف 3 ({tg[2][1]:.0%}): {lv[2]:.0f}\n"
            f"Range: {a['lo']:.0f} - {a['hi']:.0f}")
        return
    print("pas de breakout frais")


if __name__ == "__main__":
    cs = fetch()
    now = int(time.time())
    cs = [c for c in cs if c["t"] + GRAN <= now]
    (backtest if len(sys.argv) > 1 and sys.argv[1] == "backtest" else live)(cs, now)
