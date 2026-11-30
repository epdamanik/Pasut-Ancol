"""
Scraper TMA Patimban (AWS Maritim BMKG, lewat Kibana MMS) -> data/patimban/

Dijalankan oleh GitHub Actions (scraper-patimban.yml, dipicu GAS tiap 30 menit). Hanya memakai requests.

Keluaran:
  1) data/patimban/history_aws_patimban.csv
       Untuk dashboard. Kolom: waktu (WIB, "YYYY-MM-DD HH:MM"), nilai (m, datum sensor).
       Resolusi 10 menit (data lama bisa per jam). Tidak dipangkas bila KEEP_DAYS_DASHBOARD = None.
  2) data/patimban/arsip/patimban_obs_YYYY-MM.csv
       Arsip jangka panjang untuk melatih UTide. Kolom: station_id, time (UTC), waterlevel.
       TIDAK dipangkas.

Cara kerja:
  - Login basic ke Kibana (auto login ulang bila session ditolak).
  - Inkremental: lanjut dari data terakhir di CSV dikurangi LOOKBACK_HOURS, jadi data yang telat masuk
    atau direvisi MMS ikut ditimpa (kunci = timestamp observasi dari sensor, bukan waktu scraping).
  - Hanya water_sea_level dengan QC = 1 dan nilai dalam [VMIN, VMAX] yang disimpan.

Environment variable (GitHub Secrets): MMS_USER, MMS_PASS, MMS_STATION_ID
"""

import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

BASE = "https://mms.bmkg.go.id/seecharts"
INDEX = "mms-maws-ott"
TIME_FIELD = "MESSAGEDATE"
VALUE_FIELD = "water_sea_level"
QC_FIELD = "water_sea_level_QC"

STATION_ID = os.getenv("MMS_STATION_ID", "")
STATION_LABEL = "PATIMBAN"

VMIN, VMAX = -0.5, 2.5          # rentang nilai sah (m); HARUS sama dengan Station.valid "patimban" di app_pasut.py
BACKFILL_DAYS = 45              # run pertama (CSV belum ada): tarik sekian hari ke belakang
                                # (untuk latih UTide, naikkan dulu ke mis. 365 sebelum run pertama, lalu kembalikan)
LOOKBACK_HOURS = 3              # tiap run ambil ulang sekian jam terakhir (data telat / revisi)
KEEP_DAYS_DASHBOARD = None      # None = CSV dashboard tidak dipangkas (riwayat utuh); isi angka untuk membatasi
PAGE = 5000
MAX_DETIK = 150                 # batas total waktu tarik data; lewat ini dihentikan dengan pesan jelas
T_START = time.time()
WIB = timedelta(hours=7)

ROOT = Path(__file__).resolve().parent
DIR = ROOT / "data" / "patimban"
FILE_DASH = DIR / "history_aws_patimban.csv"
DIR_ARSIP = DIR / "arsip"


class MMSClient:
    def __init__(self, user: str, password: str):
        self.user, self.password = user, password
        self.s = None

        def login(self) -> None:
        s = requests.Session()
        s.headers.update({
            "kbn-xsrf": "true",
            "x-elastic-internal-origin": "Kibana",
            "elastic-api-version": "1",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
            "Origin": "https://mms.bmkg.go.id",
            "Referer": f"{BASE}/login",
        })
        print("   login MMS...", flush=True)
        t0 = time.time()
        r = s.post(f"{BASE}/internal/security/login", json={
            "providerType": "basic", "providerName": "basic",
            "currentURL": f"{BASE}/login?next=%2Fseecharts%2Fapp%2Fdashboards",
            "params": {"username": self.user, "password": self.password},
        }, timeout=(10, 30))
        print(f"   login selesai: HTTP {r.status_code} ({time.time() - t0:.1f} dtk)", flush=True)
        if r.status_code != 200:
            print("   headers:", dict(r.headers))
            print("   body:", r.text[:500])
            raise RuntimeError(f"Login MMS gagal: HTTP {r.status_code}")
        self.s = s

    def search(self, body: dict) -> dict:
        for attempt in (1, 2):
            if self.s is None:
                self.login()
            t0 = time.time()
            r = self.s.post(f"{BASE}/internal/search/es",
                            json={"params": {"index": INDEX, "body": body}}, timeout=(10, 45))
            print(f"   search: HTTP {r.status_code} ({time.time() - t0:.1f} dtk)", flush=True)
            j = None
            if r.status_code == 200:
                try:
                    j = r.json()
                except ValueError:      # mis. halaman login HTML
                    j = None
            if j and "rawResponse" in j:
                return j["rawResponse"]
            if attempt == 1:
                print(f"   session ditolak (HTTP {r.status_code}), login ulang...")
                self.s = None
                continue
            raise RuntimeError(f"Pencarian MMS gagal: HTTP {r.status_code}")


def iso(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_since(client: MMSClient, since: datetime) -> pd.DataFrame:
    """Semua dokumen Patimban dengan MESSAGEDATE >= since. Return DataFrame: time_utc, nilai, qc."""
    rows, cursor = [], iso(since)
    while True:
        body = {
            "size": PAGE,
            "sort": [{TIME_FIELD: "asc"}],
            "_source": [TIME_FIELD, VALUE_FIELD, QC_FIELD],
            "query": {"bool": {"filter": [
                {"match_phrase": {"station_id": STATION_ID}},
                {"range": {TIME_FIELD: {"gte": cursor}}},
            ]}},
        }
        hits = client.search(body)["hits"]["hits"]
        rows += [h["_source"] for h in hits]
        print(f"   halaman: {len(hits)} baris (total {len(rows)})", flush=True)
        if time.time() - T_START > MAX_DETIK:
            raise RuntimeError(f"Melebihi batas waktu {MAX_DETIK} detik, dihentikan.")
        if len(hits) < PAGE:
            break
        nxt = hits[-1]["_source"][TIME_FIELD]
        if nxt == cursor:               # pengaman: jangan loop tak berujung
            break
        cursor = nxt

    if not rows:
        return pd.DataFrame(columns=["time_utc", "nilai", "qc"])
    d = pd.json_normalize(rows)
    t = pd.to_datetime(d[TIME_FIELD], utc=True).dt.tz_localize(None)
    nilai = pd.to_numeric(d[VALUE_FIELD], errors="coerce") if VALUE_FIELD in d else pd.Series(float("nan"), index=d.index)
    qc = pd.to_numeric(d[QC_FIELD], errors="coerce") if QC_FIELD in d else pd.Series(float("nan"), index=d.index)
    out = pd.DataFrame({"time_utc": t, "nilai": nilai, "qc": qc})
    return out.drop_duplicates("time_utc", keep="last").sort_values("time_utc").reset_index(drop=True)


def atomic_write(path: Path, df: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp, index=False)
    os.replace(tmp, path)


def read_dash() -> pd.DataFrame:
    if not FILE_DASH.exists():
        return pd.DataFrame({"waktu": pd.Series(dtype="datetime64[ns]"), "nilai": pd.Series(dtype="float64")})
    d = pd.read_csv(FILE_DASH, usecols=[0, 1], names=["waktu", "nilai"], header=0)
    d["waktu"] = pd.to_datetime(d["waktu"], errors="coerce")
    d["nilai"] = pd.to_numeric(d["nilai"], errors="coerce")
    return d.dropna()


def update_dashboard(new: pd.DataFrame) -> None:
    add = pd.DataFrame({"waktu": new["time_utc"] + WIB, "nilai": new["nilai"]})
    d = pd.concat([read_dash(), add]).drop_duplicates("waktu", keep="last").sort_values("waktu")
    if KEEP_DAYS_DASHBOARD:
        d = d[d["waktu"] >= d["waktu"].max() - timedelta(days=KEEP_DAYS_DASHBOARD)]
    d = d.copy()
    d["waktu"] = d["waktu"].dt.strftime("%Y-%m-%d %H:%M")
    atomic_write(FILE_DASH, d)


def update_archive(new: pd.DataFrame) -> None:
    for ym, g in new.groupby(new["time_utc"].dt.strftime("%Y-%m")):
        path = DIR_ARSIP / f"patimban_obs_{ym}.csv"
        add = pd.DataFrame({"station_id": STATION_LABEL, "time": g["time_utc"], "waterlevel": g["nilai"]})
        if path.exists():
            old = pd.read_csv(path, parse_dates=["time"])
            add = pd.concat([old, add])
        add = add.drop_duplicates("time", keep="last").sort_values("time").copy()
        add["time"] = add["time"].dt.strftime("%Y-%m-%d %H:%M:%S")
        atomic_write(path, add)


def main() -> int:
    user, pwd = os.getenv("MMS_USER"), os.getenv("MMS_PASS")
    if not (user and pwd and STATION_ID):
        print("MMS_USER, MMS_PASS, dan MMS_STATION_ID harus diisi (GitHub Secrets).")
        return 1

    print("Mulai scraper Patimban...", flush=True)
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    d_lama = read_dash()
    if d_lama.empty:
        since = now_utc - timedelta(days=BACKFILL_DAYS)
        print(f"CSV belum ada/kosong: backfill {BACKFILL_DAYS} hari")
    else:
        since = d_lama["waktu"].max() - WIB - timedelta(hours=LOOKBACK_HOURS)

    try:
        df = fetch_since(MMSClient(user, pwd), since)
    except Exception as e:
        print(f"Gagal mengambil data Patimban: {e}")
        return 1

    n_raw = len(df)
    ok = df[(df["qc"] == 1) & df["nilai"].notna() & df["nilai"].between(VMIN, VMAX)]
    print(f"Diambil {n_raw} baris sejak {since:%Y-%m-%d %H:%M} UTC; lolos QC=1 dan rentang: {len(ok)}")
    if ok.empty:
        print("Tidak ada data valid baru. Skip.")
        if n_raw:   # diagnostik: kenapa semua baris terbuang?
            print("   Distribusi QC:", df["qc"].value_counts(dropna=False).to_dict())
            print("   Rentang nilai:", df["nilai"].min(), "s/d", df["nilai"].max())
        return 0

    update_dashboard(ok)
    update_archive(ok)
    last = ok["time_utc"].max()
    umur = (now_utc - last).total_seconds() / 60
    print(f"Tersimpan. Data terakhir {last + WIB:%Y-%m-%d %H:%M} WIB ({umur:.0f} menit lalu), nilai {ok.iloc[-1]['nilai']} m")
    return 0

if __name__ == "__main__":
    sys.exit(main())
