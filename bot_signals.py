#!/usr/bin/env python3
"""إضافة لـ bot_levels.py: إشارة لكل شمعة 5د + نهاية الجلسات + إيقاف الإشارات وقت الأخبار.
لا تنفّذ أي صفقة. تُستدعى من run() في bot_levels.py كل 5 دقائق.
"""
import os, traceback, datetime as dt

from bot_levels import (P, SESS, AR, tg, fetch_history, fetch_candles, atr_series,
                        trend_of, trend_text, collect_levels, session_window, sess_range,
                        all_events, ema)


def _e(k, d):
    v = os.getenv(k)
    return d if v in (None, "") else v


SIGNALS = str(_e("SIGNALS", "true")).lower() == "true"
SIG_SL_ATR = float(_e("SIG_SL_ATR", 1.5))     # SL = هذا × ATR(5د)
SIG_TP_R = float(_e("SIG_TP_R", 1.5))         # TP = هذا × المخاطرة
NEWS_BLOCK = int(_e("NEWS_BLOCK", 30))        # دقائق قبل/بعد الخبر بلا إشارات
NEUTRAL = float(_e("SIG_NEUTRAL", 0.03))      # أقل ميزة مقبولة
MIN_N = 30                                    # أقل عدد حالات مشابهة لاعتبار النسبة موثوقة


def closed_only(c, minutes, now):
    return [x for x in c if x["t"] + dt.timedelta(minutes=minutes) <= now]


def _states(c):
    cl = [x["c"] for x in c]
    e20, e50 = ema(cl, 20), ema(cl, 50)
    out = []
    for i, x in enumerate(c):
        if e20[i] is None or e50[i] is None:
            out.append(None)
        else:
            out.append((e20[i] > e50[i], x["c"] > e20[i], x["c"] > x["o"]))
    return out


def prob_up(c):
    """احتمال أن تغلق الشمعة التالية صاعدة، بتكرار الحالة نفسها في التاريخ (EMA20/50 + موقع الإغلاق + لون الشمعة)."""
    if len(c) < 80:
        return None
    st = _states(c)
    if st[-1] is None:
        return None
    up = n = 0
    for i in range(len(c) - 1):
        if st[i] == st[-1]:
            n += 1
            if c[i + 1]["c"] > c[i + 1]["o"]:
                up += 1
    return (up + 1) / (n + 2), n


def in_news_window(now):
    for t, title in all_events(now, back_h=1, fwd_h=1):
        if abs((t - now).total_seconds()) <= NEWS_BLOCK * 60:
            return title
    return None


def session_end_alerts(m15, now):
    if now.weekday() >= 5:
        return
    for name in SESS:
        a, b = session_window(name, now.date())
        if 0 <= (now - b).total_seconds() < P["RUN_WINDOW"] * 60:
            r = sess_range(m15, a, b)
            msg = f"🔕 انتهت جلسة {AR[name]}"
            if r:
                msg += f"\nقمة {r['h']:.2f} | قاع {r['l']:.2f} | المدى {r['h'] - r['l']:.1f}$"
            tg(msg)


def five_min_signal(cap, m15, now):
    if not SIGNALS:
        return
    m5 = fetch_history(cap, 2, "MINUTE_5")
    m5c = closed_only(m5, 5, now)
    if len(m5c) < 100:
        return
    last_close = m5c[-1]["t"] + dt.timedelta(minutes=5)
    if (now - last_close).total_seconds() > P["RUN_WINDOW"] * 60:
        return                                   # شمعة قديمة: تجاهل (مرة واحدة لكل شمعة)
    news = in_news_window(now)
    if news:
        tg(f"⏸ لا إشارة 5د الآن: نافذة خبر ({news}). انتظر إغلاق شمعتين بعد الخبر.")
        return

    h1 = fetch_candles(cap, 1000, res="HOUR")
    h4 = fetch_candles(cap, 1000, res="HOUR_4")
    tfs = [("5د", m5c), ("15د", closed_only(m15, 15, now)),
           ("1س", closed_only(h1, 60, now)), ("4س", closed_only(h4, 240, now))]
    probs = [(nm, prob_up(c)) for nm, c in tfs]
    got = [(nm, p) for nm, p in probs if p]
    if len(got) < 3:
        return

    s1 = trend_of(tfs[2][1], 50, 200)
    s4 = trend_of(tfs[3][1], 20, 50)
    ttxt, tkey = trend_text(s1, s4)

    lines = [f"⏱ شمعة 5د أغلقت {last_close:%H:%M} UTC | السعر {m5c[-1]['c']:.2f}",
             f"اتجاه السوق: {ttxt}",
             "📈 احتمال إغلاق الشمعة الجارية صاعدة (من تكرار الحالة نفسها تاريخياً):"]
    for nm, p in probs:
        if p:
            lines.append(f"• {nm}: {p[0] * 100:.0f}% (من {p[1]} حالة){' ⚠️ عينة صغيرة' if p[1] < MIN_N else ''}")
        else:
            lines.append(f"• {nm}: بيانات غير كافية")

    score = sum(p[0] - 0.5 for _, p in got) / len(got)
    if abs(score) < NEUTRAL:
        lines.append("⚪ لا توجد ميزة واضحة في هذه الشمعة: لا صفقة (انتظار).")
        tg("\n".join(lines))
        return

    side = 1 if score > 0 else -1
    atr = atr_series(m5c, 14)[-1]
    if not atr:
        return
    entry = m5c[-1]["c"]
    risk = SIG_SL_ATR * atr
    sl = entry - side * risk
    tp = entry + side * SIG_TP_R * risk
    note = ""
    levels, _, _ = collect_levels(m15, now)
    between = [l for l in levels if side * (l["price"] - entry) > 0.5 * risk and side * (l["price"] - tp) < 0]
    if between:
        l = min(between, key=lambda z: abs(z["price"] - entry))
        tp = l["price"] - side * 0.2
        note = f" (قبل {AR[l['name']]} {'قمة' if l['kind'] == 'H' else 'قاع'} {l['price']:.2f})"
    reward = abs(tp - entry)
    aligned = (tkey == "UP" and side == 1) or (tkey == "DOWN" and side == -1)
    cost_r = P["SPREAD"] / risk if risk else 0

    lines += [
        f"{'🟢 شراء BUY' if side == 1 else '🔴 بيع SELL'} | {'متوافقة مع اتجاه H1/H4' if aligned else 'ضد الاتجاه أو محايد: ضعيفة'}",
        f"دخول: {entry:.2f}",
        f"SL: {sl:.2f} (مخاطرة {risk:.1f}$)",
        f"TP: {tp:.2f}{note} (ربح {reward:.1f}$ ≈ {reward / risk:.2f}R)",
        f"تكلفة السبريد ≈ {cost_r:.2f}R",
        "⚠️ إشارة إحصائية غير مختبرة تاريخياً ولا تضمن النتيجة. جرّبها على حساب تجريبي فقط.",
    ]
    tg("\n".join(lines))


def extra(cap, m15, now):
    for fn in (session_end_alerts, ):
        try:
            fn(m15, now)
        except Exception:
            traceback.print_exc()
    try:
        five_min_signal(cap, m15, now)
    except Exception:
        traceback.print_exc()
