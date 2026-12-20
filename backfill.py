import os
import sys
import time
import re
import zipfile
import requests
import pandas as pd
import numpy as np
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

TEXT_COLUMNS = {"ticker", "instrument_series_code", "trade_date", "instrument_name"}

def clean_col(c):
    c = str(c).strip().lower()
    c = c.replace("(%)", "pct").replace("%", "pct")
    c = re.sub(r"[^a-z0-9]+", "_", c)
    return c.strip("_")

def parse_tr_number(x):
    if pd.isna(x):
        return np.nan
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().replace(" ", "")
    if s == "" or s == "-":
        return np.nan
    if "." in s and "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except:
        return np.nan

def clean_frame(df):
    # Sayısal sütunları bul ve tamamen sayıya çevir, bozuksa 0 yap
    for col in list(df.columns):
        if col in TEXT_COLUMNS or col in DROP_COLUMNS:
            continue
        sample = df[col].dropna().head(30).astype(str)
        if len(sample) == 0:
            continue
        is_numeric = sample.str.match(r"^-?[\d\.,\s]+$").mean() > 0.8
        if is_numeric:
            df[col] = df[col].apply(parse_tr_number)
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        else:
            # Metin sütunuysa boşları boş string yap
            df[col] = df[col].fillna("")
    return df

def safe_upsert(supabase, table, records):
    # Önce toplu dene, hata verirse tek tek dene, bozuk kaydı atla
    try:
        for i in range(0, len(records), 500):
            supabase.table(table).upsert(records[i:i+500]).execute()
        return len(records)
    except Exception as e:
        print(f"  Toplu upsert hatası {table}: {e}, tek tek deneniyor...")
        ok = 0
        for rec in records:
            try:
                supabase.table(table).upsert(rec).execute()
                ok += 1
            except Exception as e2:
                print(f"  Atlanan bozuk kayıt {rec.get('ticker')} {rec.get('trade_date')}: {e2}")
                continue
        return ok

def to_py(v):
    if pd.isna(v):
        return 0
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        v = float(v)
        # 1.0, 0.0 gibi tam sayıysa int gönder, integer sütun patlamasın
        # Fiyat sütunu için de sorun değil, 7.0 -> 7 olarak numeric'e yazılır
        if v.is_integer():
            return int(v)
        return v
    if isinstance(v, float):
        if v.is_integer():
            return int(v)
    return v

def fetch_one_day(d, supabase):
    tarih_str = d.strftime("%Y%m%d")
    yyyy = d.strftime("%Y")
    mm = d.strftime("%m")
    url = f"https://www.borsaistanbul.com/data/thb/{yyyy}/{mm}/thb{tarih_str}1.zip"
    print(f"Deniyor: {d} -> {url}", flush=True)
    try:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        r = requests.get(url, headers=headers, timeout=60)
        if r.status_code != 200:
            print(f"  Dosya yok, Status {r.status_code}")
            return 0
        with zipfile.ZipFile(BytesIO(r.content)) as z:
            csv_name = [n for n in z.namelist() if n.lower().endswith(".csv")][0]
            text = z.read(csv_name).decode("cp1254", errors="ignore")

        df = pd.read_csv(StringIO(text), sep=";", header=1, dtype=str)
        df.columns = [clean_col(c) for c in df.columns]
        df["ticker"] = df["instrument_series_code"].astype(str).str.split(".").str[0]
        df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date.astype(str)
        df = df.dropna(subset=["instrument_series_code"])
        df = df[df["instrument_group"] == "EQT"]
        if len(df) == 0:
            print("  EQT satır yok")
            return 0

        df = clean_frame(df)

        if "instrument_name" in df.columns:
            stocks_df = df[["ticker", "instrument_name"]].drop_duplicates(subset=["ticker"])
            stock_records = stocks_df.to_dict(orient="records")
            safe_upsert(supabase, "bist_stocks", stock_records)

        df_daily = df.drop(columns=[c for c in DROP_COLUMNS if c in df.columns], errors="ignore")
        # numpy -> python dönüşümü, NaN -> 0
        records = df_daily.to_dict(orient="records")
        records = [{k: to_py(v) for k, v in rec.items()} for rec in records]
        print(f"  Örnek kontrol - ilk satır closing_price: {records[0].get('closing_price')} tip: {type(records[0].get('closing_price'))}")
        ok = safe_upsert(supabase, "bist_daily", records)
        print(f"  OK - {ok} satır")
        return ok
    except Exception as e:
        print(f"  {d} için hata, atlanıyor: {e}")
        return 0

if __name__ == "__main__":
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
        try:
            rows = fetch_one_day(d, supabase)
        except Exception as e:
            print(f"{d} genel hata, devam ediliyor: {e}")
            rows = 0
        total_days += 1
        total_rows += rows
        time.sleep(1)
        d += timedelta(days=1)
    print(f"BİTTİ - {total_days} iş günü, toplam {total_rows} satır")
