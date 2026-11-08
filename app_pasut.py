"""
Dashboard Monitoring Tinggi Muka Air (TMA) Real-Time - BMKG Maritim.

Stasiun: Tanjung Priok (prediksi harmonik + AWS BMKG + Pintu Air Pasar Ikan)
         Cirebon       (prediksi harmonik + telemetri PUSHIDROSAL)

Tampilan "Control Room" (gelap). Seluruh fitur versi sebelumnya dipertahankan:
status AWAS/WASPADA + audio, ringkasan harian, KPI + tren, grafik interaktif,
evaluasi akurasi bulanan (RMSE, MAE, %Akurasi), unduhan CSV, refresh manual.

Menambah stasiun baru = tambah satu entri `Station(...)` di STATIONS.
"""

from __future__ import annotations

import base64
import csv
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytz
import streamlit as st
from streamlit_autorefresh import st_autorefresh

# =========================================================================
# 1. KONFIGURASI GLOBAL
# =========================================================================
PAGE_TITLE = "Monitoring TMA BMKG"
PAGE_ICON = "🌊"
TIMEZONE = "Asia/Jakarta"
AUTO_REFRESH_INTERVAL_MIN = 15

FILE_LOGO = "logo-bmkg-transparan.png"
FILE_AUDIO_AWAS = "AWAS ROB.mp3"
FILE_AUDIO_WASPADA = "waspada ROB.mp3"

TREN_NAIK_TURUN_TOLERANSI = 0.05
TREN_JAM_KEDEPAN = 3
FORECAST_WINDOW_HOURS = 24

# Kolom yang dikenali pada berkas prediksi (sama seperti versi sebelumnya)
KOLOM_WAKTU_PREDIKSI = ["tanggal_prediksi", "Waktu_WIB", "Waktu"]
KOLOM_NILAI_PREDIKSI = ["wl_prediksi", "Tinggi_Navigasi_m"]


@dataclass(frozen=True)
class ObsSource:
    key: str
    label: str          # nama lengkap, mis. "AWS Tj. Priok"
    short: str          # nama singkat untuk legenda
    path: str
    color: str
    download_name: str


@dataclass(frozen=True)
class Station:
    key: str
    nama: str
    judul: str
    prediksi_candidates: tuple[str, ...]   # berkas pertama yang ada dipakai
    obs: tuple[ObsSource, ...]
    thr_waspada: float
    thr_awas: float
    thr_resmi: bool                        # False = ambang sementara
    audio: bool                            # bunyikan sirine hanya jika ambang resmi
    stale_min: int                         # observasi lebih tua dari ini = "tertunda"
    gap_min: int                           # celah lebih dari ini tidak disambung garis
    valid: tuple[float, float]             # rentang nilai observasi yang dianggap sah
    gauge: tuple[float, float]             # skala mistar pasut
    web_url: Optional[str]
    sumber_prediksi: str
    sumber_obs: tuple[str, ...]


STATIONS: dict[str, Station] = {
    "priok": Station(
        key="priok",
        nama="Tanjung Priok",
        judul="Stasiun Meteorologi Maritim Tanjung Priok",
        prediksi_candidates=("prediksi_pasut_ancol_2026_FINAL_WIB.xlsx",),
        obs=(
            ObsSource("aws", "AWS Tj. Priok", "AWS", "history_aws_priok.csv", "#A78BFA", "AWS.csv"),
            ObsSource("bpbd", "TMA Psr. Ikan", "Pasar Ikan", "history_bpbd_pasarikan.csv", "#FBBF24", "Pasarikan.csv"),
        ),
        thr_waspada=2.3, thr_awas=2.5, thr_resmi=True, audio=True,
        stale_min=90, gap_min=90, valid=(0.0, 3.5), gauge=(1.0, 2.8),
        web_url="https://bmkgtanjungpriok.info/",
        sumber_prediksi="Analisis harmonik data TMA Pasar Ikan I (DSDA) tahun 2025.",
        sumber_obs=("AWS Maritim Tanjung Priok (BMKG)", "Pintu Air Pasar Ikan I (DSDA)"),
    ),
    "cirebon": Station(
        key="cirebon",
        nama="Cirebon",
        judul="Pantai Cirebon",
        prediksi_candidates=(
            "data/cirebon/prediksi_pasut_cirebon_2026.xlsx",
            "prediksi_pasut_cirebon_2026.xlsx",
            "data/cirebon/prediksi_pasut_cirebon_2026.csv",
        ),
        obs=(
            ObsSource("pushidrosal", "TMA Cirebon", "Pushidrosal",
                      "data/cirebon/history_pushidrosal_cirebon.csv", "#38BDF8", "Cirebon.csv"),
        ),
        # SEMENTARA: dari persentil data historis 2023-2026 (P99.9 = 2.02 m, rekor 2.13 m).
        # Ganti dengan ambang resmi BMKG Cirebon, lalu set thr_resmi=True dan audio=True.
        thr_waspada=2.0, thr_awas=2.1, thr_resmi=False, audio=False,
        stale_min=150, gap_min=150, valid=(0.0, 3.5), gauge=(0.6, 2.4),
        web_url=None,
        sumber_prediksi="Analisis harmonik, resolusi 10 menit.",
        sumber_obs=("Telemetri PUSHIDROSAL (rata-rata median per jam)",),
    ),
}

COLORS = {
    "bg": "#08182A", "rail": "#0A1F36", "panel": "#0E2238", "line": "#1C3552",
    "text": "#E6EEF7", "muted": "#93A9C1", "sea": "#38BDF8",
    "aman": "#34D399", "waspada": "#FBBF24", "awas": "#F87171",
    "hi": "#FCA5A5", "lo": "#7DD3FC", "pred": "#93A9C1",
}

LEVELS = {
    "aman": {"label": "AMAN", "color": "#34D399", "ink": "#04281C", "soft": "rgba(52,211,153,.14)"},
    "waspada": {"label": "WASPADA", "color": "#FBBF24", "ink": "#2B1A00", "soft": "rgba(251,191,36,.16)"},
    "awas": {"label": "AWAS", "color": "#F87171", "ink": "#2D0606", "soft": "rgba(248,113,113,.18)"},
}
LEVEL_ORDER = ["aman", "waspada", "awas"]

NAMA_BULAN_ID = [
    "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]
BULAN_SINGKAT = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


# =========================================================================
# 2. STYLING
# =========================================================================
FONT_IMPORT = (
    "@import url('https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600;700"
    "&family=Barlow+Semi+Condensed:wght@500;600;700&display=swap');"
)

CSS = """
.stApp{background:var(--bg);color:var(--text);font-family:'Barlow',system-ui,-apple-system,'Segoe UI',sans-serif;
  font-variant-numeric:tabular-nums}
.stApp button,.stApp input,.stApp textarea{font-family:inherit}
[data-testid="stToolbar"],[data-testid="stDecoration"],#MainMenu,footer{visibility:hidden}
[data-testid="stHeader"]{background:transparent}
.block-container{max-width:1180px;padding:1.4rem 2rem 3rem}
[data-testid="stVerticalBlock"]{gap:.6rem}
.stApp label,.stApp [data-testid="stWidgetLabel"] p{color:var(--muted)}

/* Rail (sidebar) */
[data-testid="stSidebar"]{background:var(--rail);border-right:1px solid var(--line)}
.rb{display:flex;gap:12px;align-items:center;margin:2px 0 20px}
.rm{width:46px;height:46px;border-radius:10px;background:#fff;display:grid;place-items:center;flex:none}
.rm img{width:34px;height:auto}
.rt{font:600 16px/1.2 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.rh{font:600 13px 'Barlow',sans-serif;color:var(--muted);margin:14px 0 6px 2px}
.stn{border:1px solid var(--line);background:var(--panel);border-radius:10px;padding:11px 14px;margin-bottom:8px}
.stn.on{border-color:var(--sea);box-shadow:inset 3px 0 0 var(--sea)}
.sn{display:flex;justify-content:space-between;align-items:center;font-weight:600;font-size:15px}
.sv{font:600 26px/1.2 'Barlow Semi Condensed',sans-serif;margin-top:3px}
.sv small{font:500 13px 'Barlow',sans-serif;color:var(--muted);margin-left:4px}
.sm{font-size:12px;color:var(--muted)}
.lv{font-size:11px;font-weight:700;letter-spacing:.05em;border-radius:4px;padding:2px 7px;color:var(--lvi);background:var(--lv)}
.thr{display:flex;flex-direction:column;gap:6px;font-size:13px;color:var(--text)}
.thr i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:8px}
.note{font-size:12px;color:var(--muted);line-height:1.5;margin-top:6px}
.note b{color:var(--text);font-weight:600}
.side-foot{margin-top:18px;padding-top:12px;border-top:1px solid var(--line);font-size:12px;color:var(--muted);line-height:1.5}

/* Widget */
.stButton>button,.stDownloadButton>button,.stLinkButton>a{border-radius:8px;border:1px solid var(--line);
  background:var(--panel);color:var(--text);font-weight:500}
.stButton>button:hover,.stDownloadButton>button:hover,.stLinkButton>a:hover{border-color:var(--sea);color:var(--sea)}
[data-testid="stExpander"]{background:var(--panel);border:1px solid var(--line);border-radius:10px}
[data-testid="stVerticalBlockBorderWrapper"]{background:var(--panel);border-radius:12px;border-color:var(--line)}

/* Header */
.mh{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.mt{font:700 28px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.ms{color:var(--muted);font-size:14px;margin-top:3px}
.mp{font-size:13px;color:var(--muted);display:flex;align-items:center;gap:8px}
.live{width:8px;height:8px;border-radius:50%;background:var(--aman);display:inline-block;animation:pulse 2s ease-out infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(52,211,153,.5)}100%{box-shadow:0 0 0 8px rgba(52,211,153,0)}}
@media (prefers-reduced-motion:reduce){.live{animation:none}}

/* Hero */
.hero{display:grid;grid-template-columns:150px 1fr;gap:26px;background:var(--panel);border:1px solid var(--line);
  border-radius:12px;padding:18px 22px;margin-bottom:12px}
.staff{position:relative;width:150px;height:360px}
.staff__in{position:absolute;left:0;right:0;top:14px;bottom:14px}
.staff__bar{position:absolute;left:58px;width:26px;top:0;bottom:0;border-radius:4px;background:#183049;overflow:hidden}
.staff__z{position:absolute;left:0;right:0}
.staff__tick{position:absolute;left:0;width:50px;text-align:right;font-size:11px;color:var(--muted);transform:translateY(-50%)}
.staff__thr{position:absolute;left:92px;font-size:11px;font-weight:600;white-space:nowrap;transform:translateY(-50%)}
.staff__pred{position:absolute;left:54px;width:36px;border-top:2px dashed var(--text)}
.staff__plab{position:absolute;left:94px;font-size:11px;font-weight:600;color:var(--text);transform:translateY(-50%)}
.staff__mk{position:absolute;border-radius:50%;transform:translate(-50%,-50%);box-sizing:border-box}
.rd{display:flex;flex-direction:column;justify-content:center;gap:11px;min-width:0}
.rl{font-size:14px;color:var(--muted)}
.big{font:700 96px/0.95 'Barlow Semi Condensed',sans-serif;letter-spacing:-.01em;color:var(--text)}
.big small{font:500 28px 'Barlow',sans-serif;color:var(--muted);margin-left:8px;letter-spacing:0}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.bd{background:var(--lv);color:var(--lvi);font:700 15px 'Barlow Semi Condensed',sans-serif;letter-spacing:.06em;padding:6px 12px;border-radius:5px}
.dl{font-weight:600;font-size:14px}
.dl.up{color:#FCA5A5}.dl.down{color:#6EE7B7}.dl.flat{color:var(--muted)}
.meta{font-size:13px;color:var(--muted)}
.tag{background:rgba(251,191,36,.16);color:#FCD34D;border-radius:4px;padding:1px 7px;font-weight:600;font-size:12px}
.pot{background:var(--lvs);color:var(--lvt);border:1px solid var(--lv);border-radius:6px;padding:7px 11px;font-size:14px;font-weight:500;line-height:1.4}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(138px,1fr));gap:10px;margin-top:2px}
.tile{background:var(--rail);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.tk{font-size:12px;color:var(--muted);display:flex;gap:6px;align-items:center}
.tk i{width:9px;height:9px;border-radius:50%;display:inline-block}
.tv{font:600 22px/1.2 'Barlow Semi Condensed',sans-serif;margin-top:2px;color:var(--text)}
.tv small{font:500 12px 'Barlow',sans-serif;color:var(--muted);margin-left:3px}

/* Section */
.sec{font:600 18px/1.2 'Barlow Semi Condensed',sans-serif;color:var(--text);margin:22px 0 2px}
.sec small{display:block;font:400 13px 'Barlow',sans-serif;color:var(--muted);margin-top:3px}
.key{display:flex;gap:18px;flex-wrap:wrap;font-size:13px;color:var(--muted)}
.key i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}

/* Puncak */
.pk{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px}
.pc{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 16px;
  display:flex;justify-content:space-between;align-items:center;gap:10px}
.pd{font-size:13px;color:var(--muted)}
.pv{font:600 28px/1.1 'Barlow Semi Condensed',sans-serif;margin-top:2px;color:var(--text)}
.pv small{font:500 13px 'Barlow',sans-serif;color:var(--muted);margin-left:3px}
.pe{font-size:12px;color:var(--muted);margin-top:4px;text-align:right}

/* Akurasi */
.acc{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 18px}
.acc__head{display:flex;justify-content:space-between;align-items:center;font-weight:600;font-size:15px;color:var(--text)}
.acc__head small{color:var(--muted);font-weight:400;font-size:12px}
.acc__head i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px}
.acc__big{font:600 44px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text);margin-top:8px}
.acc__big small{font:500 16px 'Barlow',sans-serif;color:var(--muted);margin-left:3px}
.acc__bar{height:6px;background:#183049;border-radius:3px;margin:8px 0 14px;overflow:hidden}
.acc__bar div{height:100%;border-radius:3px}
.acc__row{display:flex;gap:32px}
.acc__k{font-size:12px;color:var(--muted)}
.acc__v{font-weight:600;color:var(--text)}
.acc--empty{color:var(--muted);font-size:14px;line-height:1.5;margin-top:10px}

.foot{margin-top:26px;padding-top:12px;border-top:1px solid var(--line);color:var(--muted);font-size:12px;
  display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px}

@media (max-width:900px){
  .hero{grid-template-columns:1fr}.staff{margin:0 auto}.big{font-size:72px}
  .block-container{padding:1rem 1rem 2rem}.mt{font-size:22px}
}
"""


def inject_css() -> None:
    root = ":root{" + "".join(f"--{k}:{v};" for k, v in COLORS.items()) + "}"
    st.markdown(f"<style>{FONT_IMPORT}{root}{CSS}</style>", unsafe_allow_html=True)


def html(block: str) -> None:
    """Render blok HTML (newline + indentasi dipadatkan agar tidak dibaca sebagai code block markdown)."""
    st.markdown(re.sub(r"\s*\n\s*", " ", block.strip()), unsafe_allow_html=True)


def section_title(title: str, sub: str = "") -> None:
    sub_html = f"<small>{sub}</small>" if sub else ""
    html(f'<div class="sec">{title}{sub_html}</div>')


def lv_vars(level: str) -> str:
    L = LEVELS[level]
    return f"--lv:{L['color']};--lvi:{L['ink']};--lvs:{L['soft']};--lvt:{L['color']}"


# =========================================================================
# 3. UTILITAS
# =========================================================================
def setup_smart_autorefresh(interval_minutes: int = AUTO_REFRESH_INTERVAL_MIN) -> None:
    """Auto-refresh tepat di kelipatan interval (mis. :00, :15, :30, :45)."""
    now_sync = datetime.now()
    seconds_to_next = ((interval_minutes - (now_sync.minute % interval_minutes)) * 60) - now_sync.second
    if seconds_to_next <= 0:
        seconds_to_next = interval_minutes * 60
    st_autorefresh(interval=seconds_to_next * 1000, key="datarefresh")


def get_current_time_jakarta() -> tuple[datetime, datetime]:
    sekarang = datetime.now(pytz.timezone(TIMEZONE))
    return sekarang, sekarang.replace(tzinfo=None)


def fmt_tgl(dt: datetime) -> str:
    return f"{dt.day:02d} {BULAN_SINGKAT[dt.month - 1]} {dt.year}"


def fmt_countdown(delta: timedelta) -> str:
    total = int(delta.total_seconds() // 60)
    if total < 1:
        return "kurang dari 1 menit"
    if total >= 1440:
        hari, sisa = divmod(total, 1440)
        return f"{hari} h {sisa // 60} j"
    jam, menit = divmod(total, 60)
    if jam and menit:
        return f"{jam} j {menit} m"
    return f"{jam} j" if jam else f"{menit} m"


def classify(value: Optional[float], stn: Station) -> Optional[str]:
    if value is None or pd.isna(value):
        return None
    if value >= stn.thr_awas:
        return "awas"
    if value >= stn.thr_waspada:
        return "waspada"
    return "aman"


def highest(levels: list[Optional[str]]) -> str:
    valid = [lv for lv in levels if lv]
    return max(valid, key=LEVEL_ORDER.index) if valid else "aman"


def logo_b64() -> Optional[str]:
    if not os.path.exists(FILE_LOGO):
        return None
    with open(FILE_LOGO, "rb") as f:
        return base64.b64encode(f.read()).decode()


def play_audio(file_path: str) -> None:
    if not os.path.exists(file_path):
        return
    with open(file_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    st.components.v1.html(
        f'<audio autoplay><source src="data:audio/mp3;base64,{b64}" type="audio/mp3"></audio>',
        height=0,
    )


# =========================================================================
# 4. DATA LOADING
# =========================================================================
@dataclass
class Obs:
    value: float
    waktu: datetime
    stale: bool


@st.cache_data(ttl=300)
def _read_history(path: str, mtime: float, vmin: float, vmax: float) -> pd.DataFrame:
    """Baca CSV (waktu,nilai) secara toleran: baris dengan kolom berlebih (mis. ',3') tetap terbaca,
    nilai kosong / di luar rentang sah (mis. sentinel 99985) dibuang. `mtime` ikut jadi cache key."""
    waktu, nilai = [], []
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) >= 2:
                waktu.append(row[0].strip())
                nilai.append(row[1].strip())
    d = pd.DataFrame({"waktu": waktu, "nilai": nilai})
    d["waktu"] = pd.to_datetime(d["waktu"], format="mixed", errors="coerce")
    d["nilai"] = pd.to_numeric(d["nilai"], errors="coerce")
    d = d.dropna()
    d = d[(d["nilai"] >= vmin) & (d["nilai"] <= vmax)]
    return d.sort_values("waktu").drop_duplicates("waktu", keep="last").reset_index(drop=True)


def load_history(src: ObsSource, stn: Station) -> pd.DataFrame:
    if not os.path.exists(src.path):
        return pd.DataFrame(columns=["waktu", "nilai"])
    return _read_history(src.path, os.path.getmtime(src.path), stn.valid[0], stn.valid[1])


def break_gaps(d: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Sisipkan NaN di setiap celah data agar garis grafik tidak menyambung menutupi data hilang."""
    if d.empty:
        return d
    gap = d["waktu"].diff() > timedelta(minutes=minutes)
    if not gap.any():
        return d
    filler = pd.DataFrame({"waktu": d.loc[gap, "waktu"] - timedelta(minutes=1), "nilai": np.nan})
    return pd.concat([d, filler]).sort_values("waktu").reset_index(drop=True)


def latest_obs(src: ObsSource, stn: Station, now: datetime) -> Optional[Obs]:
    d = load_history(src, stn)
    if d.empty:
        return None
    row = d.iloc[-1]
    waktu = row["waktu"].to_pydatetime()
    return Obs(value=float(row["nilai"]), waktu=waktu, stale=(now - waktu) > timedelta(minutes=stn.stale_min))


@st.cache_data(ttl=3600)
def _read_prediction(path: str, mtime: float) -> tuple[Optional[pd.DataFrame], Optional[str], Optional[str]]:
    df = pd.read_csv(path) if path.lower().endswith(".csv") else pd.read_excel(path, engine="openpyxl")
    t_col = next((c for c in KOLOM_WAKTU_PREDIKSI if c in df.columns), None)
    v_col = next((c for c in KOLOM_NILAI_PREDIKSI if c in df.columns), None)
    if t_col is None or v_col is None:
        return None, None, None
    df = df[[t_col, v_col]].copy()
    df[t_col] = pd.to_datetime(df[t_col], format="mixed", errors="coerce")
    df[v_col] = pd.to_numeric(df[v_col], errors="coerce")
    return df.dropna().sort_values(t_col).reset_index(drop=True), t_col, v_col


def load_prediction(stn: Station) -> tuple[Optional[pd.DataFrame], Optional[str], Optional[str]]:
    path = next((p for p in stn.prediksi_candidates if os.path.exists(p)), None)
    if path is None:
        return None, None, None
    return _read_prediction(path, os.path.getmtime(path))


def nearest_value(df: pd.DataFrame, col_t: str, col_v: str, target: datetime,
                  max_gap_hours: float = 3.0) -> Optional[float]:
    i = (df[col_t] - target).abs().idxmin()
    if abs(df.loc[i, col_t] - target) > timedelta(hours=max_gap_hours):
        return None
    return float(df.loc[i, col_v])


# =========================================================================
# 5. SIDEBAR
# =========================================================================
def render_sidebar(sekarang: datetime, now: datetime) -> tuple[Station, date, date]:
    with st.sidebar:
        logo = logo_b64()
        mark = f'<img src="data:image/png;base64,{logo}" alt="BMKG">' if logo else "🌊"
        html(f'<div class="rb"><div class="rm">{mark}</div><div class="rt">BMKG<br>Pasut Maritim</div></div>')

        html('<div class="rh">Pilih stasiun</div>')
        key = st.selectbox("Pilih stasiun", list(STATIONS), format_func=lambda k: STATIONS[k].nama,
                           label_visibility="collapsed")
        stn = STATIONS[key]

        # Ringkasan semua stasiun (hanya observasi terakhir, tanpa memuat prediksi)
        cards = ""
        for s in STATIONS.values():
            obs_all = [(src, latest_obs(src, s, now)) for src in s.obs]
            obs_ok = [(src, o) for src, o in obs_all if o is not None]
            lvl = highest([classify(o.value, s) for _, o in obs_ok]) if obs_ok else None
            chip = f'<span class="lv" style="{lv_vars(lvl)}">{LEVELS[lvl]["label"]}</span>' if lvl else ""
            if obs_ok:
                src, o = obs_ok[0]
                val = f'{o.value:.2f}<small>m</small>'
                meta = f'{src.short}, obs. {o.waktu:%H:%M}' + (" (tertunda)" if o.stale else "")
            else:
                val, meta = "N/A", "Data observasi tidak tersedia"
            cards += (f'<div class="stn{" on" if s.key == stn.key else ""}"><div class="sn">{s.nama}{chip}</div>'
                      f'<div class="sv">{val}</div><div class="sm">{meta}</div></div>')
        html(cards)

        html('<div class="rh">Rentang waktu grafik</div>')
        pilihan = st.date_input(
            "Rentang waktu grafik",
            value=(sekarang.date() - timedelta(days=1), sekarang.date() + timedelta(days=2)),
            format="YYYY/MM/DD",
            label_visibility="collapsed",
        )
        # date_input mengembalikan 1 tanggal ketika user baru memilih tanggal awal
        if isinstance(pilihan, (tuple, list)):
            start = pilihan[0]
            end = pilihan[1] if len(pilihan) > 1 else pilihan[0]
        else:
            start = end = pilihan

        sementara = "" if stn.thr_resmi else " (sementara)"
        html(
            f"""
            <div class="rh">Ambang status rob{sementara}</div>
            <div class="thr">
              <div><i style="background:{LEVELS['waspada']['color']}"></i>Waspada mulai {stn.thr_waspada:.2f} m</div>
              <div><i style="background:{LEVELS['awas']['color']}"></i>Awas mulai {stn.thr_awas:.2f} m</div>
            </div>
            """
        )
        if not stn.thr_resmi:
            html('<div class="note"><b>Ambang belum resmi.</b> Nilai di atas diturunkan dari data historis. '
                 'Sirine otomatis nonaktif sampai ambang resmi dipasang.</div>')

        if stn.web_url:
            st.link_button(f"Buka web BMKG {stn.nama}", stn.web_url, use_container_width=True)

        with st.expander("Sumber data"):
            obs_list = "".join(f"{s}<br>" for s in stn.sumber_obs)
            html(f'<div class="note"><b>Prediksi</b><br>{stn.sumber_prediksi}<br><br>'
                 f'<b>Observasi real-time</b><br>{obs_list}</div>')

        html(
            """
            <div class="side-foot">
            Data diperbarui otomatis setiap 15 menit.<br>
            © 2026 Stasiun Meteorologi Maritim Tanjung Priok<br>
            Dikembangkan oleh E.P. Damanik
            </div>
            """
        )
    return stn, start, end


# =========================================================================
# 6. HEADER
# =========================================================================
def render_header(stn: Station, sekarang: datetime) -> None:
    html(
        f"""
        <div class="mh">
          <div><div class="mt">Monitoring Tinggi Muka Air Real-Time</div>
          <div class="ms">{stn.nama}, {stn.judul}</div></div>
          <div class="mp"><span class="live"></span>Per {fmt_tgl(sekarang)}, {sekarang:%H:%M} WIB</div>
        </div>
        """
    )


# =========================================================================
# 7. HERO: STATUS ROB + MISTAR PASUT + KPI
# =========================================================================
def staff_html(stn: Station, h_now: Optional[float], marks: list[tuple[float, str]]) -> str:
    lo, hi = stn.gauge

    def top(v: float) -> float:
        return max(0.0, min(100.0, (1 - (v - lo) / (hi - lo)) * 100))

    z_w, z_a = top(stn.thr_waspada), top(stn.thr_awas)
    zones = (
        f'<div class="staff__z" style="top:{z_a:.1f}%;height:{z_w - z_a:.1f}%;background:#B7791F"></div>'
        f'<div class="staff__z" style="top:0;height:{z_a:.1f}%;background:#C2504F"></div>'
    )
    ticks, v = "", np.ceil(lo * 5) / 5
    while v <= hi + 1e-9:
        ticks += f'<div class="staff__tick" style="top:{top(v):.1f}%">{v:.1f}</div>'
        v += 0.2
    labels = (
        f'<div class="staff__thr" style="top:{z_w:.1f}%;color:{LEVELS["waspada"]["color"]}">Waspada</div>'
        f'<div class="staff__thr" style="top:{z_a:.1f}%;color:{LEVELS["awas"]["color"]}">Awas</div>'
    )
    pred = ""
    if h_now is not None:
        pred = (f'<div class="staff__pred" style="top:{top(h_now):.1f}%"></div>'
                f'<div class="staff__plab" style="top:{top(h_now):.1f}%">Prediksi</div>')
    mk = ""
    for i, (val, color) in enumerate(marks):
        size = 14 if i == 0 else 20 + 6 * (i - 1)
        style = (f"background:{color}" if i == 0 else f"border:2.5px solid {color}")
        mk += f'<div class="staff__mk" style="left:71px;top:{top(val):.1f}%;width:{size}px;height:{size}px;{style}"></div>'
    return (f'<div class="staff" role="img" aria-label="Mistar pasut"><div class="staff__in">'
            f'<div class="staff__bar">{zones}</div>{ticks}{labels}{pred}{mk}</div></div>')


def render_hero(stn: Station, now: datetime, h_now: Optional[float], obs: dict,
                df_pred: Optional[pd.DataFrame], col_t: Optional[str], col_v: Optional[str]) -> str:
    """Render panel utama. Mengembalikan level status saat ini (untuk audio)."""
    readings: dict[str, Optional[float]] = {"Prediksi": h_now}
    for src in stn.obs:
        o = obs[src.key]
        readings[src.short] = o.value if o else None
    level = highest([classify(v, stn) for v in readings.values()])
    triggered = [n for n, v in readings.items() if v is not None and classify(v, stn) == level]

    # Prediksi 24 jam ke depan + ringkasan harian
    peak = None
    mx = mn = None
    if df_pred is not None and not df_pred.empty:
        win = df_pred[(df_pred[col_t] >= now) & (df_pred[col_t] <= now + timedelta(hours=FORECAST_WINDOW_HOURS))]
        if not win.empty:
            i = win[col_v].idxmax()
            peak = (float(win.loc[i, col_v]), win.loc[i, col_t].to_pydatetime())
        df_h = df_pred[df_pred[col_t].dt.date == now.date()]
        if not df_h.empty:
            i_max, i_min = df_h[col_v].idxmax(), df_h[col_v].idxmin()
            mx = (float(df_h.loc[i_max, col_v]), df_h.loc[i_max, col_t])
            mn = (float(df_h.loc[i_min, col_v]), df_h.loc[i_min, col_t])
    peak_level = classify(peak[0], stn) if peak else None

    # Pembacaan utama
    src0 = stn.obs[0]
    o0 = obs[src0.key]
    if o0:
        big, label = f"{o0.value:.2f}", f"{src0.label}, pembacaan terakhir"
        if h_now is not None:
            d = o0.value - h_now
            cls, arrow = ("up", "▲") if d > 0 else ("down", "▼")
            delta = f'<span class="dl {cls}">{arrow} {abs(d):.2f} m dari prediksi</span>'
        else:
            delta = '<span class="dl flat">Prediksi belum tersedia</span>'
        tag = '<span class="tag">Tertunda</span>' if o0.stale else ""
        meta = f'<span class="meta">Obs. {o0.waktu:%d %b %H:%M} WIB</span>{tag}'
    elif h_now is not None:
        big, label = f"{h_now:.2f}", "Prediksi pasut saat ini (observasi tidak tersedia)"
        delta, meta = "", ""
    else:
        big, label, delta, meta = "N/A", "Data tidak tersedia", "", ""

    # Kalimat status
    if level != "aman":
        msg = f"Ambang {LEVELS[level]['label'].lower()} terlampaui pada: {', '.join(triggered)}."
        chip_level = level
    elif peak_level and peak_level != "aman":
        msg = (f"Potensi {LEVELS[peak_level]['label']} pukul {peak[1]:%H:%M} WIB, prediksi {peak[0]:.2f} m, "
               f"{fmt_countdown(peak[1] - now)} lagi.")
        chip_level = peak_level
    else:
        msg = f"Semua pembacaan di bawah ambang waspada ({stn.thr_waspada:.2f} m)."
        chip_level = "aman"

    # Tren
    if df_pred is not None and h_now is not None:
        h_next = nearest_value(df_pred, col_t, col_v, now + timedelta(hours=TREN_JAM_KEDEPAN))
    else:
        h_next = None
    if h_next is not None:
        sel = h_next - h_now
        arrow, status = (("▲", "Naik") if sel > TREN_NAIK_TURUN_TOLERANSI
                         else ("▼", "Turun") if sel < -TREN_NAIK_TURUN_TOLERANSI else ("▬", "Stagnan"))
        tren = f'{arrow} {status}<small>{sel:+.2f} m</small>'
    else:
        tren = "N/A"

    def tile(k: str, dot: str, v: str) -> str:
        return f'<div class="tile"><div class="tk"><i style="{dot}"></i>{k}</div><div class="tv">{v}</div></div>'

    tiles = tile("Prediksi", "border:1.5px solid #E6EEF7",
                 f"{h_now:.2f}<small>m</small>" if h_now is not None else "N/A")
    for src in stn.obs[1:]:
        o = obs[src.key]
        tiles += tile(src.short, f"background:{src.color}", f"{o.value:.2f}<small>m</small>" if o else "N/A")
    tiles += tile(f"Tren {TREN_JAM_KEDEPAN} jam", f"background:{COLORS['sea']}", tren)
    tiles += tile("Maks prediksi hari ini", f"background:{COLORS['hi']}",
                  f"{mx[0]:.2f}<small>m, {mx[1]:%H:%M}</small>" if mx else "N/A")
    tiles += tile("Min prediksi hari ini", f"background:{COLORS['lo']}",
                  f"{mn[0]:.2f}<small>m, {mn[1]:%H:%M}</small>" if mn else "N/A")

    marks = [(o.value, src.color) for src in stn.obs if (o := obs[src.key]) is not None]
    html(
        f"""
        <div class="hero" style="{lv_vars(chip_level)}">
          {staff_html(stn, h_now, marks)}
          <div class="rd">
            <div class="rl">{label}</div>
            <div class="big">{big}<small>m</small></div>
            <div class="row"><span class="bd" style="{lv_vars(level)}">{LEVELS[level]['label']}</span>{delta}{meta}</div>
            <div class="pot">{msg}</div>
            <div class="tiles">{tiles}</div>
          </div>
        </div>
        """
    )
    return level


# =========================================================================
# 8. GRAFIK UTAMA
# =========================================================================
def build_main_chart(stn: Station, df_pred: Optional[pd.DataFrame], col_t: Optional[str], col_v: Optional[str],
                     start: date, end: date, now: datetime) -> Optional[go.Figure]:
    t_start = datetime.combine(start, datetime.min.time())
    t_end = datetime.combine(end, datetime.max.time())
    n_days = (end - start).days + 1

    plot = None
    if df_pred is not None:
        plot = df_pred[(df_pred[col_t] >= t_start) & (df_pred[col_t] <= t_end)]
        if plot.empty:
            plot = None

    obs_series = []
    for src in stn.obs:
        dh = load_history(src, stn)
        dh = dh[(dh["waktu"] >= t_start) & (dh["waktu"] <= t_end)]
        if not dh.empty:
            obs_series.append((src, dh))

    if plot is None and not obs_series:
        return None

    all_vals = ([plot[col_v]] if plot is not None else []) + [dh["nilai"] for _, dh in obs_series]
    vmin = min(float(s.min()) for s in all_vals)
    vmax = max(float(s.max()) for s in all_vals)
    y_lo = np.floor((vmin - 0.2) * 10) / 10
    y_hi = max(stn.thr_awas + 0.2, vmax + 0.2)

    fig = go.Figure()

    fig.add_hrect(y0=stn.thr_waspada, y1=stn.thr_awas, fillcolor=LEVELS["waspada"]["color"],
                  opacity=0.12, line_width=0, layer="below")
    fig.add_hrect(y0=stn.thr_awas, y1=y_hi, fillcolor=LEVELS["awas"]["color"],
                  opacity=0.13, line_width=0, layer="below")
    suffix = "" if stn.thr_resmi else " (sementara)"
    for y, key, text in [(stn.thr_waspada, "waspada", f"Waspada {stn.thr_waspada:.2f} m{suffix}"),
                         (stn.thr_awas, "awas", f"Awas {stn.thr_awas:.2f} m{suffix}")]:
        c = LEVELS[key]["color"]
        fig.add_hline(y=y, line_color=c, line_width=1, opacity=0.8)
        fig.add_annotation(xref="paper", x=0.005, yref="y", y=y, text=text, showarrow=False,
                           xanchor="left", yanchor="bottom", font=dict(size=11, color=c))

    if t_start <= now <= t_end:
        fig.add_vrect(x0=now, x1=t_end, fillcolor=COLORS["sea"], opacity=0.05, line_width=0, layer="below")

    if plot is not None:
        fig.add_trace(go.Scatter(
            x=plot[col_t], y=plot[col_v], name="Prediksi", mode="lines",
            line=dict(color=COLORS["pred"], dash="dot", width=2, shape="spline"),
            hovertemplate="%{y:.2f} m",
        ))

    for src, dh in obs_series:
        dg = break_gaps(dh, stn.gap_min)
        fig.add_trace(go.Scatter(
            x=dg["waktu"], y=dg["nilai"], name=src.short, mode="lines", connectgaps=False,
            line=dict(color=src.color, width=2.4), hovertemplate="%{y:.2f} m",
        ))

    # Penanda puncak & lembah harian (dari prediksi; jika tidak ada, dari observasi pertama)
    if n_days <= 7:
        ref_df, rc_t, rc_v = (plot, col_t, col_v) if plot is not None else (obs_series[0][1], "waktu", "nilai")
        for day in ref_df[rc_t].dt.date.unique():
            d = ref_df[ref_df[rc_t].dt.date == day]
            i_max, i_min = d[rc_v].idxmax(), d[rc_v].idxmin()
            for idx, color, pos in [(i_max, COLORS["hi"], "top center"), (i_min, COLORS["lo"], "bottom center")]:
                fig.add_trace(go.Scatter(
                    x=[d.loc[idx, rc_t]], y=[d.loc[idx, rc_v]], mode="markers+text",
                    marker=dict(color=color, size=7, line=dict(color=COLORS["panel"], width=1.5)),
                    text=[f"{d.loc[idx, rc_v]:.2f}"], textposition=pos,
                    textfont=dict(size=11, color=color), showlegend=False, hoverinfo="skip",
                ))

    if t_start <= now <= t_end:
        fig.add_shape(type="line", x0=now, x1=now, y0=0, y1=1, yref="paper",
                      line=dict(color=COLORS["text"], width=1.5, dash="dash"))
        fig.add_annotation(x=now, y=1, yref="paper", text=f"Sekarang {now:%H:%M}", showarrow=False,
                           yanchor="bottom", bgcolor=COLORS["text"], borderpad=3,
                           font=dict(size=11, color=COLORS["bg"]))

    dtick = 6 * 3600 * 1000 if n_days <= 4 else (12 * 3600 * 1000 if n_days <= 8 else None)
    grid = "#183049"
    fig.update_layout(
        height=470,
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Barlow, system-ui, sans-serif", size=12, color=COLORS["muted"]),
        margin=dict(l=48, r=16, t=40, b=36),
        hovermode="x unified",
        hoverlabel=dict(bgcolor=COLORS["rail"], bordercolor=COLORS["line"], font=dict(color=COLORS["text"])),
        showlegend=False,
        xaxis=dict(showgrid=True, gridcolor=grid, tickformat="%H:%M<br>%d %b", dtick=dtick,
                   range=[t_start, t_end], linecolor=COLORS["line"]),
        yaxis=dict(title="TMA (m)", range=[y_lo, y_hi], tickformat=".1f", gridcolor=grid,
                   zeroline=False, linecolor=COLORS["line"]),
    )
    return fig


# =========================================================================
# 9. PUNCAK PREDIKSI BERIKUTNYA
# =========================================================================
def render_next_peaks(stn: Station, df_pred: pd.DataFrame, col_t: str, col_v: str, now: datetime) -> None:
    peaks = []
    for off in range(0, 6):
        day = (now + timedelta(days=off)).date()
        d = df_pred[df_pred[col_t].dt.date == day]
        if off == 0:
            d = d[d[col_t] >= now]
        if d.empty:
            continue
        i = d[col_v].idxmax()
        if off == 0 and i == d.index[0]:
            continue  # nilai maksimum sisa hari ada di titik "sekarang": bukan puncak sungguhan
        label = "Hari ini" if off == 0 else "Besok" if off == 1 else fmt_tgl(datetime.combine(day, datetime.min.time()))
        peaks.append((label, d.loc[i, col_t].to_pydatetime(), float(d.loc[i, col_v])))
        if len(peaks) == 3:
            break
    if not peaks:
        return
    section_title("Puncak prediksi berikutnya")
    cards = ""
    for label, t, v in peaks:
        lvl = classify(v, stn) or "aman"
        cards += (
            f'<div class="pc"><div><div class="pd">{label}, {t:%H:%M} WIB</div>'
            f'<div class="pv">{v:.2f}<small>m</small></div></div>'
            f'<div><span class="lv" style="{lv_vars(lvl)}">{LEVELS[lvl]["label"]}</span>'
            f'<div class="pe">{fmt_countdown(t - now)} lagi</div></div></div>'
        )
    html(f'<div class="pk">{cards}</div>')


# =========================================================================
# 10. AKURASI PREDIKSI BULANAN (rumus tidak berubah)
# =========================================================================
@dataclass
class AkurasiMetrik:
    rmse: float
    mae: float
    akurasi: float
    jumlah_data: int


def prepare_hourly_data(df: pd.DataFrame, time_col: str, val_col: str, bulan: int, tahun: int) -> pd.DataFrame:
    """Filter ke bulan/tahun terpilih lalu resample menjadi rata-rata per-jam."""
    if df is None or df.empty:
        return pd.DataFrame()
    d = df[(df[time_col].dt.month == bulan) & (df[time_col].dt.year == tahun)].copy()
    if d.empty:
        return pd.DataFrame()
    d = d.set_index(time_col)
    hourly = d.resample("1h").mean(numeric_only=True).reset_index()
    hourly = hourly.rename(columns={time_col: "waktu", val_col: "nilai"})
    return hourly.dropna()


def calc_monthly_metrics(pred_df: pd.DataFrame, obs_df: pd.DataFrame) -> Optional[AkurasiMetrik]:
    """RMSE, MAE, dan persentase akurasi antara prediksi dan observasi per-jam."""
    if pred_df.empty or obs_df.empty:
        return None
    merged = pd.merge(obs_df, pred_df, on="waktu", suffixes=("_obs", "_pred")).dropna()
    if merged.empty:
        return None
    y_true, y_pred = merged["nilai_obs"], merged["nilai_pred"]
    mae = float(np.mean(np.abs(y_true - y_pred)))
    rmse = float(np.sqrt(np.mean((y_true - y_pred) ** 2)))
    mean_true = float(np.mean(y_true))
    akurasi = max(0.0, 100 - (mae / abs(mean_true) * 100)) if mean_true != 0 else 0.0
    return AkurasiMetrik(rmse=rmse, mae=mae, akurasi=akurasi, jumlah_data=len(merged))


def accuracy_card(title: str, color: str, metrik: Optional[AkurasiMetrik], pesan_kosong: str) -> str:
    head = f'<div class="acc__head"><span><i style="background:{color}"></i>{title}</span>'
    if metrik is None:
        return f'<div class="acc">{head}</div><div class="acc--empty">{pesan_kosong}</div></div>'
    return (
        f'<div class="acc">{head}<small>{metrik.jumlah_data} jam data</small></div>'
        f'<div class="acc__big">{metrik.akurasi:.1f}<small>%</small></div>'
        f'<div class="acc__bar"><div style="width:{min(metrik.akurasi, 100):.1f}%;background:{color}"></div></div>'
        f'<div class="acc__row">'
        f'<div><div class="acc__k">RMSE</div><div class="acc__v">{metrik.rmse:.2f} m</div></div>'
        f'<div><div class="acc__k">MAE</div><div class="acc__v">{metrik.mae:.2f} m</div></div>'
        f"</div></div>"
    )


def render_monthly_accuracy_section(stn: Station, df_pred: Optional[pd.DataFrame],
                                    col_t: Optional[str], col_v: Optional[str], now: datetime) -> None:
    section_title("Akurasi prediksi bulanan", "Prediksi dibandingkan dengan observasi, dirata-rata per jam.")

    bulan_lalu = now.replace(day=1) - timedelta(days=1)
    c1, c2, _ = st.columns([1.2, 1, 2.8])
    with c1:
        nama_bulan = st.selectbox("Bulan", NAMA_BULAN_ID, index=bulan_lalu.month - 1)
    with c2:
        years = list(range(2023, now.year + 2))
        idx = years.index(bulan_lalu.year) if bulan_lalu.year in years else 0
        tahun = st.selectbox("Tahun", years, index=idx)
    bulan = NAMA_BULAN_ID.index(nama_bulan) + 1
    periode = f"{nama_bulan} {tahun}"

    cols = st.columns(max(2, len(stn.obs)))
    if df_pred is None:
        with cols[0]:
            html(accuracy_card("Akurasi prediksi", COLORS["sea"], None,
                               f"Berkas prediksi untuk {stn.nama} belum tersedia, jadi akurasi belum bisa dihitung."))
        return

    pred_h = prepare_hourly_data(df_pred.copy(), col_t, col_v, bulan, tahun)
    for col, src in zip(cols, stn.obs):
        obs_h = prepare_hourly_data(load_history(src, stn), "waktu", "nilai", bulan, tahun)
        with col:
            html(accuracy_card(f"Akurasi {src.label}", src.color, calc_monthly_metrics(pred_h, obs_h),
                               f"Belum ada data observasi yang bisa dibandingkan untuk {periode}. Pilih bulan lain."))


# =========================================================================
# 11. UNDUHAN & FOOTER
# =========================================================================
def render_footer_downloads(stn: Station) -> None:
    section_title("Data dan unduhan")
    cols = st.columns(len(stn.obs) + 1)
    for col, src in zip(cols, stn.obs):
        label = f"Unduh data {src.short} (CSV)"
        if os.path.exists(src.path):
            with open(src.path, "rb") as f:
                col.download_button(label, f.read(), src.download_name, mime="text/csv", use_container_width=True)
        else:
            col.button(label, disabled=True, use_container_width=True, key=f"na_{stn.key}_{src.key}")
    if cols[-1].button("Muat ulang data", use_container_width=True):
        st.cache_data.clear()
        st.rerun()
    html(
        """
        <div class="foot">
          <span>Prediksi: analisis harmonik. Observasi: AWS BMKG, DSDA, PUSHIDROSAL.</span>
          <span>© 2026 Stasiun Meteorologi Maritim Tanjung Priok</span>
        </div>
        """
    )


# =========================================================================
# 12. MAIN
# =========================================================================
def main() -> None:
    st.set_page_config(page_title=PAGE_TITLE, layout="wide", page_icon=PAGE_ICON)
    setup_smart_autorefresh()
    inject_css()

    sekarang, now = get_current_time_jakarta()
    stn, start, end = render_sidebar(sekarang, now)
    render_header(stn, sekarang)

    df_pred, col_t, col_v = load_prediction(stn)
    if df_pred is not None and df_pred.empty:
        df_pred = None
    obs = {src.key: latest_obs(src, stn, now) for src in stn.obs}
    h_now = nearest_value(df_pred, col_t, col_v, now) if df_pred is not None else None

    if df_pred is None and all(o is None for o in obs.values()):
        st.error(f"Data {stn.nama} tidak dapat dimuat. Periksa berkas prediksi dan CSV observasi.")
        return
    if df_pred is None:
        st.warning(f"Berkas prediksi {stn.nama} belum ditemukan. Dashboard berjalan dalam mode observasi saja.")

    level = render_hero(stn, now, h_now, obs, df_pred, col_t, col_v)
    if stn.audio:
        if level == "awas":
            play_audio(FILE_AUDIO_AWAS)
        elif level == "waspada":
            play_audio(FILE_AUDIO_WASPADA)

    legend = "".join(
        [f'<span><i style="background:{COLORS["pred"]}"></i>Prediksi</span>'] +
        [f'<span><i style="background:{s.color}"></i>{s.short}</span>' for s in stn.obs]
    )
    section_title("Grafik tinggi muka air",
                  f"{fmt_tgl(datetime.combine(start, datetime.min.time()))} sampai "
                  f"{fmt_tgl(datetime.combine(end, datetime.min.time()))}")
    fig = build_main_chart(stn, df_pred, col_t, col_v, start, end, now)
    with st.container(border=True):
        html(f'<div class="key">{legend}</div>')
        if fig is None:
            st.info("Tidak ada data pada rentang tanggal ini. Ubah rentang waktu di sidebar.")
        else:
            st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    if df_pred is not None:
        render_next_peaks(stn, df_pred, col_t, col_v, now)
    render_monthly_accuracy_section(stn, df_pred, col_t, col_v, now)
    render_footer_downloads(stn)


if __name__ == "__main__":
    main()
