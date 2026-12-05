#!/usr/bin/env python3
"""Gold Levels & Trend Bot - تنبيهات وتحليل فقط (لا ينفّذ أي صفقة).
الأوامر:
  python bot_levels.py run       # يُستدعى كل 5 دقائق: افتتاح الجلسات، قبل/بعد الأخبار، اختراق قمم وقيعان الجلسات
  python bot_levels.py chart     # شارت + تحليل كامل الآن
  python bot_levels.py fed       # كيف تحرك الذهب بعد قرارات الفدرالي في 2026
  python bot_levels.py backtest  # اختبار استراتيجية اتجاه H1 (كسر قمة/قاع) مع تقسيم تدريب/اختبار
  python bot_levels.py grid      # بحث إعدادات على 70% ثم اختبارها على 30%
"""
import os, re, sys, itertools, traceback, datetime as dt
from zoneinfo import ZoneInfo
import requests


def _e(k, d):
    v = os.getenv(k)
    return d if v in (None, "") else v


P = dict(
    EPIC=_e("EPIC", "GOLD"),
    RUN_WINDOW=int(_e("RUN_WINDOW", 4)),          # دقائق
    BREAK_BUF=float(_e("BREAK_BUF", 0.3)),        # أقل مسافة للاختراق بالدولار
    CHART_BARS=int(_e("CHART_BARS", 192)),        # شموع M15 في الشارت (~يومان)
    SPREAD=float(_e("SPREAD", 0.5)),
    BT_PAGES=int(_e("BT_PAGES", 8)),
)

# الجلسات: الاسم -> (المنطقة الزمنية، بداية محلية، نهاية محلية، لون)
SESS = {
    "ASIA": ("UTC", (0, 0), (8, 0), "#5b7fbf"),
    "EUROPE": ("Europe/London", (8, 0), (16, 30), "#3fa66b"),
    "US": ("America/New_York", (8, 0), (17, 0), "#e08a2e"),
}
AR = {"ASIA": "آسيا", "EUROPE": "أوروبا", "US": "أمريكا"}

# قرارات الفدرالي 2026 (اليوم الثاني من كل اجتماع، 2:00 م بتوقيت نيويورك) - مصدر: federalreserve.gov
FOMC_2026 = [(1, 28), (3, 18), (4, 29), (6, 17), (7, 29), (9, 16), (10, 28), (12, 9)]


def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)

LOCAL_TZ = _e("LOCAL_TZ", "Africa/Algiers")
_TRE = re.compile(r"(?:(?P<d>\d{4}-\d{2}-\d{2}) )?(?P<h>\d{2}):(?P<m>\d{2}) UTC")


def _loc(m):
    try:
        d = m.group("d") or utcnow().strftime("%Y-%m-%d")
        t = dt.datetime.strptime(f"{d} {m.group('h')}:{m.group('m')}", "%Y-%m-%d %H:%M")
        t = t.replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo(LOCAL_TZ))
        return (t.strftime("%Y-%m-%d %H:%M") if m.group("d") else t.strftime("%H:%M")) + " 🇩🇿"
    except Exception:
        return m.group(0)


def to_local(msg):
    return _TRE.sub(_loc, msg)
# ---------------------------------------------------------------- تيليجرام
def tg(msg):
    msg = to_local(msg)
    print(msg)
    t, c = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (t and c):
        return
    try:
        requests.post(f"https://api.telegram.org/bot{t}/sendMessage",
                      json={"chat_id": c, "text": f"[LEVELS] {msg}"}, timeout=20)
    except Exception as ex:
        print("telegram error:", ex)


def tg_photo(path, caption=""):
    t, c = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (t and c):
        print("photo:", path)
        return
    try:
        with open(path, "rb") as f:
            requests.post(f"https://api.telegram.org/bot{t}/sendPhoto",
                          data={"chat_id": c, "caption": caption[:1000]},
                          files={"photo": f}, timeout=40)
    except Exception as ex:
        print("telegram photo error:", ex)


# ---------------------------------------------------------------- Capital.com
class Capital:
    def __init__(self):
        demo = str(_e("CAPITAL_ENV", "demo")) == "demo"
        host = "demo-api-capital.backend-capital.com" if demo else "api-capital.backend-capital.com"
        self.base = f"https://{host}/api/v1"
        self.h = {"X-CAP-API-KEY": os.environ["CAPITAL_API_KEY"], "Content-Type": "application/json"}
        ident = os.getenv("CAPITAL_EMAIL") or os.environ["CAPITAL_IDENTIFIER"]
        r = requests.post(self.base + "/session", headers=self.h, timeout=20,
                          json={"identifier": ident, "password": os.environ["CAPITAL_PASSWORD"],
                                "encryptedPassword": False})
        r.raise_for_status()
        self.h["CST"] = r.headers["CST"]
        self.h["X-SECURITY-TOKEN"] = r.headers["X-SECURITY-TOKEN"]

    def req(self, method, path, **kw):
        r = requests.request(method, self.base + path, headers=self.h, timeout=25, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code} {r.text[:200]}")
        return r.json() if r.text else {}


def parse_candles(js):
    out = []
    for p in js.get("prices", []):
        try:
            m = lambda k: (p[k]["bid"] + p[k]["ask"]) / 2
            out.append(dict(t=dt.datetime.fromisoformat(p["snapshotTimeUTC"]),
                            o=m("openPrice"), h=m("highPrice"), l=m("lowPrice"), c=m("closePrice")))
        except Exception:
            continue
    return out


def fetch_candles(cap, n=400, to=None, res="MINUTE_15"):
    q = f"/prices/{P['EPIC']}?resolution={res}&max={n}"
    if to:
        q += "&to=" + to.strftime("%Y-%m-%dT%H:%M:%S")
    return parse_candles(cap.req("GET", q))


def fetch_history(cap, pages, res="MINUTE_15"):
    allc, to = {}, None
    for _ in range(pages):
        ch = fetch_candles(cap, 1000, to, res)
        if not ch:
            break
        for x in ch:
            allc[x["t"]] = x
        to = min(x["t"] for x in ch) - dt.timedelta(seconds=1)
    return [allc[k] for k in sorted(allc)]


# ---------------------------------------------------------------- مؤشرات
def ema(v, n):
    out, k = [None] * len(v), 2 / (n + 1)
    if len(v) < n:
        return out
    e = sum(v[:n]) / n
    out[n - 1] = e
    for i in range(n, len(v)):
        e = v[i] * k + e * (1 - k)
        out[i] = e
    return out


def atr_series(c, n):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    tr = [c[0]["h"] - c[0]["l"]] + [
        max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]), abs(c[i]["l"] - c[i - 1]["c"]))
        for i in range(1, len(c))]
    a = sum(tr[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


# ---------------------------------------------------------------- الجلسات والمستويات
def market_closed(t):
    wd = t.weekday()
    return (wd == 4 and t.hour >= 22) or wd == 5 or (wd == 6 and t.hour < 22)


def session_window(name, day):
    tzname, (h1, m1), (h2, m2), _ = SESS[name]
    tz = ZoneInfo(tzname)

    def f(h, m):
        return dt.datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(
            dt.timezone.utc).replace(tzinfo=None)
    return f(h1, m1), f(h2, m2)


def active_sessions(now):
    out = []
    for name in SESS:
        a, b = session_window(name, now.date())
        if a <= now < b and now.weekday() < 5:
            out.append(name)
    return out


def sess_range(c, a, b):
    xs = [x for x in c if a <= x["t"] < b]
    if not xs:
        return None
    hi = max(xs, key=lambda x: x["h"])
    lo = min(xs, key=lambda x: x["l"])
    return dict(h=hi["h"], ht=hi["t"], l=lo["l"], lt=lo["t"], n=len(xs))


def trading_days(c):
    cnt = {}
    for x in c:
        cnt[x["t"].date()] = cnt.get(x["t"].date(), 0) + 1
    days = sorted(cnt)
    last = days[-1]
    full = [d for d in days[:-1] if cnt[d] >= 40]
    return (full[-1] if full else None), last


def collect_levels(c, now):
    prev, last = trading_days(c)
    out = []
    for tag, d in (("prev", prev), ("last", last)):
        if d is None:
            continue
        for name in SESS:
            a, b = session_window(name, d)
            if now < a:
                continue
            r = sess_range(c, a, b)
            if not r:
                continue
            done = now >= b
            for kind, price, tt in (("H", r["h"], r["ht"]), ("L", r["l"], r["lt"])):
                out.append(dict(name=name, kind=kind, price=price, t=tt, tag=tag, done=done, a=a, b=b))
    return out, prev, last


# ---------------------------------------------------------------- الاتجاه
def trend_of(c, fast, slow):
    cl = [x["c"] for x in c]
    ef, es = ema(cl, fast), ema(cl, slow)
    if ef[-1] is None or es[-1] is None:
        return 0
    if ef[-1] > es[-1] and cl[-1] > ef[-1]:
        return 1
    if ef[-1] < es[-1] and cl[-1] < ef[-1]:
        return -1
    return 0


def trend_text(s1, s4):
    nm = {1: "صاعد", -1: "هابط", 0: "محايد"}
    if s1 == s4 == 1:
        return "صاعد قوي (H1 وH4)", "UP"
    if s1 == s4 == -1:
        return "هابط قوي (H1 وH4)", "DOWN"
    return f"H4 {nm[s4]} | H1 {nm[s1]}", "MIXED"


# ---------------------------------------------------------------- الأخبار والفدرالي
def fomc_times():
    ny = ZoneInfo("America/New_York")
    return [dt.datetime(2026, m, d, 14, 0, tzinfo=ny).astimezone(dt.timezone.utc).replace(tzinfo=None)
            for m, d in FOMC_2026]


def _ar_title(t):
    for k, v in (("FOMC", "الفدرالي (FOMC)"), ("Federal Funds", "قرار الفائدة"), ("Non-Farm", "الوظائف NFP"),
                 ("CPI", "التضخم CPI"), ("PCE", "التضخم PCE"), ("Unemployment", "البطالة"),
                 ("PPI", "أسعار المنتجين PPI"), ("GDP", "الناتج GDP"), ("Retail Sales", "مبيعات التجزئة"),
                 ("Powell", "كلمة رئيس الفدرالي"), ("Fed Chair", "كلمة رئيس الفدرالي")):
        if k.lower() in t.lower():
            return f"{v} ({t})"
    return t


def econ_events():
    ev = []
    for name in ("thisweek", "nextweek"):
        try:
            js = requests.get(f"https://nfs.faireconomy.media/ff_calendar_{name}.json", timeout=15).json()
        except Exception as ex:
            print("calendar error:", name, ex)
            continue
        for e in js:
            try:
                if e.get("impact") == "High" and e.get("country") == "USD":
                    t = dt.datetime.fromisoformat(e["date"]).astimezone(dt.timezone.utc).replace(tzinfo=None)
                    ev.append((t, _ar_title(e.get("title", ""))))
            except Exception:
                continue
    return ev


def all_events(now, back_h=1, fwd_h=48):
    ev = econ_events()
    for T in fomc_times():
        if not any(abs((T - t).total_seconds()) <= 1800 for t, _ in ev):
            ev.append((T, "قرار الفدرالي (FOMC)"))
    lo, hi = now - dt.timedelta(hours=back_h), now + dt.timedelta(hours=fwd_h)
    return sorted((t, n) for t, n in ev if lo <= t <= hi)


def fed_stats(cap):
    """كيف تحرك الذهب بعد قرارات الفدرالي الماضية في 2026 (H1)."""
    now = utcnow()
    h1 = fetch_history(cap, 6, "HOUR")
    bt = {x["t"]: x for x in h1}
    H = dt.timedelta(hours=1)
    rows = []
    for T in fomc_times():
        if T > now - dt.timedelta(hours=5):
            continue
        need = [T - H, T, T + H, T + 2 * H, T + 3 * H]
        if not all(t in bt for t in need):
            continue
        p0 = bt[T - H]["c"]
        win = [bt[T + k * H] for k in range(4)]
        rng = max(x["h"] for x in win) - min(x["l"] for x in win)
        rows.append(dict(T=T, m1=bt[T]["c"] - p0, m4=bt[T + 3 * H]["c"] - p0, rng=rng))
    if not rows:
        return "لا توجد بيانات كافية عن قرارات الفدرالي السابقة."
    # نطاق 4 ساعات في الأيام العادية في الساعة نفسها
    fomc_days = {r["T"].date() for r in rows}
    base = []
    for t, x in bt.items():
        if t.hour == rows[0]["T"].hour or t.hour == (rows[0]["T"].hour + 1) % 24:
            if t.weekday() < 5 and t.date() not in fomc_days:
                w = [bt.get(t + k * H) for k in range(4)]
                if all(w):
                    base.append(max(y["h"] for y in w) - min(y["l"] for y in w))
    base_avg = sum(base) / len(base) if base else None
    up = sum(1 for r in rows if r["m4"] > 0)
    avg_abs = sum(abs(r["m4"]) for r in rows) / len(rows)
    avg_rng = sum(r["rng"] for r in rows) / len(rows)
    lines = [f"🏦 الذهب بعد قرارات الفدرالي 2026 (عدد {len(rows)}):"]
    for r in rows:
        lines.append(f"• {r['T']:%d-%m} | أول ساعة {r['m1']:+.1f}$ | بعد 4 ساعات {r['m4']:+.1f}$ | نطاق {r['rng']:.1f}$")
    lines.append(f"ارتفع بعد 4 ساعات في {up} من {len(rows)}، وهبط في {len(rows) - up}.")
    lines.append(f"متوسط الحركة المطلقة {avg_abs:.1f}$ | متوسط النطاق {avg_rng:.1f}$"
                 + (f" (×{avg_rng / base_avg:.1f} مقارنة بالأيام العادية في الوقت نفسه)" if base_avg else ""))
    lines.append("⚠️ العينة صغيرة جداً: الدرس الأوثق هو أن التقلب يرتفع، لا أن الاتجاه معروف مسبقاً.")
    return "\n".join(lines)


# ---------------------------------------------------------------- التحليل
def fmt_t(t):
      return t.replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo(LOCAL_TZ)).strftime("%H:%M")


def build_analysis(m15, h1, h4, now):
    cur = m15[-1]["c"]
    s1, s4 = trend_of(h1, 50, 200), trend_of(h4, 20, 50)
    ttxt, tkey = trend_text(s1, s4)
    levels, prev, last = collect_levels(m15, now)
    atr = atr_series(h1, 14)[-1] or 0.0
    act = active_sessions(now)
    ses = " + ".join(AR[n] for n in act) if act else "بين الجلسات / هدوء"

    lines = [f"📍 {now:%Y-%m-%d %H:%M} UTC | الجلسة: {ses}",
             f"السعر الحالي: {cur:.2f}", f"الاتجاه: {ttxt}"]

    def block(tag, title):
        rows = [l for l in levels if l["tag"] == tag]
        if not rows:
            return
        lines.append(title)
        for name in SESS:
            h = next((l for l in rows if l["name"] == name and l["kind"] == "H"), None)
            lo = next((l for l in rows if l["name"] == name and l["kind"] == "L"), None)
            if h and lo:
                st = "" if h["done"] else " (جارية)"
                lines.append(f"• {AR[name]}{st}: قمة {h['price']:.2f} ({fmt_t(h['t'])}) | قاع {lo['price']:.2f} ({fmt_t(lo['t'])})")
    block("last", f"قمم وقيعان الجلسات ({last}):")
    block("prev", f"اليوم السابق ({prev}):")

    ups = sorted([l for l in levels if l["price"] > cur], key=lambda l: l["price"])
    dns = sorted([l for l in levels if l["price"] < cur], key=lambda l: -l["price"])
    r = ups[0] if ups else None
    s = dns[0] if dns else None

    def lv(l):
        return f"{l['price']:.2f} ({AR[l['name']]} {'قمة' if l['kind'] == 'H' else 'قاع'}{' أمس' if l['tag'] == 'prev' else ''})"
    if r:
        lines.append(f"أقرب مقاومة: {lv(r)} | +{r['price'] - cur:.1f}$")
    if s:
        lines.append(f"أقرب دعم: {lv(s)} | -{cur - s['price']:.1f}$")

    # ميل عام من 3 عوامل (ليس توقعاً)
    f3 = 0
    if prev:
        pr = [x for x in m15 if x["t"].date() == prev]
        mid = (max(x["h"] for x in pr) + min(x["l"] for x in pr)) / 2
        f3 = 1 if cur > mid else -1
    score = s1 + s4 + f3
    bias = "ميل صاعد" if score >= 2 else "ميل هابط" if score <= -2 else "ميل متوازن"
    lines.append(f"{bias} ({score:+d} من ±3: H1 وH4 وموقع السعر من منتصف نطاق أمس)")

    ev = all_events(now, back_h=0, fwd_h=48)
    if ev:
        lines.append("📰 أخبار قوية (دولار) خلال 48 ساعة:")
        for t, n in ev[:6]:
            hrs = (t - now).total_seconds() / 3600
            lines.append(f"• {t:%a %H:%M} UTC (بعد {hrs:.1f}س) {n}")
    nxt = [T for T in fomc_times() if T > now]
    if nxt:
        d = (nxt[0] - now).total_seconds() / 86400
        lines.append(f"🏦 قرار الفدرالي القادم: {nxt[0]:%Y-%m-%d %H:%M} UTC (بعد {d:.1f} يوم)")

    lines.append("🎯 سيناريوهات (شروط لا تنبؤات):")
    if r:
        lines.append(f"• صعودي: إغلاق شمعة M15 فوق {r['price']:.2f} يؤكد الصعود.")
    if s:
        lines.append(f"• هبوطي: إغلاق شمعة M15 تحت {s['price']:.2f} يؤكد الهبوط.")
    if atr:
        lines.append(f"• الحركة المعتادة لساعة واحدة ≈ {atr:.1f}$. وقبل الأخبار القوية الأفضل انتظار إغلاق شمعتين بعد الخبر.")
    lines.append("⚠️ تحليل وصفي وليس توصية، ولا يضمن اتجاه السعر.")
    return "\n".join(lines), dict(levels=levels, trend=tkey, cur=cur, atr=atr, r=r, s=s)


# ---------------------------------------------------------------- الشارت
def make_chart(m15, info, now, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates

    cc = m15[-P["CHART_BARS"]:]
    t0, t1 = cc[0]["t"], cc[-1]["t"] + dt.timedelta(minutes=15)
    fig, ax = plt.subplots(figsize=(12, 7), dpi=110)
    lo_p, hi_p = min(x["l"] for x in cc), max(x["h"] for x in cc)
    pad = (hi_p - lo_p) * 0.06 + 1e-6
    ylo, yhi = lo_p - pad, hi_p + pad
    days = sorted({x["t"].date() for x in cc} | {(t1 - dt.timedelta(seconds=1)).date()})
    for d in days:
        for name in SESS:
            a, b = session_window(name, d)
            a2, b2 = max(a, t0), min(b, t1)
            if a2 < b2:
                ax.axvspan(a2, b2, color=SESS[name][3], alpha=0.10, lw=0)
                ax.text(a2, yhi, f" {name}", fontsize=8, va="top", color=SESS[name][3], fontweight="bold")
    w = 10 / 1440
    for x in cc:
        xn = mdates.date2num(x["t"]) + 7.5 / 1440
        col = "#1f9d55" if x["c"] >= x["o"] else "#d64545"
        ax.vlines(xn, x["l"], x["h"], color=col, lw=1)
        ax.bar(xn, max(abs(x["c"] - x["o"]), (yhi - ylo) * 0.0008), bottom=min(x["o"], x["c"]),
               width=w, color=col, lw=0)
    ax.xaxis_date()
    right = t1 + (t1 - t0) * 0.22
    labels = []
    for l in info["levels"]:
        col = SESS[l["name"]][3]
        a = max(l["a"], t0)
        solid = l["tag"] == "last"
        ax.hlines(l["price"], mdates.date2num(a), mdates.date2num(t1), colors=col,
                  linestyles="-" if solid else ":", lw=1.2 if solid else 0.9, alpha=0.95 if solid else 0.6)
        labels.append((l["price"], f"{'y-' if not solid else ''}{l['name']} {l['kind']} {l['price']:.1f}", col))
    labels.sort(key=lambda z: z[0])
    gap, ypos = (yhi - ylo) * 0.026, None
    for price, text, col in labels:
        yp = price if ypos is None or price >= ypos + gap else ypos + gap
        ypos = yp
        ax.text(mdates.date2num(t1) + 0.003, yp, text, fontsize=7.5, va="center", color=col)
    ax.axhline(info["cur"], color="black", lw=0.8, ls="--")
    ax.text(mdates.date2num(t0), info["cur"], f" {info['cur']:.2f}", fontsize=8, va="bottom")
    ax.set_xlim(mdates.date2num(t0), mdates.date2num(right))
    ax.set_ylim(ylo, yhi)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %H:%M"))
    fig.autofmt_xdate()
    ax.grid(alpha=0.15)
    ax.set_title(f"XAUUSD M15 | {now:%Y-%m-%d %H:%M} UTC | Trend H1/H4: {info['trend']}  (dotted = yesterday)")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def send_report(cap, m15, now, title, with_fed=False):
    h1 = fetch_candles(cap, 400, res="HOUR")
    h4 = fetch_candles(cap, 200, res="HOUR_4")
    text, info = build_analysis(m15, h1, h4, now)
    path = "/tmp/levels.png"
    try:
        make_chart(m15, info, now, path)
        tg_photo(path, f"{title} | {info['cur']:.2f} | {info['trend']}")
    except Exception as ex:
        print("chart error:", ex)
        traceback.print_exc()
    tg(f"{title}\n{text}")
    if with_fed:
        tg(fed_stats(cap))


# ---------------------------------------------------------------- التنبيهات
def check_breaks(cap, m15, now):
    levels, _, _ = collect_levels(m15, now)
    lv = [l for l in levels if l["done"] or l["tag"] == "prev"]
    if not lv:
        return
    c5 = parse_candles(cap.req("GET", f"/prices/{P['EPIC']}?resolution=MINUTE_5&max=6"))
    if c5 and c5[-1]["t"] + dt.timedelta(minutes=5) > now:
        c5 = c5[:-1]
    if len(c5) < 2 or (now - (c5[-1]["t"] + dt.timedelta(minutes=5))).total_seconds() > P["RUN_WINDOW"] * 60:
        return
    prev, cur = c5[-2]["c"], c5[-1]["c"]
    for l in lv:
        L = l["price"]
        if (prev - L) * (cur - L) < 0 and abs(cur - L) >= P["BREAK_BUF"]:
            what = f"{'قمة' if l['kind'] == 'H' else 'قاع'} {AR[l['name']]}{' (أمس)' if l['tag'] == 'prev' else ''}"
            tg(f"🔔 كسر {what} {L:.2f} {'صعوداً' if cur > prev else 'هبوطاً'} | السعر الآن {cur:.2f}")


def news_alerts(cap, m15, now):
    for t, title in all_events(now, back_h=1, fwd_h=1):
        mins = (t - now).total_seconds() / 60
        if 25 < mins <= 30:
            h1 = fetch_candles(cap, 400, res="HOUR")
            h4 = fetch_candles(cap, 200, res="HOUR_4")
            _, info = build_analysis(m15, h1, h4, now)
            r, s = info["r"], info["s"]
            tg(f"📰 بعد 30 دقيقة: {title} ({t:%H:%M} UTC)\n"
               f"السعر {info['cur']:.2f} | الاتجاه {info['trend']}\n"
               + (f"أقرب مقاومة {r['price']:.2f} | " if r else "") + (f"أقرب دعم {s['price']:.2f}\n" if s else "\n")
               + "تقلب مرتفع متوقع وسبريد أوسع. الأفضل الانتظار حتى إغلاق شمعتين بعد الخبر.")
        elif 10 < -mins <= 15:
            before = [x for x in m15 if x["t"] + dt.timedelta(minutes=15) <= t]
            if not before:
                continue
            p0, p1 = before[-1]["c"], m15[-1]["c"]
            levels, _, _ = collect_levels(m15, now)
            lo_, hi_ = min(p0, p1), max(p0, p1)
            crossed = [f"{AR[l['name']]} {'قمة' if l['kind'] == 'H' else 'قاع'} {l['price']:.1f}"
                       for l in levels if lo_ < l["price"] < hi_]
            send_report(cap, m15, now,
                        f"📰 بعد الخبر: {title}\nمنذ الخبر: {p1 - p0:+.1f}$ ({'صعود' if p1 > p0 else 'هبوط'})"
                        + (f" | عبر: {'، '.join(crossed)}" if crossed else " | لم يعبر مستويات الجلسات")
                        + "\n(وصف لما حدث، وليس تنبؤاً بما بعده)")


def run():
    now = utcnow()
    try:
        import bot_btc
        bot_btc.run(sys.modules[__name__], now)
    except Exception:
        traceback.print_exc()
    if market_closed(now):
        print("السوق مغلق")
        return
    cap = Capital()
    m15 = fetch_candles(cap, 1000)
    if len(m15) < 100:
        print("بيانات غير كافية")
        return
    for name in SESS:
        a, _ = session_window(name, now.date())
        if now.weekday() < 5 and 0 <= (now - a).total_seconds() < P["RUN_WINDOW"] * 60:
            try:
                send_report(cap, m15, now, f"🔔 افتتاح جلسة {AR[name]}")
            except Exception:
                traceback.print_exc()
    for fn in (news_alerts, check_breaks):
        try:
            fn(cap, m15, now)
        except Exception:
            traceback.print_exc()
    try:
        import bot_signals
        bot_signals.extra(cap, m15, now)
    except Exception:
        traceback.print_exc()
    try:
        import bot_smc
        bot_smc.signals(sys.modules[__name__], cap, m15, now)
    except Exception:
        traceback.print_exc()
def cmd_chart():
    cap = Capital()
    now = utcnow()
    m15 = fetch_candles(cap, 1000)
    soon = any(0 <= (T - now).total_seconds() <= 7 * 86400 for T in fomc_times())
    send_report(cap, m15, now, "📊 تحليل الآن", with_fed=soon)


# ---------------------------------------------------------------- اختبار استراتيجية الاتجاه (H1)
def build_h1(c):
    cl = [x["c"] for x in c]
    return dict(e50=ema(cl, 50), e200=ema(cl, 200), atr=atr_series(c, 14))


def stats(tr):
    if not tr:
        return dict(n=0, win=0, total=0, pf=0, dd=0, avg=0, aw=0, al=0)
    w = [x for x in tr if x > 0]
    ls = [x for x in tr if x <= 0]
    eq = peak = dd = 0
    for x in tr:
        eq += x; peak = max(peak, eq); dd = max(dd, peak - eq)
    return dict(n=len(tr), win=100 * len(w) / len(tr), total=sum(tr), avg=sum(tr) / len(tr),
                pf=(sum(w) / -sum(ls)) if ls and sum(ls) < 0 else 99, dd=dd,
                aw=sum(w) / len(w) if w else 0, al=sum(ls) / len(ls) if ls else 0)


def fmt(s):
    return (f"صفقات {s['n']} | ربح {s['win']:.0f}% | المجموع {s['total']:+.1f}R | "
            f"متوسط {s['avg']:+.2f}R | PF {s['pf']:.2f} | تراجع {s['dd']:.1f}R | "
            f"ربح/خسارة متوسطة {s['aw']:+.2f}/{s['al']:+.2f}R")


def trend_backtest(c, ind, lo=210, hi=None, don=20, sl_atr=2.0, tp_r=3.0, hold=48):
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
                ex = pos["sl"]              # الأسوأ أولاً
            elif tp_hit:
                ex = pos["tp"]
            elif pos["age"] >= hold:
                ex = b["c"]
            if ex is not None:
                trades.append(((ex - pos["e"]) * s - P["SPREAD"]) / pos["risk"])
                pos = None
        if pos is None:
            nxt = c[i + 1]
            if nxt["t"].weekday() >= 5 or not (7 <= nxt["t"].hour < 20):
                continue
            e50, e200, atr = ind["e50"][i], ind["e200"][i], ind["atr"][i]
            if e50 is None or e200 is None or atr is None:
                continue
            hh = max(x["h"] for x in c[i - don:i])
            ll = min(x["l"] for x in c[i - don:i])
            side = 0
            if e50 > e200 and b["c"] > e50 and b["c"] > hh:
                side = 1
            elif e50 < e200 and b["c"] < e50 and b["c"] < ll:
                side = -1
            if side:
                risk = sl_atr * atr
                e = nxt["o"]
                pos = dict(s=side, e=e, sl=e - side * risk, tp=e + side * tp_r * risk, risk=risk, age=0)
    return stats(trades)


def cmd_backtest():
    cap = Capital()
    c = fetch_history(cap, P["BT_PAGES"], "HOUR")
    ind = build_h1(c)
    k = int(len(c) * 0.7)
    tg(f"⏪ اختبار اتجاه H1 (كسر قمة/قاع 20 شمعة مع EMA50/200): {len(c)} شمعة "
       f"({c[0]['t']:%Y-%m-%d} → {c[-1]['t']:%Y-%m-%d})\n"
       f"الكل: {fmt(trend_backtest(c, ind))}\n"
       f"تدريب (70%): {fmt(trend_backtest(c, ind, 210, k))}\n"
       f"اختبار خارج العينة (30%): {fmt(trend_backtest(c, ind, k, None))}")


def cmd_grid():
    cap = Capital()
    c = fetch_history(cap, P["BT_PAGES"], "HOUR")
    ind = build_h1(c)
    k = int(len(c) * 0.7)
    res = []
    for don, sl, tp, hold in itertools.product([10, 20, 40], [1.5, 2.0, 3.0], [2.0, 3.0, 4.0], [24, 72]):
        s = trend_backtest(c, ind, 210, k, don, sl, tp, hold)
        if s["n"] >= 25 and s["pf"] > 1.0:
            res.append((s["total"], don, sl, tp, hold, s))
    res.sort(key=lambda x: -x[0])
    out = ["🧪 أفضل 5 إعدادات اتجاه H1 (تدريب ثم اختبار على بيانات لم تُستخدم في الاختيار):"]
    for _, don, sl, tp, hold, s in res[:5]:
        t = trend_backtest(c, ind, k, None, don, sl, tp, hold)
        out.append(f"DON={don} SL_ATR={sl} TP_R={tp} HOLD={hold}\n  تدريب: {fmt(s)}\n  اختبار: {fmt(t)}")
    tg("\n".join(out) if res else "لا توجد إعدادات رابحة بعدد صفقات كافٍ (25+) حتى في التدريب.")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "chart":
        cmd_chart()
    elif cmd == "fed":
        tg(fed_stats(Capital()))
    elif cmd == "backtest":
        cmd_backtest()
    elif cmd == "grid":
        cmd_grid()
    elif cmd == "btc":
        import bot_btc
        bot_btc.cmd_now(sys.modules[__name__])
    elif cmd == "btcbt":
        import bot_btc
        bot_btc.cmd_backtest(sys.modules[__name__])
    else:
        run()
