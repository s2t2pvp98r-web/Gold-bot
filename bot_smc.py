#!/usr/bin/env python3
"""bot_smc.py - إشارات صفقات SMC (دخول / وقف / هدف) تُرسل إلى تيليجرام فقط.
لا تنفّذ أي صفقة. تُستدعى من run() في bot_levels.py كل 5 دقائق.
المنطق مطابق لمؤشر TradingView: هيكل (BOS/MSS) + OB/FVG/Breaker + سحب سيولة + VWAP + فلتر H1.
"""
import os
import datetime as dt


def _e(k, d):
    v = os.getenv(k)
    return d if v in (None, "") else v


C = dict(
    ON=str(_e("SIG_ON", "true")).lower() == "true",
    LEN=int(_e("SIG_LEN", 5)),                      # طول القمم/القيعان
    RR=float(_e("SIG_RR", 2.0)),                    # نسبة الهدف إلى الوقف
    SL_BUF=float(_e("SIG_SL_BUF", 0.3)),            # هامش الوقف (× ATR)
    MIN_RISK=float(_e("SIG_MIN_RISK", 2.0)),        # أقل مسافة وقف بالدولار (بسبب السبريد)
    SESSIONS=[s.strip().upper() for s in str(_e("SIG_SESSIONS", "EUROPE,US")).split(",") if s.strip()],
    NEWS_MIN=int(_e("SIG_NEWS_MIN", 30)),           # لا إشارات ± دقيقة حول الأخبار القوية
    BARS=int(_e("SIG_BARS", 500)),
)


def analyze(c, L):
    """يعيد بناء الهيكل على شموع M5 ويعيد حالة آخر شمعة مغلقة."""
    n = len(c)
    if n < 60:
        return None
    trend = 0
    lastH = lastL = None
    lhb = llb = None
    hb = lb = True
    swH = swL = False
    bullOB, bearOB, brBear, brBull, bullFVG, bearFVG = [], [], [], [], [], []
    cpv, cv = 0.0, 0.0
    sH = sL = False

    for i in range(n):
        b = c[i]
        j = i - L
        if j >= L:
            if c[j]["h"] == max(c[k]["h"] for k in range(j - L, i + 1)):
                lastH, lhb, hb, swH = c[j]["h"], j, False, False
            if c[j]["l"] == min(c[k]["l"] for k in range(j - L, i + 1)):
                lastL, llb, lb, swL = c[j]["l"], j, False, False

        mssUp = mssDn = False
        if not hb and b["c"] > lastH:
            hb = True
            mssUp = trend == -1
            span = min(i - lhb, 100)
            off, mn = 0, b["l"]
            for k in range(span + 1):
                if c[i - k]["l"] < mn:
                    mn, off = c[i - k]["l"], k
            o = c[i - off]
            bullOB.append((o["h"], o["l"]))
            del bullOB[:-8]
            trend = 1
        if not lb and b["c"] < lastL:
            lb = True
            mssDn = trend == 1
            span = min(i - llb, 100)
            off, mx = 0, b["h"]
            for k in range(span + 1):
                if c[i - k]["h"] > mx:
                    mx, off = c[i - k]["h"], k
            o = c[i - off]
            bearOB.append((o["h"], o["l"]))
            del bearOB[:-8]
            trend = -1

        sH = sL = False
        if lastH is not None and not swH and not hb and b["h"] > lastH and b["c"] < lastH:
            swH = sH = True
        if lastL is not None and not swL and not lb and b["l"] < lastL and b["c"] > lastL:
            swL = sL = True

        if i >= 2:
            if b["l"] > c[i - 2]["h"] and c[i - 1]["c"] > c[i - 1]["o"]:
                bullFVG.append((b["l"], c[i - 2]["h"]))
                del bullFVG[:-8]
            if b["h"] < c[i - 2]["l"] and c[i - 1]["c"] < c[i - 1]["o"]:
                bearFVG.append((c[i - 2]["l"], b["h"]))
                del bearFVG[:-8]

        cl = b["c"]
        for z in bullOB[:]:
            if cl < z[1]:
                bullOB.remove(z)
                brBear.append(z)
        for z in bearOB[:]:
            if cl > z[0]:
                bearOB.remove(z)
                brBull.append(z)
        brBear = [z for z in brBear if not cl > z[0]]
        brBull = [z for z in brBull if not cl < z[1]]
        bullFVG = [z for z in bullFVG if not cl < z[1]]
        bearFVG = [z for z in bearFVG if not cl > z[0]]

        if mssUp or mssDn:
            cpv, cv = 0.0, 0.0
        cpv += (b["h"] + b["l"] + b["c"]) / 3
        cv += 1

    last = c[-1]
    return dict(
        trend=trend, vwap=cpv / cv, sweepH=sH, sweepL=sL,
        longZone=any(last["l"] <= z[0] and last["c"] > z[1] for z in bullOB + bullFVG + brBull),
        shortZone=any(last["h"] >= z[1] and last["c"] < z[0] for z in bearOB + bearFVG + brBear),
    )


def signals(bl, cap, m15, now):
    """bl = وحدة bot_levels نفسها (للاستفادة من دواله)."""
    if not C["ON"] or bl.market_closed(now):
        return
    act = bl.active_sessions(now)
    if not any(s in C["SESSIONS"] for s in act):
        return

    c5 = bl.parse_candles(cap.req("GET", f"/prices/{bl.P['EPIC']}?resolution=MINUTE_5&max={C['BARS']}"))
    if c5 and c5[-1]["t"] + dt.timedelta(minutes=5) > now:
        c5 = c5[:-1]                                  # نحذف الشمعة غير المغلقة
    if len(c5) < 80:
        return
    close_t = c5[-1]["t"] + dt.timedelta(minutes=5)
    if (now - close_t).total_seconds() > bl.P["RUN_WINDOW"] * 60:
        return                                        # شمعة قديمة (أُرسلت أو فاتت)

    for t, _ in bl.all_events(now, back_h=1, fwd_h=1):
        if abs((t - now).total_seconds()) <= C["NEWS_MIN"] * 60:
            return                                    # لا إشارات حول الأخبار القوية

    h1 = bl.fetch_candles(cap, 120, res="HOUR")
    cl = [x["c"] for x in h1]
    e20, e50 = bl.ema(cl, 20), bl.ema(cl, 50)
    if e20[-1] is None or e50[-1] is None:
        return
    bias = 1 if e20[-1] > e50[-1] else -1

    a = analyze(c5, C["LEN"])
    if not a:
        return
    b, prev = c5[-1], c5[-2]
    up, dn = b["c"] > b["o"], b["c"] < b["o"]

    levels, _, _ = bl.collect_levels(m15, now)
    ok = [l for l in levels if l["done"] or l["tag"] == "prev"]
    sessH = [l for l in ok if l["kind"] == "H" and b["h"] > l["price"] > b["c"]]
    sessL = [l for l in ok if l["kind"] == "L" and b["l"] < l["price"] < b["c"]]

    buy, sell = [], []
    if a["trend"] == 1 and b["c"] > a["vwap"] and up and a["longZone"] and bias == 1:
        buy.append("هيكل صاعد + رجوع لمنطقة طلب (OB/FVG) + فوق VWAP + H1 صاعد")
    if up and a["sweepL"]:
        buy.append("سحب سيولة قاع هيكلي ثم إغلاق صاعد")
    if up and sessL:
        buy.append(f"سحب سيولة قاع جلسة {bl.AR[sessL[0]['name']]} ({sessL[0]['price']:.2f})")
    if a["trend"] == -1 and b["c"] < a["vwap"] and dn and a["shortZone"] and bias == -1:
        sell.append("هيكل هابط + رجوع لمنطقة عرض (OB/FVG) + تحت VWAP + H1 هابط")
    if dn and a["sweepH"]:
        sell.append("سحب سيولة قمة هيكلية ثم إغلاق هابط")
    if dn and sessH:
        sell.append(f"سحب سيولة قمة جلسة {bl.AR[sessH[0]['name']]} ({sessH[0]['price']:.2f})")

    if (buy and sell) or not (buy or sell):
        return
    side = 1 if buy else -1
    reasons = buy if buy else sell

    atr = (bl.atr_series(c5, 14)[-1]) or 1.0
    e = b["c"]
    if side == 1:
        sl = min(b["l"], prev["l"]) - atr * C["SL_BUF"]
        risk = e - sl
        if risk < C["MIN_RISK"]:
            sl, risk = e - C["MIN_RISK"], C["MIN_RISK"]
        tp = e + risk * C["RR"]
    else:
        sl = max(b["h"], prev["h"]) + atr * C["SL_BUF"]
        risk = sl - e
        if risk < C["MIN_RISK"]:
            sl, risk = e + C["MIN_RISK"], C["MIN_RISK"]
        tp = e - risk * C["RR"]

    name = "شراء 🟢" if side == 1 else "بيع 🔴"
    ses = " + ".join(bl.AR[s] for s in act)
    msg = (f"📈 إشارة {name} {bl.P['EPIC']} (M5) | {now:%H:%M} UTC | {ses}\n"
           f"الدخول: {e:.2f}\n"
           f"الوقف: {sl:.2f} ({risk:.1f}$)\n"
           f"الهدف: {tp:.2f} (1:{C['RR']:g})\n"
           "الأسباب:\n" + "\n".join(f"• {r}" for r in reasons) +
           "\n⚠️ تنبيه فقط ولا ينفّذ صفقة، ولا يضمن النتيجة. جرّبه على التجريبي.")
    bl.tg(msg)
