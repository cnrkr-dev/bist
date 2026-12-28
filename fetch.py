import os
import re
import zipfile
import requests
import pandas as pd
import numpy as np
from io import BytesIO, StringIO
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
DATE_STR = os.environ.get("DATE", "").strip()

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
    "number_of_contracts_at_opening_session",
    "traded_value_at_opening_session",
    "traded_volume_at_opening_session",
]

# Sayıya çevrilecek sütunlar - isimden bulacağız, elle tek tek yazmaya gerek yok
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

def fetch_one_day(d):
    tarih_str = d.strftime("%Y%m%d")
    yyyy = d.strftime("%Y")
    mm = d.strftime("%m")
    url = f"https://www.borsaistanbul.com/data/thb/{yyyy}/{mm}/thb{tarih_str}1.zip"
    print(f"Deniyor: {d} -> {url}")

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    r = requests.get(url, headers=headers, timeout=60)
    if r.status_code != 200:
        print(f"  Dosya yok, Status {r.status_code}")
        return 0

    with zipfile.ZipFile(BytesIO(r.content)) as z:
        csv_name = [n for n in z.namelist() if n.lower().endswith(".csv")][0]
        text = z.read(csv_name).decode("cp1254", errors="ignore")

    # DİKKAT: decimal / thousands parametresi yok, string olarak okuyoruz
    df = pd.read_csv(StringIO(text), sep=";", header=1, dtype=str)
    df.columns = [clean_col(c) for c in df.columns]
    df["ticker"] = df["instrument_series_code"].astype(str).str.split(".").str[0]
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date.astype(str)
    df = df.dropna(subset=["instrument_series_code"])
    df = df[df["instrument_group"] == "EQT"]
    print(f"  EQT satır: {len(df)}")
    if len(df) == 0:
        return 0

    # Sayısal sütunları kendimiz çevir
    for col in df.columns:
        if col not in TEXT_COLUMNS and col not in DROP_COLUMNS:
            # Sadece sayı içeren sütunları çevir, metin olanları atla
            # Örnek: eğer sütun %90 sayıysa sayısaldır
            sample = df[col].dropna().head(20).astype(str)
            if sample.str.match(r"^-?[\d\.,\s]+$").mean() > 0.8:
                df[col] = df[col].apply(parse_tr_number)

    df = clean_frame(df)

    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

    if "instrument_name" in df.columns:
        stocks_df = df[["ticker", "instrument_name"]].drop_duplicates(subset=["ticker"])
        stock_records = stocks_df.to_dict(orient="records")
        for i in range(0, len(stock_records), 500):
            supabase.table("bist_stocks").upsert(stock_records[i:i+500]).execute()
        print(f"  bist_stocks: {len(stock_records)} hisse güncellendi")

    df_daily = df.drop(columns=[c for c in DROP_COLUMNS if c in df.columns], errors="ignore")
    records = df_daily.to_dict(orient="records")
    records = [{k: to_py(v) for k, v in rec.items()} for rec in records]
    print(f"  Örnek kontrol - ilk satır closing_price: {records[0].get('closing_price')}")
    for i in range(0, len(records), 500):
        supabase.table("bist_daily").upsert(records[i:i+500]).execute()
    print(f"  OK - {len(records)} satır yüklendi")
    return len(records)

if __name__ == "__main__":
    tz = ZoneInfo("Europe/Istanbul")
    if DATE_STR:
        target = datetime.strptime(DATE_STR, "%Y-%m-%d").date()
    else:
        target = datetime.now(tz).date()

    if target.weekday() >= 5:
        print(f"{target} hafta sonu, atlandı")
    else:
        total = fetch_one_day(target)
        if total == 0:
            yesterday = target - timedelta(days=1)
            print("Bugün bulunamadı, dün deneniyor...")
            fetch_one_day(yesterday)
