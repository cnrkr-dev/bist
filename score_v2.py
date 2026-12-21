"""
BIST Skor v2
- Momentum %30 + Trend (MA) %20 + VWAP %20 + Hacim %15 + RSI %15 = 100
- VWAP: (High+Low+Close)/3 * Volume / Volume - 20 günlük
- Hacim: Bugünkü hacim / 20 günlük ort. hacim
"""
import os
import math
import pandas as pd
import numpy as np
from supabase import create_client

SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

# ---------- Yardımcılar ----------
def find_col(df, candidates):
    for c in candidates:
        if c in df.columns:
            return c
    return None

def rsi(series, period=14):
    delta = series.diff()
    gain = delta.where(delta > 0, 0)
    loss = -delta.where(delta < 0, 0)
    avg_gain = gain.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))

def clamp(x, lo, hi):
    return max(lo, min(hi, x))

def calc_scores_for_ticker(df):
    """Bir hisse için tüm tarihlerin skorunu hesapla, DataFrame döndür"""
    df = df.sort_values("trade_date").copy().reset_index(drop=True)

    # Sütun isimlerini esnek bul - bist_daily'de isimler farklı olabilir
    col_high = find_col(df, ["high_price", "highest_price", "high", "en_yuksek"])
    col_low = find_col(df, ["low_price", "lowest_price", "low", "en_dusuk"])
    col_close = find_col(df, ["closing_price", "close", "kapanis"])
    col_vol = find_col(df, ["total_traded_volume", "volume", "hacim", "total_volume"])
    col_date = find_col(df, ["trade_date", "date", "tarih"])
    col_ticker = find_col(df, ["ticker", "kod"])

    if col_close is None or col_vol is None:
        return pd.DataFrame()

    close = df[col_close].astype(float)
    vol = df[col_vol].astype(float).fillna(0)

    # High/Low yoksa Close'u kullan - VWAP yine de çalışır
    high = df[col_high].astype(float) if col_high else close
    low = df[col_low].astype(float) if col_low else close

    # --- Göstergeler ---
    df["ma20"] = close.rolling(20).mean()
    df["ma50"] = close.rolling(50).mean()
    df["ma200"] = close.rolling(200).mean()

    # RSI
    df["rsi_14"] = rsi(close, 14)

    # Getiriler
    df["ret_1d"] = close.pct_change(1) * 100
    df["ret_1m"] = close.pct_change(21) * 100   # ~21 iş günü = 1 ay
    df["ret_3m"] = close.pct_change(63) * 100
    df["ret_12m"] = close.pct_change(252) * 100

    # --- VWAP (20 günlük) ---
    typical = (high + low + close) / 3
    tp_vol = typical * vol
    df["vwap"] = tp_vol.rolling(20).sum() / vol.rolling(20).sum().replace(0, np.nan)
    df["vwap_dist_pct"] = (close - df["vwap"]) / df["vwap"] * 100

    # --- Hacim ---
    df["vol_avg20"] = vol.rolling(20).mean()
    df["vol_ratio"] = vol / df["vol_avg20"].replace(0, np.nan)

    # Volatilite (ceza için)
    df["volatility"] = df["ret_1d"].rolling(20).std()

    results = []

    for i, row in df.iterrows():
        price = float(row[col_close]) if not pd.isna(row[col_close]) else 0
        if price == 0:
            continue

        # Yeterli veri yoksa ilk 20 günü atla
        if i < 20:
            continue

        # ============ 1. MOMENTUM - max 30 puan ============
        momentum = 0
        r1m = row["ret_1m"] if not pd.isna(row["ret_1m"]) else 0
        r3m = row["ret_3m"] if not pd.isna(row["ret_3m"]) else 0
        r12m = row["ret_12m"] if not pd.isna(row["ret_12m"]) else 0

        # 1A: -%20 -> -10, +%20 -> +10
        momentum += clamp(r1m / 20 * 10, -10, 10)
        # 3A: -%40 -> -10, +%40 -> +10
        momentum += clamp(r3m / 40 * 10, -10, 10)
        # 12A: -%60 -> -10, +%60 -> +10
        momentum += clamp(r12m / 60 * 10, -10, 10)
        # 30 üzerinden normalize et, 0-30 arasına çek
        momentum_score = clamp(momentum + 15, 0, 30)  # +15 orta nokta

        # ============ 2. TREND (MA) - max 20 puan ============
        trend_score = 0
        ma20 = row["ma20"] if not pd.isna(row["ma20"]) else price
        ma50 = row["ma50"] if not pd.isna(row["ma50"]) else price
        ma200 = row["ma200"] if not pd.isna(row["ma200"]) else price

        if price > ma20:
            trend_score += 7
        else:
            trend_score -= 3
        if price > ma50:
            trend_score += 7
        else:
            trend_score -= 3
        if ma20 > ma50:
            trend_score += 3
        if not pd.isna(row["ma200"]):
            if price > ma200:
                trend_score += 3
            else:
                trend_score -= 2
        trend_score = clamp(trend_score + 5, 0, 20)  # 0-20

        # ============ 3. VWAP - max 20 puan ============
        vwap = row["vwap"] if not pd.isna(row["vwap"]) else price
        vwap_dist = row["vwap_dist_pct"] if not pd.isna(row["vwap_dist_pct"]) else 0

        if price > vwap:
            # +%2 üstü = tam 20 puan, +%0 = 10 puan
            vwap_score = clamp(10 + (vwap_dist / 2 * 10), 10, 20)
        else:
            # -%2 altı = 0 puan, -%0 = 10 puan
            vwap_score = clamp(10 + (vwap_dist / 2 * 10), 0, 10)
        # VWAP trendi: VWAP yukarı mı gidiyor?
        if i > 0:
            prev_vwap = df.iloc[i-1]["vwap"]
            if not pd.isna(prev_vwap) and vwap > prev_vwap:
                vwap_score = clamp(vwap_score + 1, 0, 20)

        # ============ 4. HACİM - max 15 puan ============
        vol_ratio = row["vol_ratio"] if not pd.isna(row["vol_ratio"]) else 1.0
        ret_1d = row["ret_1d"] if not pd.isna(row["ret_1d"]) else 0
        volume_score = 7.5  # nötr başlangıç

        if ret_1d > 0:  # Yükseliş günü
            if vol_ratio >= 2.0:
                volume_score = 15  # Hacimli yükseliş - çok güçlü
            elif vol_ratio >= 1.5:
                volume_score = 13
            elif vol_ratio >= 1.2:
                volume_score = 11
            elif vol_ratio >= 0.8:
                volume_score = 8
            else:
                volume_score = 4  # Hacimsiz yükseliş - zayıf
        elif ret_1d < 0:  # Düşüş günü
            if vol_ratio >= 2.0:
                volume_score = 0  # Hacimli düşüş - çok kötü
            elif vol_ratio >= 1.5:
                volume_score = 2
            elif vol_ratio >= 1.2:
                volume_score = 4
            elif vol_ratio >= 0.8:
                volume_score = 7
            else:
                volume_score = 9  # Hacimsiz düşüş - panik yok
        else:
            volume_score = 7.5

        # Hacim trendi: son 5 gün hacim artıyor mu?
        if i >= 5:
            recent_vol = vol.iloc[i-5:i+1].mean()
            prev_vol = vol.iloc[i-10:i-5].mean() if i >= 10 else recent_vol
            if prev_vol > 0 and recent_vol > prev_vol * 1.2:
                volume_score = clamp(volume_score + 1, 0, 15)

        # ============ 5. RSI - max 15 puan ============
        rsi_val = row["rsi_14"] if not pd.isna(row["rsi_14"]) else 50
        if 45 <= rsi_val <= 65:
            rsi_score = 15  # İdeal bölge
        elif 35 <= rsi_val < 45:
            rsi_score = 12
        elif 65 < rsi_val <= 70:
            rsi_score = 10
        elif 30 <= rsi_val < 35:
            rsi_score = 8  # Aşırı satım - tepki gelebilir
        elif 70 < rsi_val <= 80:
            rsi_score = 5  # Aşırı alım - dikkat
        elif rsi_val < 30:
            rsi_score = 6
        else:  # >80
            rsi_score = 2

        # ============ TOPLAM ============
        total = momentum_score + trend_score + vwap_score + volume_score + rsi_score
        total = clamp(total, 0, 100)

        # Volatilite cezası - çok oynaksa 5 puan kır
        vola = row["volatility"] if not pd.isna(row["volatility"]) else 0
        if vola > 5:
            total = clamp(total - 5, 0, 100)

        results.append({
            "ticker": str(row[col_ticker]),
            "trade_date": str(row[col_date])[:10],
            "price": round(float(price), 4),
            "score": round(float(total), 2),
            "momentum_score": round(float(momentum_score), 2),
            "trend_score": round(float(trend_score), 2),
            "vwap_score": round(float(vwap_score), 2),
            "volume_score": round(float(volume_score), 2),
            "rsi_score": round(float(rsi_score), 2),
            "vwap": round(float(vwap), 4) if not pd.isna(vwap) else None,
            "vwap_dist_pct": round(float(vwap_dist), 2) if not pd.isna(vwap_dist) else None,
            "vol_ratio": round(float(vol_ratio), 2) if not pd.isna(vol_ratio) else None,
            "vol_avg20": round(float(row["vol_avg20"]), 2) if not pd.isna(row["vol_avg20"]) else None,
            "ma20": round(float(ma20), 4) if not pd.isna(ma20) else None,
            "ma50": round(float(ma50), 4) if not pd.isna(ma50) else None,
            "ma200": round(float(ma200), 4) if not pd.isna(ma200) else None,
            "rsi_14": round(float(rsi_val), 2),
            "ret_1d": round(float(ret_1d), 2),
            "ret_1m": round(float(r1m), 2),
            "ret_3m": round(float(r3m), 2),
            "ret_12m": round(float(r12m), 2) if not pd.isna(r12m) else None,
        })

    return pd.DataFrame(results)

def main():
    print("Skor v2 başlıyor...")
    # Tüm bist_daily verisini çek - sayfalı çek, limit aşılmasın
    all_rows = []
    page = 0
    while True:
        res = supabase.table("bist_daily").select("*").order("trade_date", desc=False).range(page*1000, (page+1)*1000-1).execute()
        if not res.data:
            break
        all_rows.extend(res.data)
        print(f"Çekildi: {len(all_rows)} satır...")
        if len(res.data) < 1000:
            break
        page += 1

    df_all = pd.DataFrame(all_rows)
    print(f"Toplam: {len(df_all)} satır, {df_all['ticker'].nunique()} hisse")

    all_scores = []
    for ticker, g in df_all.groupby("ticker"):
        s = calc_scores_for_ticker(g)
        if not s.empty:
            all_scores.append(s)
        print(f"{ticker}: {len(s)} gün skorlandı")

    if not all_scores:
        print("Skor üretilemedi!")
        return

    df_scores = pd.concat(all_scores, ignore_index=True)
    print(f"Toplam skor satırı: {len(df_scores)}")

    # Temizle - NaN -> None
    df_scores = df_scores.replace({np.nan: None, float("inf"): None, float("-inf"): None})
    records = df_scores.to_dict(orient="records")

    # Toplu upsert - 500'erli
    BATCH = 500
    for i in range(0, len(records), BATCH):
        batch = records[i:i+BATCH]
        try:
            supabase.table("bist_scores").upsert(batch, on_conflict="ticker,trade_date").execute()
            print(f"Yüklendi {i+len(batch)}/{len(records)}")
        except Exception as e:
            print(f"Toplu hata: {e}, tek tek deneniyor...")
            for r in batch:
                try:
                    supabase.table("bist_scores").upsert(r, on_conflict="ticker,trade_date").execute()
                except Exception as e2:
                    print(f"Atlandı {r['ticker']} {r['trade_date']}: {e2}")

    print("✅ Skor v2 tamam!")

if __name__ == "__main__":
    main()
