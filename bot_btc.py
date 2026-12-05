#!/usr/bin/env python3
"""Bitcoin (BTCUSD) - تنبيهات وإشارات فقط (لا ينفّذ أي صفقة).
يُستدعى من bot_levels.py ولا يغيّر شيئاً في تحليل الذهب: يستعمل أدواته فقط.
  python bot_levels.py btc     # تحليل + شارت البيتكوين الآن
  python bot_levels.py btcbt   # اختبار استراتيجية الإشارة على تاريخ البيتكوين
"""
import os, traceback, datetime as dt


def _e(k, d):
    v = os.getenv(k)
    return d if v in (None, "") else v


B = dict(
    EPIC=_e("BTC_EPIC", "BTCUSD"),
    ENABLED=_e("BTC_ENABLED", "true").lower() == "true",
    SIGNALS=_e("BTC_SIGNALS", "true").lower() == "true",
    DON=int(_e("BTC_DON", 20)),             # عدد شموع H1 لقمة/قاع الاختراق
    SL_ATR=float(_e("BTC_SL_ATR", 2.0)),    # وقف الخسارة = 2 × ATR(H1)
    TP_R=float(_e("BTC_TP_R", 2.0)),        # الهدف = 2R
    HOLD=int(_e("BTC_HOLD", 48)),           # أقصى مدة بالساعات
    COST_PCT=float(_e("BTC_COST_PCT", 0.05)),   # تكلفة السبريد % (للاختبار فقط)
    BREAK_PCT=float(_e("BTC_BREAK_PCT", 0.05)), # أقل مسافة للاختراق % من السعر
    WINDOW=int(_e("BTC_WINDOW", 5)),        # دقائق: نعالج الشمعة التي أُغلقت قبل أقل من هذه المدة
    BT_PAGES=int(_e("BTC_BT_PAGES", 8)),
    CHART_BARS=int(_e("BTC_CHART_BARS", 192)),
)
TAG = "₿ BTC"


# ---------------------------------------------------------------- بيانات
def candles(L, cap, res, n):
    js = cap.req("GET", f"/prices/{B['EPIC']}?resolution={res}&max={n}")
    return L.parse_candles(js)


def closed(c, minutes, now):
    """نحذف الشمعة الجارية (لم تُغلق بعد)."""
    if c and c[-1]["t"] + dt.timedelta(minutes=minutes) > now:
        return c[:-1]
    return c


def history(L, cap, pages, res="HOUR"):
    allc, to = {}, None
    for _ in range(pages):
        q = f"/prices/{B['EPIC']}?resolution={res}&max=1000"
        if to:
            q += "&to=" + to.strftime("%Y-%m-%dT%H:%M:%S")
        ch = L.parse_candles(cap.req("GET", q))
        if not ch:
            break
        for x in ch:
            allc[x["t"]] = x
        to = min(x["t"] for x in ch) - dt.timedelta(seconds=1)
    return [allc[k] for k in sorted(allc)]


def indicators(L, c):
    cl = [x["c"] for x in c]
    return dict(e50=L.ema(cl, 50), e200=L.ema(cl, 200), atr=L.atr_series(c, 14))


# ---------------------------------------------------------------- المستويات (البيتكوين 24/7: مستويات يومية)
def levels(m15, now):
    d0 = dt.datetime(now.year, now.month, now.day)
    one = dt.timedelta(days=1)

    def rng(a, b, need):
        xs = [x for x in m15 if a <= x["t"] < b]
        if len(xs) < need:
            return None
        return max(x["h"] for x in xs), min(x["l"] for x in xs)
    out = []
    r = rng(d0 - one, d0, 80)
    if r:
        out += [("PD H", "قمة أمس", r[0], True), ("PD L", "قاع أمس", r[1], True)]
    r = rng(d0 - 7 * one, d0, 400)
    if r:
        have = {round(l[2], 2) for l in out}
        if round(r[0], 2) not in have:
            out.append(("7D H", "قمة 7 أيام", r[0], True))
        if round(r[1], 2) not in have:
            out.append(("7D L", "قاع 7 أيام", r[1], True))
    r = rng(d0, d0 + one, 8)
    if r:
        out += [("Today H", "قمة اليوم", r[0], False), ("Today L", "قاع اليوم", r[1], False)]
    return out


# ---------------------------------------------------------------- منطق الإشارة (نفسه في التنبيه الحي وفي الاختبار)
def entry_side(c, ind, i, don):
    """عند إغلاق الشمعة i: 1 شراء، -1 بيع، 0 لا شيء. اتجاه H1 (EMA50/200) + كسر قمة/قاع don شمعة."""
    e50, e200, atr = ind["e50"][i], ind["e200"][i], ind["atr"][i]
    if e50 is None or e200 is None or atr is None or i < don + 1:
        return 0, 0.0
    b = c[i]
    hh = max(x["h"] for x in c[i - don:i])
    ll = min(x["l"] for x in c[i - don:i])
    if e50 > e200 and b["c"] > e50 and b["c"] > hh:
        return 1, atr
    if e50 < e200 and b["c"] < e50 and b["c"] < ll:
        return -1, atr
    return 0, atr


def backtest(L, c, ind, lo=210, hi=None, don=None, sl_atr=None, tp_r=None, hold=None):
    don = don or B["DON"]
    sl_atr = sl_atr or B["SL_ATR"]
    tp_r = tp_r or B["TP_R"]
    hold = hold or B["HOLD"]
    hi = min(hi if hi is not None else len(c) - 1, len(c) - 1)
    trades, pos = [], None
    for i in range(max(lo, 210, don + 1), hi):
        b = c[i]
        if pos:
            pos["age"] += 1
            s = pos["s"]
            sl_hit = b["l"] <= pos["sl"] if s == 1 else b["h"] >= pos["sl"]
            tp_hit = b["h"] >= pos["tp"] if s == 1 else b["l"] <= pos["tp"]
            ex = None
            if sl_hit:
                ex = pos["sl"]          # الأسوأ أولاً
            elif tp_hit:
                ex = pos["tp"]
            elif pos["age"] >= hold:
                ex = b["c"]
            if ex is not None:
                cost = pos["e"] * B["COST_PCT"] / 100
                trades.append(((ex - pos["e"]) * s - cost) / pos["risk"])
                pos = None
        if pos is None:
            side, atr = entry_side(c, ind, i, don)
            if side:
                e = c[i + 1]["o"]
                risk = sl_atr * atr
                pos = dict(s=side, e=e, sl=e - side * risk, tp=e + side * tp_r * risk, risk=risk, age=0)
    return L.stats(trades)


# ---------------------------------------------------------------- التحليل والشارت
def analysis(L, m15, h1, h4, now):
    cur = m15[-1]["c"]
    s1, s4 = L.trend_of(h1, 50, 200), L.trend_of(h4, 20, 50)
    ttxt, tkey = L.trend_text(s1, s4)
    lv = levels(m15, now)
    atr = L.atr_series(h1, 14)[-1] or 0.0
    lines = [f"{TAG} | {now:%Y-%m-%d %H:%M} UTC", f"السعر: {cur:,.0f}$", f"الاتجاه: {ttxt}"]
    old = [x for x in m15 if x["t"] <= now - dt.timedelta(hours=24)]
    if old:
        lines.append(f"التغيّر خلال 24 ساعة: {100 * (cur / old[-1]['c'] - 1):+.2f}%")
    if lv:
        lines.append("المستويات:")
        for en, ar, p, fixed in lv:
            lines.append(f"• {ar}: {p:,.0f} ({p - cur:+,.0f}$)")
    ups = sorted([l for l in lv if l[2] > cur], key=lambda l: l[2])
    dns = sorted([l for l in lv if l[2] < cur], key=lambda l: -l[2])
    if ups:
        lines.append(f"أقرب مقاومة: {ups[0][2]:,.0f} ({ups[0][1]})")
    if dns:
        lines.append(f"أقرب دعم: {dns[0][2]:,.0f} ({dns[0][1]})")
    if atr:
        lines.append(f"الحركة المعتادة لساعة ≈ {atr:,.0f}$")
    lines.append("🎯 سيناريوهات (شروط لا تنبؤات):")
    if ups:
        lines.append(f"• صعودي: إغلاق شمعة M15 فوق {ups[0][2]:,.0f}.")
    if dns:
        lines.append(f"• هبوطي: إغلاق شمعة M15 تحت {dns[0][2]:,.0f}.")
    lines.append("⚠️ تحليل وصفي وليس توصية، ولا يضمن اتجاه السعر.")
    return "\n".join(lines), lv, cur, tkey


def make_chart(m15, lv, cur, tkey, now, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    cc = m15[-B["CHART_BARS"]:]
    t0, t1 = cc[0]["t"], cc[-1]["t"] + dt.timedelta(minutes=15)
    fig, ax = plt.subplots(figsize=(12, 7), dpi=110)
    lo_p, hi_p = min(x["l"] for x in cc), max(x["h"] for x in cc)
    pad = (hi_p - lo_p) * 0.06 + 1e-6
    ylo, yhi = lo_p - pad, hi_p + pad
    w = 10 / 1440
    for x in cc:
        xn = mdates.date2num(x["t"]) + 7.5 / 1440
        col = "#1f9d55" if x["c"] >= x["o"] else "#d64545"
        ax.vlines(xn, x["l"], x["h"], color=col, lw=1)
        ax.bar(xn, max(abs(x["c"] - x["o"]), (yhi - ylo) * 0.0008), bottom=min(x["o"], x["c"]),
               width=w, color=col, lw=0)
    ax.xaxis_date()
    colors = {"PD": "#5b7fbf", "7D": "#8e5bbf", "To": "#888888"}
    for en, ar, p, fixed in lv:
        if not (ylo <= p <= yhi):
            continue
        col = colors.get(en[:2], "#888888")
        ax.hlines(p, mdates.date2num(t0), mdates.date2num(t1), colors=col,
                  linestyles="-" if fixed else ":", lw=1.1, alpha=0.9)
        ax.text(mdates.date2num(t1) + 0.003, p, f"{en} {p:,.0f}", fontsize=7.5, va="center", color=col)
    ax.axhline(cur, color="black", lw=0.8, ls="--")
    ax.text(mdates.date2num(t0), cur, f" {cur:,.0f}", fontsize=8, va="bottom")
    ax.set_xlim(mdates.date2num(t0), mdates.date2num(t1 + (t1 - t0) * 0.18))
    ax.set_ylim(ylo, yhi)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %H:%M"))
    fig.autofmt_xdate()
    ax.grid(alpha=0.15)
    ax.set_title(f"{B['EPIC']} M15 | {now:%Y-%m-%d %H:%M} UTC | Trend H1/H4: {tkey}")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


# ---------------------------------------------------------------- التنبيهات الحية
def fresh(last_t, minutes, now):
    """هل أُغلقت الشمعة قبل أقل من WINDOW دقائق؟ (كل شمعة تُعالج مرة واحدة تقريباً)"""
    age = (now - (last_t + dt.timedelta(minutes=minutes))).total_seconds()
    return 0 <= age < B["WINDOW"] * 60


def check_signal(L, h1, h4, now):
    if len(h1) < 215 or not fresh(h1[-1]["t"], 60, now):
        return
    ind = indicators(L, h1)
    i = len(h1) - 1
    side, atr = entry_side(h1, ind, i, B["DON"])
    if not side:
        return
    e = h1[i]["c"]
    risk = B["SL_ATR"] * atr
    sl, tp = e - side * risk, e + side * B["TP_R"] * risk
    s4 = L.trend_of(h4, 20, 50) if len(h4) >= 60 else 0
    nm = {1: "صاعد", -1: "هابط", 0: "محايد"}
    T = h1[i]["t"] + dt.timedelta(hours=1)
    L.tg(f"{TAG} | {'🟢 إشارة شراء' if side == 1 else '🔴 إشارة بيع'} (إغلاق شمعة H1 {T:%H:%M} UTC)\n"
         f"الدخول التقريبي: {e:,.0f}\n"
         f"وقف الخسارة: {sl:,.0f} (مخاطرة {risk:,.0f}$)\n"
         f"الهدف: {tp:,.0f} ({B['TP_R']:g}R = {B['TP_R'] * risk:,.0f}$)\n"
         f"الإغلاق بعد {B['HOLD']} ساعة إن لم يُضرب أحدهما\n"
         f"السبب: اتجاه H1 {'صاعد' if side == 1 else 'هابط'} (EMA50/200) + إغلاق "
         f"{'فوق' if side == 1 else 'تحت'} {'قمة' if side == 1 else 'قاع'} {B['DON']} شمعة | H4 {nm[s4]}\n"
         f"⚠️ تنبيه آلي وليس توصية مالية.")


def check_breaks(L, m15, now):
    if len(m15) < 3 or not fresh(m15[-1]["t"], 15, now):
        return
    prev, cur = m15[-2]["c"], m15[-1]["c"]
    buf = cur * B["BREAK_PCT"] / 100
    hits = []
    for en, ar, p, fixed in levels(m15, now):
        if fixed and (prev - p) * (cur - p) < 0 and abs(cur - p) >= buf:
            hits.append(f"{ar} {p:,.0f} {'صعوداً' if cur > prev else 'هبوطاً'}")
    if hits:
        L.tg(f"{TAG} | 🔔 كسر: " + "، ".join(hits) + f" | السعر الآن {cur:,.0f}")


def run(L, now):
    if not B["ENABLED"]:
        return
    cap = L.Capital()
    m15 = closed(candles(L, cap, "MINUTE_15", 1000), 15, now)
    h1 = closed(candles(L, cap, "HOUR", 400), 60, now)
    h4 = closed(candles(L, cap, "HOUR_4", 200), 240, now)
    if len(m15) < 100 or len(h1) < 50:
        print("BTC: بيانات غير كافية")
        return
    if B["SIGNALS"]:
        try:
            check_signal(L, h1, h4, now)
        except Exception:
            traceback.print_exc()
    try:
        check_breaks(L, m15, now)
    except Exception:
        traceback.print_exc()


# ---------------------------------------------------------------- أوامر يدوية
def cmd_now(L):
    cap = L.Capital()
    now = L.utcnow()
    m15 = closed(candles(L, cap, "MINUTE_15", 1000), 15, now)
    h1 = closed(candles(L, cap, "HOUR", 400), 60, now)
    h4 = closed(candles(L, cap, "HOUR_4", 200), 240, now)
    text, lv, cur, tkey = analysis(L, m15, h1, h4, now)
    path = "/tmp/btc.png"
    try:
        make_chart(m15, lv, cur, tkey, now, path)
        L.tg_photo(path, f"{TAG} | {cur:,.0f} | {tkey}")
    except Exception:
        traceback.print_exc()
    L.tg(text)


def cmd_backtest(L):
    cap = L.Capital()
    c = history(L, cap, B["BT_PAGES"])
    ind = indicators(L, c)
    k = int(len(c) * 0.7)
    L.tg(f"{TAG} | ⏪ اختبار إشارة H1 (اتجاه EMA50/200 + كسر {B['DON']} شمعة، SL {B['SL_ATR']:g}×ATR، "
         f"TP {B['TP_R']:g}R، تكلفة {B['COST_PCT']}%): {len(c)} شمعة "
         f"({c[0]['t']:%Y-%m-%d} → {c[-1]['t']:%Y-%m-%d})\n"
         f"الكل: {L.fmt(backtest(L, c, ind))}\n"
         f"تدريب (70%): {L.fmt(backtest(L, c, ind, 210, k))}\n"
         f"اختبار خارج العينة (30%): {L.fmt(backtest(L, c, ind, k, None))}")
