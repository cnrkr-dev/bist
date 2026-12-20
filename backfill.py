import os
import sys
import time
import re
import zipfile
import requests
import pandas as pd
from io import BytesIO, StringIO
from datetime import datetime, timedelta
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]

DROP_COLUMNS = [
    "instrument_name",
    "market_sub_segment",
    "market_segment",
    "market",
    "instrument_group",
    "instrument_type",
    "instrument_class",
    "trading_method",
    "market_maker",
    "gross_settlement",
    "corporate_action",
    "suspended",
]

def parse_tr_number(x):
    """15.78 -> 15.78, 15,78 -> 15.78, 1.578,25 -> 1578.25, boş -> 0"""
    if pd.isna(x):
        return 0
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().replace(" ", "")
    if s == "" or s == "-":
        return 0
    # Hem nokta hem virgül varsa: 1.578,25 = Türkçe format
    if "." in s and "," in s:
        s = s.replace(".", "").replace(",", ".")
    # Sadece virgül varsa: 15,78
    elif "," in s:
        s = s.replace(",", ".")
    # Sadece nokta varsa: 15.78 zaten doğru, dokunma
    try:
        return float(s)
    except:
        return 0

def clean_col(c):
    c = str(c).strip().lower()
    c = c.replace("(%)", "pct").replace("%", "pct")
    c = re.sub(r"[^a-z0-9]+", "_", c)
    return c.strip("_")

def fetch_one_day(d, supabase):
    tarih_str = d.strftime("%Y%m%d")
    yyyy = d.strftime("%Y")
    mm = d.strftime("%m")
    url = f"https://www.borsaistanbul.com/data/thb/{yyyy}/{mm}/thb{tarih_str}1.zip"
    print(f"Deniyor: {d} -> {url}", flush=True)

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        r = requests.get(url, headers=headers, timeout=60)
    except Exception as e:
        print(f" Hata: {e}")
        return 0
    if r.status_code != 200:
        print(f" Dosya yok, Status {r.status_code}")
        return 0

    try:
        with zipfile.ZipFile(BytesIO(r.content)) as z:
            csv_name = [n for n in z.namelist() if n.lower().endswith(".csv")][0]
            text = z.read(csv_name).decode("cp1254", errors="ignore")
    except Exception as e:
        print(f" Zip hatası: {e}")
        return 0

    df = pd.read_csv(StringIO(text), sep=";", header=1, dtype=str)
    df.columns = [clean_col(c) for c in df.columns]
    df["ticker"] = df["instrument_series_code"].astype(str).str.split(".").str[0]
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date.astype(str)
    df = df.dropna(subset=["instrument_series_code"])
    TEXT_COLUMNS = {"ticker", "instrument_series_code", "trade_date", "instrument_name"}
    for col in df.columns:
        if col not in TEXT_COLUMNS and col not in DROP_COLUMNS:
            sample = df[col].dropna().head(20).astype(str)
            if sample.str.match(r"^-?[\d\.,\s]+$").mean() > 0.8:
                df[col] = df[col].apply(parse_tr_number)
    df = df.fillna(0)
    df = df[df["instrument_group"] == "EQT"]
    if len(df) == 0:
        print(" EQT satır yok")
        return 0

    # 1. Hisse isimleri
    if "instrument_name" in df.columns:
        stocks_df = df[["ticker", "instrument_name"]].drop_duplicates(subset=["ticker"])
        stock_records = stocks_df.to_dict(orient="records")
        for i in range(0, len(stock_records), 500):
            supabase.table("bist_stocks").upsert(stock_records[i:i+500]).execute()

    # 2. Günlük veri
    df_daily = df.drop(columns=[c for c in DROP_COLUMNS if c in df.columns], errors="ignore")
    records = df_daily.to_dict(orient="records")
    for i in range(0, len(records), 500):
        supabase.table("bist_daily").upsert(records[i:i+500]).execute()
    print(f" OK - {len(records)} satır")
    return len(records)

if __name__ == "__main__":
    # Kullanım: python backfill.py 2024-01-01 2024-01-31
    if len(sys.argv) < 3:
        print("Kullanım: python backfill.py YYYY-MM-DD YYYY-MM-DD")
        sys.exit(1)

    start = datetime.strptime(sys.argv[1], "%Y-%m-%d").date()
    end = datetime.strptime(sys.argv[2], "%Y-%m-%d").date()

    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
    d = start
    total_days = 0
    total_rows = 0
    while d <= end:
        if d.weekday() >= 5:
            print(f"{d} hafta sonu, atlandı")
            d += timedelta(days=1)
            continue
        rows = fetch_one_day(d, supabase)
        total_days += 1
        total_rows += rows
        # Borsa İstanbul'u yormamak için kısa bekleme
        time.sleep(1)
        d += timedelta(days=1)

    print(f"BİTTİ - {total_days} iş günü, toplam {total_rows} satır")
