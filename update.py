"""가격(Yahoo Finance)과 거시 지표(FRED)를 받아 site/data.json 을 만듭니다."""
import io, json, math, shutil, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

# 관심 종목은 여기에 추가합니다. "Yahoo 티커": "표시 이름"
TICKERS = {"^GSPC": "S&P 500", "^IXIC": "나스닥", "SOXX": "SOXX"}
FRED = ["T10Y3M", "T10Y2Y", "BAMLH0A0HYM2", "NFCI", "SAHMREALTIME", "ICSA", "DFII10", "PCEPILFE"]


def prices(symbol):
    for attempt in range(3):
        try:
            h = yf.Ticker(symbol).history(period="3y", interval="1d", auto_adjust=False)
            s = h["Close"].dropna()
            if len(s) >= 250:
                s.index = pd.DatetimeIndex(s.index.date)
                now = datetime.now(ZoneInfo("America/New_York"))
                # 장중에는 당일의 현재가를 포함, 개장 전의 당일 값만 제외
                if s.index[-1].date() == now.date() and (now.hour, now.minute) < (9, 30):
                    s = s.iloc[:-1]
                return s
        except Exception as e:
            print(symbol, e, file=sys.stderr)
        time.sleep(5 * (attempt + 1))
    raise SystemExit(f"{symbol} 가격을 받지 못했습니다. 이전 게시본을 유지합니다.")


def live_time(s, now=None):
    """마지막 가격이 장중(미확정) 값이면 뉴욕 시각, 아니면 None"""
    now = now or datetime.now(ZoneInfo("America/New_York"))
    if s.index[-1].date() == now.date() and (9, 30) <= (now.hour, now.minute) < (16, 15):
        return now.strftime("%H:%M")
    return None


def fred(series):
    start = (datetime.now(timezone.utc) - timedelta(days=900)).date()
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
    for attempt in range(3):
        try:
            r = requests.get(url, timeout=30)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            s = pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").values,
                          index=pd.to_datetime(df.iloc[:, 0])).dropna()
            if len(s):
                return s
        except Exception as e:
            print(series, e, file=sys.stderr)
        time.sleep(5 * (attempt + 1))
    return None


def change(s, days):
    """최신값 - days일 전(또는 그 직전) 값"""
    if s is None:
        return None
    past = s[:s.index[-1] - pd.Timedelta(days=days)]
    return float(s.iloc[-1] - past.iloc[-1]) if len(past) else None


def macd(s):
    line = s.ewm(span=12, adjust=False).mean() - s.ewm(span=26, adjust=False).mean()
    signal = line.ewm(span=9, adjust=False).mean()
    return pd.DataFrame({"p": s, "m": line, "s": signal, "h": line - signal}).iloc[34:]


def state(df):
    a, b = df.h.iloc[-2], df.h.iloc[-1]
    if a <= 0 < b:
        return "▲ 골든크로스"
    if a >= 0 > b:
        return "▼ 데드크로스"
    side = "▲ 상승 우위" if b > 0 else "▼ 하락 우위"
    return side + (" · 확대" if abs(b) > abs(a) else " · 둔화")


def rows(df):
    return [[d.strftime("%Y-%m-%d")] + [round(float(v), 3) for v in r]
            for d, r in zip(df.index[-90:], df.values[-90:])]


def graph(lines, guide=None):
    """최근 1년 그래프. lines: [(이름, 시계열)], guide: (설명, 값)"""
    lines = [(n, s.dropna()) for n, s in lines if s is not None]
    if not lines:
        return None
    df = pd.concat([s for _, s in lines], axis=1, sort=True)
    df = df[df.index >= df.index[-1] - pd.Timedelta(days=365)].ffill().dropna()
    if len(df) < 2:
        return None
    return {"names": [n for n, _ in lines],
            "rows": [[f"{d:%Y-%m-%d}"] + [round(float(v), 3) for v in r] for d, r in zip(df.index, df.values)],
            "guide": None if guide is None or guide[1] is None else [guide[0], round(float(guide[1]), 3)]}


def level_before(s, days, add):
    """days일 전 값 + add (스프레드 경고선)"""
    if s is None:
        return None
    past = s[:s.index[-1] - pd.Timedelta(days=days)]
    return float(past.iloc[-1] + add) if len(past) else None


def yoy(p):
    """전년 같은 달 대비 %. 빠진 달이 있어도 날짜로 맞춤"""
    if p is None:
        return None
    prev = p.copy()
    prev.index = prev.index + pd.DateOffset(years=1)
    s = ((p / prev.reindex(p.index) - 1) * 100).dropna()
    return s if len(s) else None


def item(name, s, value, hit, note="", chart=None):
    """s: 판단에 쓴 시계열. 없으면 '자료 없음' 처리"""
    if s is None or value is None:
        return {"name": name, "value": "자료 없음", "hit": None, "note": "", "chart": chart}
    return {"name": name, "value": value, "hit": bool(hit),
            "note": f"{s.index[-1]:%Y-%m-%d} 기준 {note}".strip(), "chart": chart}


def verdict(items):
    score = sum(1 for i in items if i["hit"])
    missing = sum(1 for i in items if i["hit"] is None)
    if score >= 3:
        label = "경계"
    elif missing:
        label = "판단 보류 (자료 누락)"
    elif score == 2:
        label = "비중 점검"
    else:
        label = "점수 낮음"
    return {"score": score, "missing": missing, "label": label, "items": items}


def build(px, vix, f):
    spx = px["^GSPC"]
    s50, s200 = spx.rolling(50).mean(), spx.rolling(200).mean()
    ma50, ma200 = s50.iloc[-1], s200.iloc[-1]
    hy, curve = f["BAMLH0A0HYM2"], f["T10Y3M"]
    hy1w, hy3m = change(hy, 7), change(hy, 91)
    short = verdict([
        item("VIX ≥ 20", vix, f"{vix.iloc[-1]:.2f}", vix.iloc[-1] >= 20,
             chart=graph([("VIX", vix)], ("기준 20", 20))),
        item("S&P 500 < 50일선", spx, f"{spx.iloc[-1]:,.0f}", spx.iloc[-1] < ma50, f"· 50일선 {ma50:,.0f}",
             graph([("S&P 500", spx), ("50일선", s50)])),
        item("S&P 500 < 200일선", spx, f"{spx.iloc[-1]:,.0f}", spx.iloc[-1] < ma200, f"· 200일선 {ma200:,.0f}",
             graph([("S&P 500", spx), ("200일선", s200)])),
        item("하이일드 스프레드 1주 +0.25%p 이상", hy, None if hy1w is None else f"{hy1w:+.2f}%p",
             hy1w is not None and hy1w >= 0.25,
             chart=graph([("하이일드 스프레드(%)", hy)], ("1주 전 +0.25%p", level_before(hy, 7, 0.25)))),
    ])
    inverted = curve is not None and (curve[curve.index[-1] - pd.Timedelta(days=365):] < 0).any()
    nf, sahm = f["NFCI"], f["SAHMREALTIME"]
    curves = graph([("10년−3개월", curve), ("10년−2년", f["T10Y2Y"])], ("역전 기준 0", 0))
    long = verdict([
        item("10년−3개월 금리차: 현재 또는 1년 내 역전", curve,
             None if curve is None else f"{curve.iloc[-1]:+.2f}%p", inverted, chart=curves),
        item("하이일드 스프레드 3개월 +1%p 이상", hy, None if hy3m is None else f"{hy3m:+.2f}%p",
             hy3m is not None and hy3m >= 1.0,
             chart=graph([("하이일드 스프레드(%)", hy)], ("3개월 전 +1%p", level_before(hy, 91, 1.0)))),
        item("금융여건지수 NFCI > 0", nf, None if nf is None else f"{nf.iloc[-1]:.2f}",
             nf is not None and nf.iloc[-1] > 0, chart=graph([("NFCI", nf)], ("기준 0", 0))),
        item("Sahm Rule ≥ 0.5", sahm, None if sahm is None else f"{sahm.iloc[-1]:.2f}",
             sahm is not None and sahm.iloc[-1] >= 0.5, chart=graph([("Sahm Rule", sahm)], ("기준 0.5", 0.5))),
    ])

    assets = []
    for sym, name in TICKERS.items():
        s = px[sym]
        d = macd(s)
        w = macd(s.resample("W-FRI").last().dropna())
        assets.append({"name": name, "date": f"{s.index[-1]:%Y-%m-%d}", "close": round(float(s.iloc[-1]), 2),
                       "day": round(float(s.pct_change().iloc[-1] * 100), 2), "live": live_time(s) is not None,
                       "dstate": state(d), "wstate": state(w), "d": rows(d), "w": rows(w)})

    def hits(v):
        names = [i["name"] for i in v["items"] if i["hit"]]
        return "해당 항목: " + ", ".join(names) + "." if names else "해당된 위험 항목이 없습니다."

    advice = {"경계": "신규 진입은 보수적으로 보고 손절 기준을 점검할 구간입니다.",
              "비중 점검": "신규 진입 비중을 줄여서 볼 구간입니다.",
              "점수 낮음": "규칙상 뚜렷한 위험 신호는 적습니다.",
              "판단 보류 (자료 누락)": "빠진 자료가 있어 판단을 보류합니다."}
    for v in (short, long):
        v["comment"] = f"{advice[v['label']]} {hits(v)}"
    soxx = next(a for a in assets if a["name"] == "SOXX")
    short["comment"] += f" SOXX MACD는 일봉 {soxx['dstate']}, 주봉 {soxx['wstate']}입니다."

    refs = []
    def ref(name, s, text, chart=None):
        if s is not None:
            refs.append({"name": name, "value": text(s), "date": f"{s.index[-1]:%Y-%m-%d}",
                         "chart": chart or graph([(name, s)])})
    ref("10년−2년 금리차", f["T10Y2Y"], lambda s: f"{s.iloc[-1]:+.2f}%p", curves)
    ref("하이일드 스프레드", hy, lambda s: f"{s.iloc[-1]:.2f}%")
    ref("신규 실업수당 청구", f["ICSA"], lambda s: f"{s.iloc[-1]:,.0f}")
    ref("10년 실질금리", f["DFII10"], lambda s: f"{s.iloc[-1]:.2f}%")
    ref("근원 PCE (전년 대비)", yoy(f["PCEPILFE"]), lambda s: f"{s.iloc[-1]:.1f}%")

    return {"updated": datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M KST"),
            "live": live_time(px["^GSPC"]), "short": short, "long": long, "refs": refs, "assets": assets}


def main():
    px = {s: prices(s) for s in TICKERS}
    data = build(px, prices("^VIX"), {s: fred(s) for s in FRED})
    out = Path("site")
    out.mkdir(exist_ok=True)
    (out / "data.json").write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    shutil.copy("index.html", out / "index.html")
    print("완료:", data["updated"])


if __name__ == "__main__":
    main()
