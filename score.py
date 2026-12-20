import os
import pandas as pd
import numpy as np
from datetime import datetime
from zoneinfo import ZoneInfo
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
DATE_STR = os.environ.get("DATE", "").strip()

def get_all_daily(supabase):
    all_rows = []
    start = 0
    step = 1000
    while True:
        res = supabase.table("bist_daily").select("trade_date,ticker,closing_price,total_traded_volume").range(start, start + step - 1).order("trade_date").execute()
        rows = res.data
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < step:
            break
        start += step
    print(f"Toplam çekildi: {len(all_rows)}")
    return pd.DataFrame(all_rows)

def calc_rsi(series, period=14):
    delta = series.diff()
    gain = delta.where(delta > 0, 0).rolling(period).mean()
    loss = -delta.where(delta < 0, 0).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))

def main():
    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
    tz = ZoneInfo("Europe/Istanbul")
    if DATE_STR:
        target_date = datetime.strptime(DATE_STR, "%Y-%m-%d").date()
    else:
        target_date = datetime.now(tz).date()

    df = get_all_daily(supabase)
    if df.empty:
        print("Veri yok")
        return

    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df = df.sort_values(["ticker", "trade_date"])
    df["closing_price"] = pd.to_numeric(df["closing_price"], errors="coerce")
    df["total_traded_volume"] = pd.to_numeric(df["total_traded_volume"], errors="coerce").fillna(0)
    df = df.dropna(subset=["closing_price"])

    results = []
    for ticker, g in df.groupby("ticker"):
        if len(g) < 20:
            continue
        g = g.copy()
        if target_date:
            g_target = g[g["trade_date"].dt.date <= target_date]
            if not g_target.empty:
                g = g_target
            else:
                continue

        g["ma_50"] = g["closing_price"].rolling(50, min_periods=10).mean()
        g["ma_200"] = g["closing_price"].rolling(200, min_periods=10).mean()
        g["rsi_14"] = calc_rsi(g["closing_price"])
        g["vol_ma50"] = g["total_traded_volume"].rolling(50, min_periods=10).mean()
        g["vol_ma10"] = g["total_traded_volume"].rolling(10, min_periods=5).mean()
        g["high_52w"] = g["closing_price"].rolling(252, min_periods=10).max()

        last = g.iloc[-1]
        close = last["closing_price"]
        if pd.isna(close) or close == 0:
            continue

        def ret(days):
            past = g.tail(days + 1)
            if len(past) < 2:
                return None
            old = past.iloc[0]["closing_price"]
            return (close / old - 1) * 100 if old else None

        ret_1m = ret(21)
        ret_3m = ret(63)
        ret_6m = ret(126)
        ret_12m = ret(252)

        ma50 = last["ma_50"]
        ma200 = last["ma_200"]
        rsi = last["rsi_14"]
        vol_ratio = (last["vol_ma10"] / last["vol_ma50"]) if last["vol_ma50"] and last["vol_ma50"] > 0 else 1
        high52 = last["high_52w"]
        dist_high = ((close / high52 - 1) * 100) if high52 and high52 > 0 else None

        # --- SKOR 0-100 ---
        score = 50
        if not pd.isna(ma50):
            score += 10 if close > ma50 else -10
        if not pd.isna(ma200) and len(g) >= 150:
            score += 10 if close > ma200 else -10
        if ret_3m is not None:
            score += min(max(ret_3m, -20), 20) * 0.5
        if ret_1m is not None:
            score += min(max(ret_1m, -15), 15) * 0.4
        if not pd.isna(rsi):
            if 55 <= rsi <= 70:
                score += 5
            elif rsi > 75:
                score -= 5
            elif rsi < 30:
                score -= 3
        if vol_ratio > 1.5:
            score += 5
        elif vol_ratio > 1.2:
            score += 3

        score = max(0, min(100, round(score, 1)))

        results.append({
            "trade_date": str(last["trade_date"].date()),
            "ticker": ticker,
            "close_price": float(close),
            "ret_1m": round(float(ret_1m), 2) if ret_1m is not None else None,
            "ret_3m": round(float(ret_3m), 2) if ret_3m is not None else None,
            "ret_6m": round(float(ret_6m), 2) if ret_6m is not None else None,
            "ret_12m": round(float(ret_12m), 2) if ret_12m is not None else None,
            "ma_50": round(float(ma50), 2) if not pd.isna(ma50) else None,
            "ma_200": round(float(ma200), 2) if not pd.isna(ma200) and len(g) >= 150 else None,
            "above_ma50": bool(close > ma50) if not pd.isna(ma50) else False,
            "above_ma200": bool(close > ma200) if not pd.isna(ma200) and len(g) >= 150 else False,
            "rsi_14": round(float(rsi), 1) if not pd.isna(rsi) else None,
            "volume_ratio": round(float(vol_ratio), 2),
            "dist_from_high_52w": round(float(dist_high), 2) if dist_high is not None else None,
            "score": score,
        })

    if not results:
        print("Skor üretilemedi")
        return

    for i in range(0, len(results), 500):
        supabase.table("bist_scores").upsert(results[i:i+500]).execute()
    print(f"OK - {len(results)} hisse skorlandı, tarih: {results[0]['trade_date']}")

if __name__ == "__main__":
    main()
