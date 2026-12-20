import os
import re
import zipfile
import requests
import pandas as pd
from io import BytesIO, StringIO
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]

# Manuel çalıştırırsan tarih verebilirsin, yoksa bugünü alır
# GitHub Actions'ta DATE env'i boşsa bugünü kullan
DATE_STR = os.environ.get("DATE", "").strip()

def clean_col(c):
    c = str(c).strip().lower()
    c = c.replace("(%)", "pct").replace("%", "pct")
    c = re.sub(r"[^a-z0-9]+", "_", c)
    return c.strip("_")

def fetch_one_day(d):
    tarih_str = d.strftime("%Y%m%d")
    yyyy = d.strftime("%Y")
    mm = d.strftime("%m")
    url = f"https://www.borsaistanbul.com/data/thb/{yyyy}/{mm}/thb{tarih_str}1.zip"
    print(f"Deniyor: {d.date()} -> {url}")

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    r = requests.get(url, headers=headers, timeout=60)
    if r.status_code != 200:
        print(f"  Dosya yok, Status {r.status_code}")
        return 0

    with zipfile.ZipFile(BytesIO(r.content)) as z:
        csv_name = [n for n in z.namelist() if n.lower().endswith(".csv")][0]
        text = z.read(csv_name).decode("cp1254", errors="ignore")

    df = pd.read_csv(StringIO(text), sep=";", decimal=",", thousands=".", header=1)
    df.columns = [clean_col(c) for c in df.columns]
    df["ticker"] = df["instrument_series_code"].astype(str).str.split(".").str[0]
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date.astype(str)
    df = df.dropna(subset=["instrument_series_code"])
    df = df.fillna(0)
    df = df[df["instrument_group"] == "EQT"]
    print(f"  EQT satır: {len(df)}")

    if len(df) == 0:
        return 0

    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
    records = df.to_dict(orient="records")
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

    # Hafta sonuysa hiç deneme
    if target.weekday() >= 5:
        print(f"{target} hafta sonu, atlandı")
    else:
        total = fetch_one_day(target)
        # Bugünkü dosya henüz yayınlanmadıysa, dünü dene
        if total == 0:
            yesterday = target - timedelta(days=1)
            print("Bugün bulunamadı, dün deneniyor...")
            fetch_one_day(yesterday)
