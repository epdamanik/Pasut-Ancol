"""
Dashboard Monitoring Tinggi Muka Air (TMA) Real-Time - BMKG Maritim.

Stasiun: Tanjung Priok     (prediksi harmonik + AWS BMKG + Pintu Air Pasar Ikan)
         Cirebon           (prediksi harmonik + telemetri PUSHIDROSAL)
         Kepulauan Seribu  (prediksi harmonik UTide + AWS Maritim BMKG)

Tampilan "Control Room" (gelap), tata letak SATU LAYAR tanpa scroll: area utama = status,
grafik, puncak prediksi; sidebar = stasiun, rentang, verifikasi bulanan, unduhan, sumber.
Seluruh fitur versi sebelumnya dipertahankan:
status AWAS/WASPADA + audio, ringkasan harian, KPI + tren, grafik interaktif,
evaluasi akurasi bulanan (RMSE, MAE, %Akurasi), unduhan CSV, refresh manual.

Menambah stasiun baru = tambah satu entri `Station(...)` di STATIONS.
Ambang waspada/awas boleh None (belum ditetapkan): dashboard tampil mode observasi tanpa status rob.
"""

from __future__ import annotations

import base64
import csv
import math
import os
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytz
import streamlit as st
from streamlit_autorefresh import st_autorefresh
import prakiraan_ui as pk_ui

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

# False = expander "Unduh data" disembunyikan (mode stakeholder). True = tampil (mode internal/dapur).
ENABLE_DOWNLOAD = False

TREN_NAIK_TURUN_TOLERANSI = 0.05
TREN_JAM_KEDEPAN = 3
FORECAST_WINDOW_HOURS = 24
CHART_HEIGHT = 330          # px; naikkan jika layar lebih tinggi, turunkan untuk laptop kecil
JUMLAH_PUNCAK = 4           # jumlah kartu "puncak prediksi berikutnya"

# Data observasi digambar mulai N jam SEBELUM awal rentang grafik (sumbu x tetap dipotong di awal rentang),
# supaya garis dan efek air tidak terlihat terpotong di tepi kiri. Tidak memengaruhi skala sumbu y.
OBS_LOOKBACK_HOURS = 6

# Efek air pada garis observasi (hanya sumber yang key-nya terdaftar di sini).
# Warna isian sengaja biru (bukan warna garis) supaya terbaca sebagai air; identitas sumber tetap di garis + legenda.
WATER_EFFECT_ALL = True            # True = semua sumber observasi dapat efek air yang sama
WATER_EFFECT_KEYS = ("bpbd", "pushidrosal")   # dipakai bila WATER_EFFECT_ALL = False
WATER_COLOR = (56, 189, 248)        # RGB cyan laut
WATER_DEEP_COLOR = (14, 90, 170)    # RGB biru dalam (bagian tengah gradasi)
WATER_FILL_TOP_ALPHA = 0.6         # kepekatan isian tepat di bawah garis
WATER_FILL_MID_ALPHA = 0.3         # kepekatan di tengah kolom air
WATER_FILL_BOTTOM_ALPHA = 0.07       # kepekatan di dasar grafik
WATER_SURFACE_ALPHA = 0.14          # kilau tipis di permukaan (garis putih-cyan)
WATER_SURFACE_WIDTH = 6             # px
WATER_ANIMATE = True                # animasi air (CSS): isian "bernapas" + kilau mengalir di permukaan
WATER_ANIM_SECONDS = 1.0            # periode kilau mengalir; isian bernapas 1.6x lebih lambat
WATER_RIPPLE_ALPHA = 0.6           # kepekatan kilau yang mengalir
# Kilau berlapis di dalam air: (selisih turun dari permukaan [m], kepekatan, pola putus, pengali periode, arah +1/-1).
# Hanya dekorasi: kurvanya sama dengan observasi tapi digeser ke bawah, tanpa hover. Kosongkan tuple untuk mematikan.
WATER_LAYER_WAVE = 0.012             # amplitudo riak sinus pada lapisan dekorasi [m]
WATER_LAYERS = ()                   # kosong = tanpa kilau berlapis (mode sederhana)
# Contoh isi bila ingin diaktifkan lagi:
# WATER_LAYERS = (
#     (0.08, 0.26, "14 50 6 36 20 70", 1.3, 1),
#     (0.16, 0.16, "8 40 18 56 6 48", 1.7, -1),
#     (0.24, 0.09, "20 60 10 44", 2.2, 1),
# )

# Efek air pada mistar pasut (hero): air setinggi pembacaan observasi utama, permukaannya bergelombang.
# Warna dan kecepatan animasi mengikuti WATER_COLOR, WATER_DEEP_COLOR, WATER_ANIMATE, WATER_ANIM_SECONDS.
STAFF_WATER = True                  # False = mistar tanpa efek air
STAFF_WAVE_W = 13                   # px, lebar satu periode gelombang (kecilkan = lebih rapat)
STAFF_WAVE_H = 6                    # px, tinggi gelombang (naikkan sedikit bila terlalu samar)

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


# Pilihan datum tampilan: "Datum sensor" = nol alat (sesuai pembacaan); LAT = muka surutan (nol navigasi).
# LAT = pembacaan sensor - lat_offset. Konversi HANYA di lapisan tampilan (observasi, prediksi, ambang, mistar
# digeser sama besar), sehingga status AWAS/ dan sirine tidak berubah.
DATUM_SENSOR = "Datum sensor"
DATUM_LAT = "LAT (navigasi)"


@dataclass(frozen=True)
class Station:
    key: str
    nama: str
    judul: str
    prediksi_candidates: tuple[str, ...]   # berkas pertama yang ada dipakai
    obs: tuple[ObsSource, ...]
    thr_waspada: Optional[float]           # None = ambang belum ditetapkan (mode observasi saja)
    thr_awas: Optional[float]
    thr_resmi: bool                        # False = ambang sementara
    audio: bool                            # bunyikan sirine hanya jika ambang resmi
    stale_min: int                         # observasi lebih tua dari ini = "tertunda"
    gap_min: int                           # celah lebih dari ini tidak disambung garis
    valid: tuple[float, float]             # rentang nilai observasi yang dianggap sah
    gauge: tuple[float, float]             # skala mistar pasut
    web_url: Optional[str]
    sumber_prediksi: str
    sumber_obs: tuple[str, ...]
    lat_offset: Optional[float] = None     # muka surutan perkiraan (m, di datum sensor); None = opsi LAT tidak tersedia
    shift: float = 0.0                     # (internal) offset yang sedang diterapkan pada tampilan
    datum: str = "Sensor (nol alat)"       # (internal) label datum yang sedang tampil
    lat: float = -6.110                    # lintang geografis stasiun (derajat, +U / -S)
    lon: float = 106.880                   # bujur geografis stasiun (derajat, +T / -B)


# Offset LAT (m, dalam datum sensor). Ambang Cirebon dan Kep. Seribu ditetapkan di datum LAT, lalu dikonversi ke
# datum sensor (ambang_sensor = ambang_LAT + offset). Jadi bila offset diganti (mis. LAT hasil harmonik),
# ambang LAT-nya tetap sama dan ambang di datum sensor ikut menyesuaikan.
LAT_CIREBON = 0.71    # SEMENTARA: minimum data historis
LAT_SERIBU = 0.86     # SEMENTARA: minimum observasi Jan-Nov 2026

STATIONS: dict[str, Station] = {
    "priok": Station(
        key="priok",
        nama="Tanjung Priok",
        judul="Water Level Monitoring",
        prediksi_candidates=("prediksi_pasut_ancol_2026_FINAL_WIB.xlsx",
                             "prediksi_pasut_ancol_2026_FINAL_WIB.csv"),
        obs=(
            ObsSource("aws", "AWS Tj. Priok", "AWS", "history_aws_priok.csv", "#A78BFA", "AWS.csv"),
            ObsSource("bpbd", "TMA Psr. Ikan", "Pasar Ikan", "history_bpbd_pasarikan.csv", "#FBBF24", "Pasarikan.csv"),
        ),
        thr_waspada=2.3, thr_awas=2.5, thr_resmi=True, audio=True,
        stale_min=90, gap_min=90, valid=(0.0, 3.5), gauge=(1.0, 2.9),
        web_url="https://bmkgtanjungpriok.info/",
        sumber_prediksi="Analisis harmonik data TMA Pasar Ikan I (DSDA) tahun 2025 s.d. 2027.",
        sumber_obs=("AWS Maritim Tanjung Priok (BMKG)", "Pintu Air Pasar Ikan I (DSDA)"),
        lat_offset=1.1,    # sama untuk AWS dan Pasar Ikan
        lat=-6.110, lon=106.880,
    ),
    "cirebon": Station(
        key="cirebon",
        nama="Cirebon",
        judul="Water Level Monitoring",
        prediksi_candidates=(
            "data/cirebon/prediksi_pasut_cirebon_2026.xlsx",
            "prediksi_pasut_cirebon_2026.xlsx",
            "data/cirebon/prediksi_pasut_cirebon_2026.csv",
        ),
        obs=(
            ObsSource("pushidrosal", "TMA Cirebon", "Pushidrosal",
                      "data/cirebon/history_pushidrosal_cirebon.csv", "#38BDF8", "Cirebon.csv"),
        ),
        # Ambang di datum LAT: Waspada 0.90 - 1.10 m, Awas di atas 1.10 m (dikonversi ke datum sensor).
        # Bila sudah dipastikan resmi: set thr_resmi=True dan audio=True.
        thr_waspada=round(0.90 + LAT_CIREBON, 3), thr_awas=round(1.10 + LAT_CIREBON, 3),
        thr_resmi=False, audio=False,
        stale_min=150, gap_min=150, valid=(0.0, 3.0), gauge=(0.6, 2.4),
        web_url=None,
        sumber_prediksi="Analisis harmonik pasang surut dari data telemetri PUSHIDROSAL stasiun Cirebon 2023 s.d. 2026.",
        sumber_obs=("Telemetri PUSHIDROSAL Stasiun Cirebon.",),
        lat_offset=LAT_CIREBON,
        lat=-6.717, lon=108.573,
    ),
    "seribu": Station(
        key="seribu",
        nama="Kepulauan Seribu",
        judul="Water Level Monitoring",
        prediksi_candidates=(
            "data/seribu/prediksi_pasut_kepseribu_2026.xlsx",
            "prediksi_pasut_kepseribu_2026.xlsx",
        ),
        obs=(
            ObsSource("aws", "AWS Kep. Seribu", "AWS",
                      "data/seribu/history_aws_kepseribu.csv", "#2DD4BF", "KepSeribu.csv"),
        ),
        # Ambang di datum LAT: Waspada 1.10 - 1.30 m, Awas di atas 1.30 m (dikonversi ke datum sensor).
        # Bila sudah dipastikan resmi: set thr_resmi=True dan audio=True.
        # (Mengosongkan ambang: isi thr_waspada=None, thr_awas=None, dashboard kembali ke mode observasi.)
        thr_waspada=round(1.10 + LAT_SERIBU, 3), thr_awas=round(1.30 + LAT_SERIBU, 3),
        thr_resmi=False, audio=False,
        stale_min=90, gap_min=90, valid=(0.0, 2.5),
        gauge=(0.8, 2.5),   # sesuaikan dengan min/max prediksi Kep. Seribu
        web_url=None,
        sumber_prediksi="Analisis harmonik (UTide) data AWS Maritim Kep. Seribu tahun 2026.",
        sumber_obs=("AWS Maritim Kepulauan Seribu (BMKG)",),
        lat_offset=LAT_SERIBU,
        lat=-5.745, lon=106.614,
    ),
    "patimban": Station(
        key="patimban",
        nama="Patimban",
        judul="Water Level Monitoring",
        prediksi_candidates=(
            "data/patimban/prediksi_pasut_patimban_2026.xlsx",
            "prediksi_pasut_patimban_2026.xlsx",
        ),
        obs=(
            ObsSource("aws", "AWS Patimban", "AWS",
                      "data/patimban/history_aws_patimban.csv", "#F472B6", "Patimban.csv"),
        ),
        # Ambang belum ditetapkan: dashboard memakai mode observasi saja.
        thr_waspada=None, thr_awas=None,
        thr_resmi=False, audio=False,
        stale_min=90, gap_min=90, valid=(-0.5, 2.5),   # samakan dengan VMIN/VMAX di scraper_patimban.py
        gauge=(-0.2, 2.2),   # SEMENTARA: sesuaikan dengan min/max prediksi Patimban
        web_url=None,
        sumber_prediksi="Analisis harmonik (UTide) data AWS Maritim Patimban.",
        sumber_obs=("AWS Maritim Patimban (BMKG)",),
        lat_offset=None,     # isi bila offset LAT sudah ada; None = opsi LAT nonaktif
        lat=-6.240, lon=107.908,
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
    # Level netral: dipakai stasiun yang ambangnya belum ditetapkan (bukan bagian dari LEVEL_ORDER)
    "netral": {"label": "OBSERVASI", "color": "#93A9C1", "ink": "#08182A", "soft": "rgba(147,169,193,.14)"},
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
/* Tombol buka-sidebar ada di dalam header: wajib tetap terlihat */
[data-testid="stExpandSidebarButton"],[data-testid="stSidebarCollapsedControl"],[data-testid="collapsedControl"],
[data-testid="stExpandSidebarButton"] *,[data-testid="stSidebarCollapsedControl"] *,[data-testid="collapsedControl"] *{
  visibility:visible!important}
[data-testid="stExpandSidebarButton"],[data-testid="stSidebarCollapsedControl"],[data-testid="collapsedControl"]{
  color:var(--text)}
.block-container{max-width:none;padding:1.8rem 1.4rem .6rem}
[data-testid="stVerticalBlock"]{gap:.55rem}
/* Streamlit memberi margin-bottom negatif pada markdown: hapus agar blok HTML tidak saling menimpa */
[data-testid="stMarkdown"],[data-testid="stMarkdownContainer"],.stMarkdown{margin-bottom:0!important}
.stApp label,.stApp [data-testid="stWidgetLabel"] p{color:var(--muted)}

/* Sidebar */
[data-testid="stSidebar"]{background:var(--rail);border-right:1px solid var(--line)}
[data-testid="stSidebarHeader"]{padding:.7rem 1rem .1rem;height:auto}
[data-testid="stSidebarUserContent"]{padding:.2rem 1rem 1rem}
[data-testid="stSidebar"] [data-testid="stVerticalBlock"]{gap:.4rem}
.rb{display:flex;gap:11px;align-items:center;margin:0 0 6px}
.rm{width:40px;height:40px;border-radius:9px;background:#fff;display:grid;place-items:center;flex:none}
.rm img{max-width:32px;max-height:32px;width:auto;height:auto;object-fit:contain}
.rt{font:600 15px/1.2 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.rh{font:600 12px 'Barlow',sans-serif;color:var(--muted);margin:8px 0 2px 2px;letter-spacing:.03em;text-transform:uppercase}
.stn{border:1px solid var(--line);background:var(--panel);border-radius:9px;padding:8px 12px}
.stn.on{border-color:var(--sea);box-shadow:inset 3px 0 0 var(--sea)}
.sn{display:flex;justify-content:space-between;align-items:center;font-weight:600;font-size:14px}
.sr{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-top:1px}
.sv{font:600 22px/1.2 'Barlow Semi Condensed',sans-serif}
.sv small{font:500 12px 'Barlow',sans-serif;color:var(--muted);margin-left:3px}
.sm{font-size:11px;color:var(--muted);text-align:right}
.lv{font-size:11px;font-weight:700;letter-spacing:.05em;border-radius:4px;padding:2px 7px;color:var(--lvi);background:var(--lv)}
.thr{display:flex;gap:8px;flex-wrap:wrap}
.thr span{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--text);background:var(--panel);
  border:1px solid var(--line);border-radius:6px;padding:4px 8px}
.thr i{display:inline-block;width:9px;height:9px;border-radius:2px}
.note{font-size:12px;color:var(--muted);line-height:1.45;margin-top:4px}
.note b{color:var(--text);font-weight:600}
.side-foot{margin-top:8px;padding-top:8px;border-top:1px solid var(--line);font-size:11px;color:var(--muted);line-height:1.45}

/* Widget */
.stButton>button,.stDownloadButton>button,.stLinkButton>a{border-radius:8px;border:1px solid var(--line);
  background:var(--panel);color:var(--text);font-weight:500;min-height:2.3rem;padding:.2rem .6rem}
.stButton>button:hover,.stDownloadButton>button:hover,.stLinkButton>a:hover{border-color:var(--sea);color:var(--sea)}
[data-testid="stExpander"]{background:var(--panel);border:1px solid var(--line);border-radius:9px}
[data-testid="stVerticalBlockBorderWrapper"]{background:var(--panel);border-radius:12px;border-color:var(--line)}

/* Header */
.mh{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap}
.mt{font:700 26px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.ms{color:var(--muted);font-size:13px;margin-top:2px}
.mp{font-size:13px;color:var(--muted);display:flex;align-items:center;gap:8px}
.live{width:8px;height:8px;border-radius:50%;background:var(--aman);display:inline-block;animation:pulse 2s ease-out infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(52,211,153,.5)}100%{box-shadow:0 0 0 8px rgba(52,211,153,0)}}
@media (prefers-reduced-motion:reduce){.live{animation:none}}

/* Hero (satu baris): mistar | pembacaan | kartu */
.hero{display:grid;grid-template-columns:196px minmax(400px,1.2fr) minmax(330px,1.1fr);gap:22px;align-items:center;
  background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 20px}
.staff{position:relative;width:196px;height:196px}
.staff__in{position:absolute;left:0;right:0;top:9px;bottom:9px}
.staff__bar{position:absolute;left:58px;width:26px;top:0;bottom:0;border-radius:4px;background:#183049;overflow:hidden}
.staff__z{position:absolute;left:0;right:0}
.staff__tick{position:absolute;left:0;width:50px;text-align:right;font-size:11px;color:var(--muted);transform:translateY(-50%)}
.staff__thr{position:absolute;left:90px;font-size:11px;font-weight:600;white-space:nowrap;transform:translateY(-50%);
  background:var(--panel);padding:0 3px;z-index:2}
.staff__pred{position:absolute;border-top:2px dashed var(--text)}
.staff__ptr{position:absolute;width:0;height:0;border-top:4px solid transparent;border-bottom:4px solid transparent;border-right:7px solid var(--text);transform:translateY(-50%)}
.staff__cap{position:absolute;left:0;right:0;top:0;height:3px;z-index:2}
.staff__plab{position:absolute;font-size:11px;font-weight:600;color:var(--text);transform:translateY(-50%)}

.rd{display:flex;flex-direction:column;justify-content:center;gap:7px;min-width:0}
.rl{font-size:13px;color:var(--muted)}
.big{font:700 54px/1 'Barlow Semi Condensed',sans-serif;letter-spacing:-.01em;color:var(--text)}
.big small{font:500 20px 'Barlow',sans-serif;color:var(--muted);margin-left:6px;letter-spacing:0}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.bd{background:var(--lv);color:var(--lvi);font:700 14px 'Barlow Semi Condensed',sans-serif;letter-spacing:.06em;padding:5px 11px;border-radius:5px}
.dl{font-weight:600;font-size:13px}
.dl.up{color:#FCA5A5}.dl.down{color:#6EE7B7}.dl.flat{color:var(--muted)}
.meta{font-size:12px;color:var(--muted)}
.tag{background:rgba(251,191,36,.16);color:#FCD34D;border-radius:4px;padding:1px 7px;font-weight:600;font-size:12px}
.pot{background:var(--lvs);color:var(--lvt);border:1px solid var(--lv);border-radius:6px;padding:6px 10px;font-size:13px;font-weight:500;line-height:1.35}
.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
.tile{background:var(--rail);border:1px solid var(--line);border-radius:8px;padding:8px 11px}
.tk{font-size:12px;color:var(--muted);display:flex;gap:6px;align-items:center;white-space:nowrap}
.tk i{width:9px;height:9px;border-radius:50%;display:inline-block;flex:none}
.tv{font:600 21px/1.2 'Barlow Semi Condensed',sans-serif;margin-top:1px;color:var(--text);white-space:nowrap}
.tv small{font:500 12px 'Barlow',sans-serif;color:var(--muted);margin-left:3px}

/* Grafik */
.chh{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}
.ct{font:600 17px 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.ct small{font:400 12px 'Barlow',sans-serif;color:var(--muted);margin-left:10px}
.key{display:flex;gap:16px;flex-wrap:wrap;font-size:12px;color:var(--muted)}
.key i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}

/* Puncak */
.pkc{display:flex;flex-direction:column;gap:8px}
.pc{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:9px 14px;
  display:flex;justify-content:space-between;align-items:center;gap:10px}
.pd{font-size:12px;color:var(--muted)}
.pv{font:600 25px/1.1 'Barlow Semi Condensed',sans-serif;margin-top:1px;color:var(--text)}
.pv small{font:500 12px 'Barlow',sans-serif;color:var(--muted);margin-left:3px}
.pe{font-size:12px;color:var(--muted);margin-top:4px;text-align:right}

/* Verifikasi bulanan (sidebar) */
.acm{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:8px 12px;margin-top:2px}
.acm__h{display:flex;justify-content:space-between;align-items:center;font-weight:600;font-size:13px;color:var(--text)}
.acm__h small{color:var(--muted);font-weight:400;font-size:11px}
.acm__h i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px}
.acm__m{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:2px}
.acm__big{font:600 30px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.acm__big small{font:500 13px 'Barlow',sans-serif;color:var(--muted);margin-left:2px}
.acm__s{font-size:12px;color:var(--muted);text-align:right;line-height:1.35}
.acm__s b{color:var(--text);font-weight:600}
.acm__bar{height:4px;background:#183049;border-radius:2px;margin-top:5px;overflow:hidden}
.acm__bar div{height:100%;border-radius:2px}
.acm--empty{font-size:12px;color:var(--muted);line-height:1.4;margin-top:4px}

/* Fase bulan (di samping angka TMA) — inline SVG regolith alami & cahaya terarah mengikuti bukaan bulan */
.rd__top{display:flex;justify-content:flex-start;align-items:center;gap:44px;flex-wrap:wrap}
.mw{display:flex;gap:18px;align-items:center}
.mw__t{display:flex;flex-direction:column;gap:4px;min-width:0}
.mw__n{font:600 20px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.mw__s{font-size:12px;color:var(--muted)}
.mw__tide{align-self:flex-start;font-size:12px;font-weight:600;padding:2px 9px;border-radius:5px}
.mw__nx{font-size:12px;color:var(--muted);line-height:1.35}
.mw__nx b{color:var(--text);font-weight:600}
.moon-wrap{position:relative;width:104px;height:104px;flex:none}
.moon-wrap--lit{animation:breathe 7s ease-in-out infinite}
.moon__svg{position:absolute;left:-44px;top:-44px;width:192px;height:192px;display:block;pointer-events:none}
@keyframes breathe{0%,100%{filter:brightness(1)}50%{filter:brightness(1.06)}}
@media (prefers-reduced-motion:reduce){.moon-wrap--lit{animation:none}}

/* Faktor astronomis (di samping fase bulan) */
.as{flex:1 1 340px;min-width:320px;max-width:600px;align-self:stretch;display:flex;flex-direction:column;
  justify-content:center;gap:5px;border-left:1px solid var(--line);padding-left:26px}
.as__h{display:flex;justify-content:space-between;align-items:center;gap:8px;font:600 12px 'Barlow',sans-serif;
  color:var(--muted);letter-spacing:.03em;text-transform:uppercase}
.as__chip{font:700 11px 'Barlow',sans-serif;letter-spacing:.04em;padding:2px 8px;border-radius:5px;
  background:rgba(251,191,36,.16);color:#FCD34D;text-transform:none}
.as__d{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.as__v{font:600 26px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text);white-space:nowrap}
.as__v small{font:500 12px 'Barlow',sans-serif;color:var(--muted);margin-left:4px}
.as__t{font-size:12px;color:var(--muted)}
.as__bar{position:relative;height:4px;border-radius:2px;background:linear-gradient(90deg,var(--sea),#2A4666 55%,#516983)}
.as__bar i{position:absolute;top:50%;width:11px;height:11px;border-radius:50%;background:var(--text);
  border:2px solid var(--panel);transform:translate(-50%,-50%);box-sizing:border-box}
.as__ends{display:flex;justify-content:space-between;font-size:10px;color:var(--muted);margin-top:3px}
.as__g{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:2px}
.as__c{background:var(--rail);border:1px solid var(--line);border-radius:8px;padding:5px 9px;min-width:0}
.as__k{font-size:11px;color:var(--muted);white-space:nowrap}
.as__n{font:600 15px/1.25 'Barlow Semi Condensed',sans-serif;color:var(--text);white-space:nowrap}
.as__s{font-size:11px;color:var(--muted);line-height:1.3}
.as__s.w{color:#FCD34D;font-weight:600}

@media (max-width:2100px){
  .hero{grid-template-columns:196px 1fr}
  .tiles{grid-column:1 / -1;grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
}
@media (max-width:900px){
  .hero{grid-template-columns:1fr}.staff{margin:0 auto}.big{font-size:48px}.tiles{grid-column:auto}
  .block-container{padding:1.8rem 1rem 1rem}.mt{font-size:21px}
  .as{border-left:0;padding-left:0;max-width:none}
}
"""


def water_anim_css() -> str:
    """Animasi air untuk grafik Plotly. Trace diberi `uid` (waterfill*/waterripple*) sehingga SVG-nya
    mendapat class 'trace<uid>' dan bisa disasar CSS. Hanya tampilan; data dan hover tidak tersentuh."""
    if not WATER_ANIMATE:
        return ""
    t = WATER_ANIM_SECONDS
    layers_css, layers_sel = "", ""
    for i, (_off, _alpha, dash, mult, dirn) in enumerate(WATER_LAYERS):
        total = sum(float(x) for x in dash.split())
        layers_css += (f'[class*="tracewaterlayer{i}"] .js-line{{stroke-dasharray:{dash};'
                       f'animation:wflow{i} {t * mult:.1f}s linear infinite}}'
                       f'@keyframes wflow{i}{{to{{stroke-dashoffset:{-dirn * total:g}}}}}')
        layers_sel += f',[class*="tracewaterlayer{i}"] .js-line'
    return (
        '[class*="tracewaterfill"] .js-fill{'
        f'animation:wbreathe {t * 1.6:.1f}s ease-in-out infinite}}'
        '[class*="tracewaterripple"] .js-line{'
        f'stroke-dasharray:10 46 4 30 16 62;animation:wflow {t:.1f}s linear infinite}}'
        '@keyframes wbreathe{0%,100%{opacity:.78;filter:brightness(.92)}50%{opacity:1;filter:brightness(1.18)}}'
        '@keyframes wflow{to{stroke-dashoffset:-168}}'
        + layers_css
        + '@media (prefers-reduced-motion:reduce){'
        '[class*="tracewaterfill"] .js-fill,[class*="tracewaterripple"] .js-line' + layers_sel
        + '{animation:none}}'
    )


def staff_water_css() -> str:
    """Efek air di mistar pasut (CSS murni, tanpa JS dan tanpa perhitungan tambahan):
    badan air bergradasi + dua lapis gelombang sinus di permukaan yang bergeser berlawanan arah.
    Gelombang = SVG mini (data URI) yang diulang horizontal; loop mulus karena animasi bergeser tepat satu periode."""
    if not STAFF_WATER:
        return ""
    wr, wg, wb = WATER_COLOR
    dr, dg, db = WATER_DEEP_COLOR
    w, h = STAFF_WAVE_W, STAFF_WAVE_H
    mid, c1 = h / 2, w / 4

    def wave(rgb: tuple[int, int, int], alpha: float) -> str:
        r, g, b = rgb
        svg = (f"<svg xmlns='http://www.w3.org/2000/svg' width='{w}' height='{h}' viewBox='0 0 {w} {h}'>"
               f"<path d='M0 {mid:g} Q{c1:g} 0 {w / 2:g} {mid:g} T{w} {mid:g} V{h} H0 Z' "
               f"fill='rgb({r},{g},{b})' fill-opacity='{alpha}'/></svg>")
        return 'url("data:image/svg+xml,' + svg.replace("<", "%3C").replace(">", "%3E") + '")'

    css = (
        ".staff__water{position:absolute;bottom:0;"
        f"background:linear-gradient(180deg,rgba({wr},{wg},{wb},.8),"
        f"rgba({dr},{dg},{db},.55) 40%,rgba({dr},{dg},{db},.25))}}"
        ".staff__water::before,.staff__water::after{content:'';position:absolute;left:0;right:0;"
        f"height:{h}px;background-repeat:repeat-x;background-size:{w}px {h}px}}"
        f".staff__water::before{{top:-{h - 2}px;background-image:{wave((210, 242, 255), 0.55)}}}"
        f".staff__water::after{{top:-{h - 4}px;background-image:{wave((wr, wg, wb), 0.9)};"
        f"background-position-x:{w // 2}px}}"
    )
    if WATER_ANIMATE:
        t = WATER_ANIM_SECONDS
        css += (
            f".staff__water{{animation:swbreathe {t * 1.6:.1f}s ease-in-out infinite}}"
            f".staff__water::before{{animation:swwavea {t * 2.4:.1f}s linear infinite}}"
            f".staff__water::after{{animation:swwaveb {t * 3.2:.1f}s linear infinite}}"
            "@keyframes swbreathe{0%,100%{opacity:.85}50%{opacity:1}}"
            f"@keyframes swwavea{{from{{background-position-x:0}}to{{background-position-x:-{w}px}}}}"
            f"@keyframes swwaveb{{from{{background-position-x:{w // 2}px}}"
            f"to{{background-position-x:{w // 2 + w}px}}}}"
            "@media (prefers-reduced-motion:reduce){"
            ".staff__water,.staff__water::before,.staff__water::after{animation:none}}"
        )
    return css


def inject_css() -> None:
    root = ":root{" + "".join(f"--{k}:{v};" for k, v in COLORS.items()) + "}"
    st.markdown(f"<style>{FONT_IMPORT}{root}{CSS}{water_anim_css()}{staff_water_css()}</style>",
                unsafe_allow_html=True)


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


def has_thr(stn: Station) -> bool:
    """True bila ambang waspada DAN awas sudah ditetapkan untuk stasiun ini."""
    return stn.thr_waspada is not None and stn.thr_awas is not None


def classify(value: Optional[float], stn: Station) -> Optional[str]:
    if value is None or pd.isna(value) or not has_thr(stn):
        return None
    if value >= stn.thr_awas:
        return "awas"
    if value >= stn.thr_waspada:
        return "waspada"
    return "aman"


def highest(levels: list[Optional[str]]) -> str:
    valid = [lv for lv in levels if lv]
    return max(valid, key=LEVEL_ORDER.index) if valid else "aman"


def with_datum(stn: Station, mode: str) -> Station:
    """Salinan stasiun yang dikonversi ke datum LAT bila dipilih (ambang dan mistar ikut digeser)."""
    if mode != DATUM_LAT:
        return stn
    off = stn.lat_offset
    if off is None:
        return replace(stn, datum="Sensor (LAT belum tersedia)")
    return replace(
        stn, shift=off, datum="LAT (perkiraan)",
        thr_waspada=None if stn.thr_waspada is None else stn.thr_waspada - off,
        thr_awas=None if stn.thr_awas is None else stn.thr_awas - off,
        gauge=(stn.gauge[0] - off, stn.gauge[1] - off),
    )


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
# PATCH BULAN REALISTIK
# Cara pakai:
#  1) HAPUS fungsi lama `moon_disc_html` dan `moon_widget_html` di app_pasut.py
#  2) Tempel SELURUH isi file ini di posisi yang sama (setelah `_lit_phase_path`)
#  3) `_lit_phase_path`, `moon_info`, `_moon_topocentric_state` TIDAK diubah
# Peta permukaan memakai koordinat selenografis asli (lon + timur, lat + utara),
# diproyeksikan ortografis dengan libration optik (Meeus bab 53), lalu diputar
# sesuai sudut langit stasiun (rot_tex dari kode lama).
# =========================================================================

# (lon, lat, setengah-lebar lon, setengah-tinggi lat, seed) dalam derajat selenografis
_MOON_MARIA = [
    (59.0, 17.0, 9.0, 6.0, 1.0),      # Mare Crisium
    (18.0, 28.0, 11.0, 10.0, 2.0),    # Mare Serenitatis
    (31.0, 8.0, 14.0, 9.0, 3.0),      # Mare Tranquillitatis
    (22.0, 13.0, 6.0, 6.0, 4.0),      # (sambungan Tranquillitatis ke Serenitatis)
    (51.0, -4.0, 8.0, 12.0, 5.0),     # Mare Fecunditatis
    (34.0, -15.0, 5.0, 5.0, 6.0),     # Mare Nectaris
    (-17.0, 35.0, 17.0, 15.0, 7.0),   # Mare Imbrium
    (0.0, 57.0, 40.0, 3.5, 8.0),      # Mare Frigoris
    (-45.0, 22.0, 18.0, 22.0, 9.0),   # Oceanus Procellarum
    (-58.0, 2.0, 10.0, 10.0, 11.0),   # Procellarum bagian selatan
    (-39.0, -24.0, 6.0, 6.0, 12.0),   # Mare Humorum
    (-15.0, -21.0, 12.0, 9.0, 13.0),  # Mare Nubium
    (-23.0, -10.0, 6.0, 5.0, 14.0),   # Mare Cognitum
    (3.0, 13.0, 5.0, 5.0, 15.0),      # Mare Vaporum
    (-8.0, 11.0, 6.0, 5.0, 16.0),     # Sinus Aestuum
    (0.0, 2.0, 5.0, 4.0, 17.0),       # Sinus Medii
    (87.0, 2.0, 5.0, 4.0, 18.0),      # Mare Smythii
    (86.0, 13.0, 4.0, 3.5, 19.0),     # Mare Marginis
]
# (lon, lat, radius derajat, kecerlangan 0-1)
_MOON_CRATERS_BRIGHT = [
    (-11.4, -43.3, 2.4, 1.00),   # Tycho
    (-20.0, 9.7, 2.2, 0.90),     # Copernicus
    (-38.0, 8.1, 1.7, 0.75),     # Kepler
    (-47.4, 23.7, 1.6, 0.95),    # Aristarchus
    (61.0, -8.9, 2.2, 0.55),     # Langrenus
    (60.4, -25.0, 2.4, 0.45),    # Petavius
    (26.4, -11.4, 2.0, 0.55),    # Theophilus
    (-14.4, -58.4, 3.5, 0.40),   # Clavius
    (-3.0, -14.0, 1.6, 0.40),    # Ptolemaeus area
    (-9.5, 24.0, 1.5, 0.50),     # Eratosthenes
]
_MOON_CRATERS_DARK = [
    (-9.4, 51.6, 2.6),           # Plato
    (-68.5, -5.2, 3.0),          # Grimaldi
    (-60.0, 33.0, 2.0),          # Reiner/Oceanus patch
]
# (lon, lat, panjang sinar [derajat], azimut [derajat])
_MOON_RAYS_TYCHO = [(0, 38), (22, 26), (48, 44), (75, 30), (100, 22), (130, 36), (160, 24),
                    (185, 40), (210, 28), (240, 34), (270, 20), (300, 42), (330, 30)]
_MOON_RAYS_COPERNICUS = [(10, 9), (60, 12), (110, 8), (150, 11), (200, 9), (250, 12), (300, 8), (340, 11)]


def _moon_libration(utc: datetime) -> tuple[float, float]:
    """Libration optik (l, b) dalam derajat = lon & lat selenografis titik sub-bumi (Meeus bab 53)."""
    _, _, lon_ecl, lat_ecl, _, T, _ = _moon_equatorial_full(utc)
    _, _, _, _, _, F, _ = _moon_args(utc)
    om = math.radians(125.0445479 - 1934.1362891 * T)
    inc = math.radians(1.54242)
    W = lon_ecl - om
    A = math.atan2(math.sin(W) * math.cos(lat_ecl) * math.cos(inc) - math.sin(lat_ecl) * math.sin(inc),
                   math.cos(W) * math.cos(lat_ecl))
    l = ((math.degrees(A) - F + 180.0) % 360.0) - 180.0
    b = math.degrees(math.asin(max(-1.0, min(1.0,
        -math.sin(W) * math.cos(lat_ecl) * math.sin(inc) + math.sin(lat_ecl) * math.cos(inc)))))
    return l, b


def _moon_proj(lon: float, lat: float, l0: float, b0: float) -> tuple[float, float, float]:
    """Proyeksi ortografis titik (lon, lat) ke piringan 104x104 (pusat 52,52; utara di atas, timur di kanan).
    Titik di sisi jauh dijepit ke tepi piringan (cosc = 0)."""
    lam, phi, b = math.radians(lon - l0), math.radians(lat), math.radians(b0)
    cosc = math.sin(phi) * math.sin(b) + math.cos(phi) * math.cos(b) * math.cos(lam)
    x = math.cos(phi) * math.sin(lam)
    y = math.sin(phi) * math.cos(b) - math.cos(phi) * math.sin(b) * math.cos(lam)
    if cosc < 0:
        n = math.hypot(x, y) or 1.0
        x, y, cosc = x / n, y / n, 0.0
    return 52.0 + 52.0 * x, 52.0 - 52.0 * y, cosc


def _mare_path(lon: float, lat: float, a: float, b: float, seed: float,
               l0: float, b0: float, n: int = 44) -> Optional[str]:
    pts, vis = [], 0.0
    for i in range(n):
        th = 2 * math.pi * i / n
        k = (1 + 0.13 * math.sin(3 * th + seed) + 0.08 * math.sin(5 * th + 2.3 * seed)
             + 0.05 * math.sin(7 * th + 0.7 * seed))
        x, y, c = _moon_proj(lon + a * k * math.cos(th), lat + b * k * math.sin(th), l0, b0)
        pts.append((x, y))
        vis = max(vis, c)
    if vis <= 0.02:
        return None                      # seluruhnya di sisi jauh
    return "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in pts) + " Z"


def _moon_surface_svg(l0: float, b0: float) -> str:
    """Lapisan permukaan bulan: maria, kawah, sinar, butiran regolith (north-up, belum diputar)."""
    maria = "".join(f'<path d="{p}"/>' for m in _MOON_MARIA
                    if (p := _mare_path(m[0], m[1], m[2], m[3], m[4], l0, b0)))
    out = (
        # Bercak dataran tinggi (variasi albedo halus)
        '<rect x="0" y="0" width="104" height="104" filter="url(#bmkgMottle)" opacity="0.55"/>'
        # Maria: abu kebiruan, tepi bergerigi alami; opasitas grup agar tumpang tindih tidak menggelap
        '<g filter="url(#bmkgRough)"><g fill="#63625F" opacity="0.66">' + maria + '</g></g>'
    )
    # Sinar (Tycho & Copernicus) digambar di atas maria
    rays = ""
    for (lon0, lat0, plist) in ((-11.4, -43.3, _MOON_RAYS_TYCHO), (-20.0, 9.7, _MOON_RAYS_COPERNICUS)):
        x0, y0, c0 = _moon_proj(lon0, lat0, l0, b0)
        if c0 <= 0.05:
            continue
        for az, ln in plist:
            a = math.radians(az)
            x1, y1, _ = _moon_proj(lon0 + ln * math.sin(a) / max(0.3, math.cos(math.radians(lat0))),
                                   lat0 + ln * math.cos(a), l0, b0)
            rays += f'<line x1="{x0:.1f}" y1="{y0:.1f}" x2="{x1:.1f}" y2="{y1:.1f}"/>'
    out += ('<g stroke="#F4F1EA" stroke-opacity="0.20" stroke-width="0.9" stroke-linecap="round" '
            f'filter="url(#bmkgRayBlur)">{rays}</g>')
    # Kawah gelap
    dark = ""
    for lon, lat, rd in _MOON_CRATERS_DARK:
        x, y, c = _moon_proj(lon, lat, l0, b0)
        if c > 0.08:
            r = 52 * math.radians(rd)
            dark += f'<ellipse cx="{x:.1f}" cy="{y:.1f}" rx="{r * (0.45 + 0.55 * c):.2f}" ry="{r:.2f}" ' \
                    f'transform="rotate({math.degrees(math.atan2(y - 52, x - 52)):.0f} {x:.1f} {y:.1f})"/>'
    out += f'<g fill="#4F4D4A" opacity="0.55" filter="url(#bmkgMareFine)">{dark}</g>'
    # Kawah terang
    bright = ""
    for lon, lat, rd, br in _MOON_CRATERS_BRIGHT:
        x, y, c = _moon_proj(lon, lat, l0, b0)
        if c > 0.08:
            r = 52 * math.radians(rd) * (0.5 + 0.5 * c)
            bright += (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r * 2.4:.2f}" fill="url(#bmkgRayGlow)" opacity="{br:.2f}"/>'
                       f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{max(0.5, r * 0.55):.2f}" fill="#FFFDF8" '
                       f'opacity="{0.35 + 0.5 * br:.2f}"/>')
    out += bright
    # Butiran halus regolith
    out += '<rect x="0" y="0" width="104" height="104" filter="url(#bmkgGrain)" opacity="0.40"/>'
    return out


def moon_disc_html(info: dict) -> str:
    """Piringan bulan inline SVG:
    - Permukaan dari koordinat selenografis nyata + libration, diputar sesuai langit stasiun.
    - Terminator memotong permukaan tepat sesuai fraksi iluminasi.
    - Glow hanya keluar dari bagian yang bersinar; saat bulan baru = tanpa cahaya."""
    f = max(0.0, min(1.0, float(info["illum"])))
    rot_lit, rot_tex = info["rot_lit"], info["rot_tex"]
    l0, b0 = info.get("lib_l", 0.0), info.get("lib_b", 0.0)
    lit_path = _lit_phase_path(f, 52.0)
    tex = _moon_surface_svg(l0, b0)

    if f <= 0.015 or not lit_path:
        glow_op, glow_layer = 0.0, ""
    else:
        glow_op = min(0.90, ((f - 0.015) / 0.985) ** 0.85 * 0.85)
        glow_layer = (f'<g transform="rotate({rot_lit:.1f} 52 52)" filter="url(#bmkgMoonGlow)" '
                      f'opacity="{glow_op:.3f}"><path d="{lit_path}" fill="#EFEBE0"/></g>')

    if lit_path:
        lit_layer = (
            f'<g mask="url(#bmkgMoonPhaseMask)">'
            f'<circle cx="52" cy="52" r="52" fill="url(#bmkgRegolith)"/>'
            f'<g transform="rotate({rot_tex:.1f} 52 52)">{tex}</g>'
            f'<g transform="rotate({rot_lit:.1f} 52 52)">'
            f'<circle cx="52" cy="52" r="52" fill="url(#bmkgSunShade)"/>'
            f'<circle cx="52" cy="52" r="52" fill="url(#bmkgLimb)"/>'
            f'</g></g>'
        )
    else:
        lit_layer = ""

    lokasi, arah = info.get("lokasi", "Jakarta"), info.get("arah", "")
    ket_langit = (f"ketinggian {info['alt']:.0f}° ({arah}) di atas horizon {lokasi}"
                  if info["alt"] >= 0 else f"{abs(info['alt']):.0f}° ({arah}) di bawah horizon {lokasi}")
    label = f"{info['nama']}, iluminasi {f * 100:.0f}%, {ket_langit}"
    wrap_cls = "moon-wrap moon-wrap--lit" if glow_op > 0 else "moon-wrap"

    svg = (
        f'<svg class="moon__svg" viewBox="-44 -44 192 192" aria-hidden="true">'
        f'<defs>'
        f'<clipPath id="bmkgMoonDisc"><circle cx="52" cy="52" r="52"/></clipPath>'
        f'<filter id="bmkgMoonGlow" x="-60%" y="-60%" width="220%" height="220%">'
        f'<feGaussianBlur in="SourceGraphic" stdDeviation="5" result="b1"/>'
        f'<feGaussianBlur in="SourceGraphic" stdDeviation="12" result="b2"/>'
        f'<feGaussianBlur in="SourceGraphic" stdDeviation="21" result="b3"/>'
        f'<feMerge><feMergeNode in="b3"/><feMergeNode in="b2"/><feMergeNode in="b1"/></feMerge></filter>'
        f'<filter id="bmkgTermBlur" x="-15%" y="-15%" width="130%" height="130%">'
        f'<feGaussianBlur stdDeviation="1.35"/></filter>'
        # Tepi maria bergerigi alami: turbulensi menggeser tepi, lalu sedikit dikaburkan
        f'<filter id="bmkgRough" x="-8%" y="-8%" width="116%" height="116%">'
        f'<feTurbulence type="fractalNoise" baseFrequency="0.075" numOctaves="3" seed="4" result="n"/>'
        f'<feDisplacementMap in="SourceGraphic" in2="n" scale="4.5" xChannelSelector="R" yChannelSelector="G" result="d"/>'
        f'<feGaussianBlur in="d" stdDeviation="0.95"/></filter>'
        f'<filter id="bmkgMareFine" x="-15%" y="-15%" width="130%" height="130%">'
        f'<feGaussianBlur stdDeviation="0.8"/></filter>'
        f'<filter id="bmkgRayBlur" x="-10%" y="-10%" width="120%" height="120%">'
        f'<feGaussianBlur stdDeviation="0.55"/></filter>'
        # Bercak albedo skala sedang (dataran tinggi tidak rata)
        f'<filter id="bmkgMottle" x="0" y="0" width="100%" height="100%">'
        f'<feTurbulence type="fractalNoise" baseFrequency="0.045" numOctaves="4" seed="11"/>'
        f'<feColorMatrix type="matrix" values="0 0 0 0 0.30  0 0 0 0 0.29  0 0 0 0 0.28  1.3 0 0 0 -0.52"/></filter>'
        # Butiran regolith halus
        f'<filter id="bmkgGrain" x="0" y="0" width="100%" height="100%">'
        f'<feTurbulence type="fractalNoise" baseFrequency="0.65" numOctaves="2" seed="7"/>'
        f'<feColorMatrix type="matrix" values="0 0 0 0 0.20  0 0 0 0 0.19  0 0 0 0 0.18  1.1 0 0 0 -0.42"/></filter>'
        f'<mask id="bmkgMoonPhaseMask" maskUnits="userSpaceOnUse" x="0" y="0" width="104" height="104">'
        f'<rect x="0" y="0" width="104" height="104" fill="#000"/>'
        f'<g transform="rotate({rot_lit:.1f} 52 52)" filter="url(#bmkgTermBlur)">'
        f'<path d="{lit_path}" fill="#fff"/></g></mask>'
        f'<radialGradient id="bmkgEarthshine" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="#1A3254"/><stop offset="72%" stop-color="#0D1E36"/>'
        f'<stop offset="100%" stop-color="#081324"/></radialGradient>'
        # Dataran tinggi: abu netral terang, sedikit hangat di tengah
        f'<radialGradient id="bmkgRegolith" cx="46%" cy="44%" r="56%">'
        f'<stop offset="0%" stop-color="#D4D0C6"/><stop offset="60%" stop-color="#C3BFB5"/>'
        f'<stop offset="100%" stop-color="#A29E94"/></radialGradient>'
        f'<radialGradient id="bmkgSunShade" cx="80%" cy="50%" r="68%">'
        f'<stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.16"/>'
        f'<stop offset="55%" stop-color="#FFFFFF" stop-opacity="0.04"/>'
        f'<stop offset="100%" stop-color="#1E1D1B" stop-opacity="0.14"/></radialGradient>'
        f'<radialGradient id="bmkgLimb" cx="62%" cy="50%" r="54%">'
        f'<stop offset="72%" stop-color="#0A1220" stop-opacity="0"/>'
        f'<stop offset="92%" stop-color="#0A1220" stop-opacity="0.16"/>'
        f'<stop offset="100%" stop-color="#070E1A" stop-opacity="0.36"/></radialGradient>'
        f'<radialGradient id="bmkgRayGlow">'
        f'<stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.50"/>'
        f'<stop offset="45%" stop-color="#FFFFFF" stop-opacity="0.16"/>'
        f'<stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/></radialGradient>'
        f'</defs>'
        f'{glow_layer}'
        f'<g clip-path="url(#bmkgMoonDisc)">'
        f'<circle cx="52" cy="52" r="52" fill="url(#bmkgEarthshine)"/>'
        f'<g transform="rotate({rot_tex:.1f} 52 52)" opacity="0.12">{tex}</g>'
        f'{lit_layer}'
        f'</g></svg>'
    )
    return f'<div class="{wrap_cls}" role="img" aria-label="{label}" title="{label}">{svg}</div>'


def moon_widget_html(now: datetime, stn: Optional[Station] = None) -> str:
    mi = moon_info(now, stn)
    mi["lib_l"], mi["lib_b"] = _moon_libration(now - UTC_OFFSET_WIB)   # libration asli untuk peta permukaan
    chip = {"spring": "background:rgba(251,191,36,.16);color:#FCD34D",
            "neap": "background:rgba(56,189,248,.14);color:#7DD3FC",
            "mid": "background:rgba(147,169,193,.14);color:#93A9C1"}[mi["tide_key"]]

    def fmt(dt: datetime) -> str:
        return f"{dt:%d} {BULAN_SINGKAT[dt.month - 1]}, {dt:%H:%M}"

    return (
        f'<div class="mw">{moon_disc_html(mi)}<div class="mw__t">'
        f'<div class="mw__n">{mi["nama"]}</div>'
        f'<div class="mw__s">Iluminasi {mi["illum"] * 100:.0f}%, umur {mi["umur"]:.1f} hari</div>'
        f'<div class="mw__tide" style="{chip}">{mi["tide"]}</div>'
        f'<div class="mw__nx">Bulan baru <b>{fmt(mi["next_new"])}</b><br>Purnama <b>{fmt(mi["next_full"])}</b></div>'
        f'</div></div>'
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


def _empty_history() -> pd.DataFrame:
    """DataFrame kosong dengan dtype benar (datetime64 + float), supaya .dt dan perbandingan waktu tidak error."""
    return pd.DataFrame({"waktu": pd.Series(dtype="datetime64[ns]"), "nilai": pd.Series(dtype="float64")})


def load_history(src: ObsSource, stn: Station, raw: bool = False) -> pd.DataFrame:
    """raw=True: datum sensor asli (dipakai verifikasi). Default: ikut datum tampilan (stn.shift)."""
    if not os.path.exists(src.path):
        return _empty_history()
    d = _read_history(src.path, os.path.getmtime(src.path), stn.valid[0], stn.valid[1])
    if stn.shift and not raw:
        d = d.copy()                      # hasil cache tidak boleh diubah langsung
        d["nilai"] = d["nilai"] - stn.shift
    return d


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


def load_prediction(stn: Station, raw: bool = False) -> tuple[Optional[pd.DataFrame], Optional[str], Optional[str]]:
    path = next((p for p in stn.prediksi_candidates if os.path.exists(p)), None)
    if path is None:
        return None, None, None
    df, t_col, v_col = _read_prediction(path, os.path.getmtime(path))
    if df is not None and stn.shift and not raw:
        df = df.copy()                    # hasil cache tidak boleh diubah langsung
        df[v_col] = df[v_col] - stn.shift
    return df, t_col, v_col


def nearest_value(df: pd.DataFrame, col_t: str, col_v: str, target: datetime,
                  max_gap_hours: float = 3.0) -> Optional[float]:
    i = (df[col_t] - target).abs().idxmin()
    if abs(df.loc[i, col_t] - target) > timedelta(hours=max_gap_hours):
        return None
    return float(df.loc[i, col_v])


# =========================================================================
# 5. SIDEBAR
# =========================================================================
def render_sidebar_top(sekarang: datetime, now: datetime) -> tuple[Station, date, date]:
    """Bagian atas sidebar: logo, pilih stasiun, ringkasan stasiun, rentang waktu."""
    with st.sidebar:
        logo = logo_b64()
        mark = f'<img src="data:image/png;base64,{logo}" alt="BMKG">' if logo else "🌊"
        html(f'<div class="rb"><div class="rm">{mark}</div><div class="rt">BMKG<br>Stasiun Meteorologi Maritim Tanjung Priok</div></div>')

        key = st.selectbox("Pilih stasiun", list(STATIONS), format_func=lambda k: STATIONS[k].nama,
                           label_visibility="collapsed")
        stn_raw = STATIONS[key]

        html('<div class="rh">Datum ketinggian</div>')
        mode = st.radio("Datum ketinggian", [DATUM_SENSOR, DATUM_LAT], horizontal=True, key="datum_mode",
                        label_visibility="collapsed",
                        help="Datum sensor: nol alat, sesuai pembacaan. LAT: muka surutan (nol navigasi), "
                             "dihitung dari pembacaan sensor dikurangi offset stasiun.")
        if mode == DATUM_LAT:
            if stn_raw.lat_offset is None:
                html('<div class="note">LAT belum tersedia untuk stasiun ini, ditampilkan di datum sensor.</div>')
            else:
                html(f'<div class="note">LAT = pembacaan sensor <b>&minus; {stn_raw.lat_offset:.2f} m</b> '
                     f'(perkiraan). Status rob tidak berubah.</div>')
        stn = with_datum(stn_raw, mode)

        # Ringkasan semua stasiun (hanya observasi terakhir, tanpa memuat prediksi); ikut datum terpilih
        cards = ""
        for s in (with_datum(x, mode) for x in STATIONS.values()):
            obs_ok = [(src, o) for src in s.obs if (o := latest_obs(src, s, now)) is not None]
            if not obs_ok:
                lvl = None
            elif has_thr(s):
                lvl = highest([classify(o.value, s) for _, o in obs_ok])
            else:
                lvl = "netral"          # ambang belum ditetapkan: badge netral "OBSERVASI"
            chip = f'<span class="lv" style="{lv_vars(lvl)}">{LEVELS[lvl]["label"]}</span>' if lvl else ""
            if obs_ok:
                src, o = obs_ok[0]
                val = f'{o.value:.2f}<small>m</small>'
                meta = f'{src.short}, obs. {o.waktu:%H:%M}' + (" (tertunda)" if o.stale else "")
            else:
                val, meta = "N/A", "Data observasi tidak tersedia"
            cards += (f'<div class="stn{" on" if s.key == stn.key else ""}"><div class="sn"><span>{s.nama}</span>{chip}</div>'
                      f'<div class="sr"><span class="sv">{val}</span><span class="sm">{meta}</span></div></div>')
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
    return stn, start, end


def accuracy_card(title: str, color: str, metrik: Optional[AkurasiMetrik], pesan_kosong: str) -> str:
    head = f'<div class="acm__h"><span><i style="background:{color}"></i>{title}</span>'
    if metrik is None:
        return f'<div class="acm">{head}</div><div class="acm--empty">{pesan_kosong}</div></div>'
    return (
        f'<div class="acm">{head}<small>{metrik.jumlah_data} jam</small></div>'
        f'<div class="acm__m"><div class="acm__big">{metrik.akurasi:.1f}<small>%</small></div>'
        f'<div class="acm__s">RMSE <b>{metrik.rmse:.2f} m</b><br>MAE <b>{metrik.mae:.2f} m</b></div></div>'
        f'<div class="acm__bar"><div style="width:{min(metrik.akurasi, 100):.1f}%;background:{color}"></div></div></div>'
    )


def render_sidebar_bottom(stn: Station, df_pred: Optional[pd.DataFrame], col_t: Optional[str],
                          col_v: Optional[str], now: datetime) -> None:
    """Bagian bawah sidebar: verifikasi bulanan, ambang, aksi, unduhan, sumber."""
    # Verifikasi SELALU di datum sensor (persen akurasi bergantung pada rata-rata, jadi tidak boleh digeser)
    df_pred, col_t, col_v = load_prediction(stn, raw=True)
    with st.sidebar:
        # --- Verifikasi prediksi bulanan (rumus tidak berubah) ---
        html('<div class="rh">Verifikasi prediksi bulanan</div>')
        if stn.shift:
            html('<div class="note">Dihitung di datum sensor, tidak terpengaruh pilihan LAT.</div>')
        bulan_lalu = now.replace(day=1) - timedelta(days=1)
        years = list(range(2023, now.year + 2))
        idx = years.index(bulan_lalu.year) if bulan_lalu.year in years else 0
        c1, c2 = st.columns([1.5, 1])
        nama_bulan = c1.selectbox("Bulan", NAMA_BULAN_ID, index=bulan_lalu.month - 1, label_visibility="collapsed")
        tahun = c2.selectbox("Tahun", years, index=idx, label_visibility="collapsed")
        bulan = NAMA_BULAN_ID.index(nama_bulan) + 1
        periode = f"{nama_bulan} {tahun}"

        if df_pred is None:
            html(accuracy_card("Akurasi prediksi", COLORS["sea"], None,
                               f"Berkas prediksi {stn.nama} belum tersedia."))
        else:
            pred_h = prepare_hourly_data(df_pred.copy(), col_t, col_v, bulan, tahun)
            cards = ""
            for src in stn.obs:
                obs_h = prepare_hourly_data(load_history(src, stn, raw=True), "waktu", "nilai", bulan, tahun)
                cards += accuracy_card(src.label, src.color, calc_monthly_metrics(pred_h, obs_h),
                                       f"Belum ada data observasi untuk {periode}.")
            html(cards)

        # --- Ambang ---
        if has_thr(stn):
            sementara = "" if stn.thr_resmi else " (sementara)"
            html(
                f"""
                <div class="rh">Ambang status rob{sementara}</div>
                <div class="thr">
                  <span><i style="background:{LEVELS['waspada']['color']}"></i>Waspada {stn.thr_waspada:.2f} m</span>
                  <span><i style="background:{LEVELS['awas']['color']}"></i>Awas {stn.thr_awas:.2f} m</span>
                </div>
                """
            )
            if not stn.thr_resmi:
                html('<div class="note"><b>Ambang belum ditetapkan resmi</b>. '
                     'Sirine nonaktif sampai ambang resmi dipasang.</div>')
            if stn.shift:
                html(f'<div class="note">Ambang dikonversi ke datum LAT (sensor {stn.thr_waspada + stn.shift:.2f} m '
                     f'dan {stn.thr_awas + stn.shift:.2f} m, dikurangi {stn.shift:.2f} m).</div>')
        else:
            html('<div class="rh">Ambang status rob</div>'
                 '<div class="note"><b>Belum ditetapkan.</b> Dashboard menampilkan observasi dan prediksi '
                 'tanpa status rob. Sirine nonaktif.</div>')

        # --- Aksi ---
        bcols = st.columns(2 if stn.web_url else 1)
        if stn.web_url:
            bcols[0].link_button("Web BMKG", stn.web_url, use_container_width=True)
        if bcols[-1].button("Muat ulang", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

        # --- Unduh data (disembunyikan untuk stakeholder; nyalakan lewat ENABLE_DOWNLOAD) ---
        if ENABLE_DOWNLOAD:
            with st.expander("Unduh data"):
                for src in stn.obs:
                    label = f"Data {src.short} (CSV)"
                    if os.path.exists(src.path):
                        with open(src.path, "rb") as f:
                            st.download_button(label, f.read(), src.download_name, mime="text/csv",
                                               use_container_width=True, key=f"dl_{stn.key}_{src.key}")
                    else:
                        st.button(label, disabled=True, use_container_width=True, key=f"na_{stn.key}_{src.key}")

        pk_ui.render_launcher(stn, now, globals())

        with st.expander("Sumber data"):
            obs_list = "".join(f"{x}<br>" for x in stn.sumber_obs)
            html(f'<div class="note"><b>Prediksi</b><br>{stn.sumber_prediksi}<br><br>'
                 f'<b>Observasi real-time</b><br>{obs_list}</div>')

        html(
            """
            <div class="side-foot">
            Diperbarui otomatis tiap 30 menit.<br>
            © 2026 Stasiun Meteorologi Maritim Tanjung Priok<br>
            Dikembangkan oleh E.P. Damanik
            </div>
            """
        )


# =========================================================================
# 6. HEADER
# =========================================================================
def render_header(stn: Station, sekarang: datetime) -> None:
    html(
        f"""
        <div class="mh">
          <div><div class="mt">Monitoring Tinggi Muka Air Real-Time</div>
          <div class="ms">{stn.nama}, {stn.judul} &middot; Datum: {stn.datum}</div></div>
          <div class="mp"><span class="live"></span>Per {fmt_tgl(sekarang)}, {sekarang:%H:%M} WIB</div>
        </div>
        """
    )


# =========================================================================
# 7. HERO: STATUS ROB + MISTAR PASUT + KPI
# =========================================================================
def staff_html(stn: Station, h_now: Optional[float], cols: list[tuple[Optional[float], str]]) -> str:
    """Mistar pasut. `cols` = satu kolom air per sumber observasi: (nilai atau None, warna sumber).
    Satu sumber = satu kolom lebar; dua sumber = dua kolom berdampingan (tutup permukaan berwarna sumbernya).
    Prediksi tidak memotong papan: segitiga di tepi kanan papan + garis putus ke label."""
    lo, hi = stn.gauge

    def top(v: float) -> float:
        return max(0.0, min(100.0, (1 - (v - lo) / (hi - lo)) * 100))

    if all(v is None for v, _ in cols) and h_now is not None:
        cols = [(h_now, COLORS["sea"])]          # tanpa observasi: air mengikuti prediksi
    n = max(1, len(cols))
    col_w, col_gap = (26, 0) if n == 1 else (22, 4)
    bar_l = 58
    bar_w = n * col_w + (n - 1) * col_gap
    bar_r = bar_l + bar_w
    lab_x = bar_r + 6                            # label Waspada/Awas

    # Zona dan label ambang hanya digambar bila ambang sudah ditetapkan
    z_w = z_a = None
    zones = labels = ""
    if has_thr(stn):
        z_w, z_a = top(stn.thr_waspada), top(stn.thr_awas)
        zones = (
            f'<div class="staff__z" style="top:{z_a:.1f}%;height:{z_w - z_a:.1f}%;background:#B7791F"></div>'
            f'<div class="staff__z" style="top:0;height:{z_a:.1f}%;background:#C2504F"></div>'
        )
        labels = (
            f'<div class="staff__thr" style="left:{lab_x}px;top:{z_w:.1f}%;color:{LEVELS["waspada"]["color"]}">Waspada</div>'
            f'<div class="staff__thr" style="left:{lab_x}px;top:{z_a:.1f}%;color:{LEVELS["awas"]["color"]}">Awas</div>'
        )

    # Kolom air: tinggi = observasi, tutup permukaan = warna sumber (sama dengan grafik dan kartu)
    water = ""
    if STAFF_WATER:
        for i, (val, color) in enumerate(cols):
            if val is None:
                continue
            x = i * (col_w + col_gap)
            water += (f'<div class="staff__water" style="left:{x}px;width:{col_w}px;top:{top(val):.1f}%">'
                      f'<i class="staff__cap" style="background:{color}"></i></div>')

    ticks, v = "", np.ceil(lo * 5) / 5 + 0.0   # +0.0 mencegah label "-0.0"
    while v <= hi + 1e-9:
        ticks += f'<div class="staff__tick" style="top:{top(v):.1f}%">{v:.1f}</div>'
        v += 0.2
    pred = ""
    if h_now is not None:
        tp = top(h_now)
        line_l = bar_r + 8
        plab_x = line_l + 22
        # Label "Prediksi" digeser sedikit menjauh bila bertabrakan dengan label ambang
        shift = 0
        for z in (z_w, z_a):
            if z is not None and abs(tp - z) < 9:
                shift = 9 if tp >= z else -9
        pred = (f'<div class="staff__ptr" style="left:{bar_r + 1}px;top:{tp:.1f}%"></div>'
                f'<div class="staff__pred" style="left:{line_l}px;width:18px;top:{tp:.1f}%"></div>'
                f'<div class="staff__plab" style="left:{plab_x}px;top:{tp:.1f}%;'
                f'transform:translateY(calc(-50% + {shift}px))">Prediksi</div>')
    return (f'<div class="staff" role="img" aria-label="Mistar pasut"><div class="staff__in">'
            f'<div class="staff__bar" style="left:{bar_l}px;width:{bar_w}px">{zones}{water}</div>'
            f'{ticks}{labels}{pred}</div></div>')


def render_hero(stn: Station, now: datetime, h_now: Optional[float], obs: dict,
                df_pred: Optional[pd.DataFrame], col_t: Optional[str], col_v: Optional[str]) -> str:
    """Render panel utama. Mengembalikan level status saat ini (untuk audio)."""
    readings: dict[str, Optional[float]] = {"Prediksi": h_now}
    for src in stn.obs:
        o = obs[src.key]
        readings[src.short] = o.value if o else None
    thr_ok = has_thr(stn)
    level = highest([classify(v, stn) for v in readings.values()]) if thr_ok else "netral"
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
    if not thr_ok:
        msg = "Ambang waspada/awas belum ditetapkan, status rob tidak dihitung."
        chip_level = "netral"
    elif level != "aman":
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
    tiles += tile(f"Puncak {FORECAST_WINDOW_HOURS} jam", f"background:{LEVELS[peak_level]['color'] if peak_level else COLORS['muted']}",
                  f"{peak[0]:.2f}<small>m, {peak[1]:%H:%M}</small>" if peak else "N/A")
    if len(stn.obs) == 1:  # stasiun satu sumber: tambah maks observasi hari ini agar kartu genap 6
        dobs = load_history(src0, stn)
        dobs = dobs[dobs["waktu"].dt.date == now.date()]
        if dobs.empty:
            tiles += tile("Maks observasi hari ini", f"background:{src0.color}", "N/A")
        else:
            j = dobs["nilai"].idxmax()
            tiles += tile("Maks observasi hari ini", f"background:{src0.color}",
                          f"{dobs.loc[j, 'nilai']:.2f}<small>m, {dobs.loc[j, 'waktu']:%H:%M}</small>")

    unit = "m LAT" if stn.shift else "m"
    cols = [((o.value if (o := obs[src.key]) else None), src.color) for src in stn.obs]
    html(
        f"""
        <div class="hero" style="{lv_vars(chip_level)}">
          {staff_html(stn, h_now, cols)}
          <div class="rd">
            <div class="rd__top">
              <div><div class="rl">{label}</div><div class="big">{big}<small>{unit}</small></div></div>
              {moon_widget_html(now, stn)}
              {astro_panel_html(now)}
            </div>
            <div class="row"><span class="bd" style="{lv_vars(level)}">{LEVELS[level]['label']}</span>{delta}{meta}</div>
            <div class="pot">{msg}</div>
          </div>
          <div class="tiles">{tiles}</div>
        </div>
        """
    )
    return level


# =========================================================================
# 8. GRAFIK UTAMA
# =========================================================================
def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def _smooth_decor(dg: pd.DataFrame) -> pd.Series:
    """Versi halus nilai observasi KHUSUS untuk lapisan dekorasi air (garis data asli tidak disentuh).
    Rata-rata bergerak berbasis waktu; posisi NaN (celah data) dipertahankan."""
    v = dg["nilai"]
    ok = v.notna()
    if int(ok.sum()) < 3:
        return v
    t = pd.DatetimeIndex(dg["waktu"])
    med = pd.Series(t[ok.values]).diff().median()
    win = max(timedelta(minutes=60), 2 * med) if pd.notna(med) else timedelta(minutes=60)
    try:
        sm = pd.Series(v.values, index=t).rolling(win, center=True, min_periods=1).mean()
    except Exception:
        return v
    return pd.Series(sm.values, index=v.index).where(ok)


def add_water_fill(fig: go.Figure, dg: pd.DataFrame, y_floor: float, key: str = "x") -> None:
    """Isian air di bawah garis observasi (hanya tampilan, data tidak diubah).
    Digambar sebelum semua garis observasi agar tidak menutupi garis sumber lain.

    Isian dibuat sebagai poligon tertutup per segmen data yang menyambung (dipisah di celah/NaN),
    bukan fill='tonexty', supaya tidak muncul irisan diagonal di celah data."""
    wr, wg, wb = WATER_COLOR
    dr, dgc, db = WATER_DEEP_COLOR
    c_top = f"rgba({wr},{wg},{wb},{WATER_FILL_TOP_ALPHA})"
    c_mid = f"rgba({dr},{dgc},{db},{WATER_FILL_MID_ALPHA})"
    c_bot = f"rgba({dr},{dgc},{db},{WATER_FILL_BOTTOM_ALPHA})"

    xs: list = []
    ys: list = []
    seg_t: list = []
    seg_v: list = []

    def flush() -> None:
        if len(seg_t) >= 2:
            xs.extend(seg_t + seg_t[::-1] + [seg_t[0], None])
            ys.extend(seg_v + [y_floor] * len(seg_t) + [seg_v[0], None])
        seg_t.clear()
        seg_v.clear()

    for t, v in zip(dg["waktu"], dg["nilai"]):
        if pd.isna(v):
            flush()
        else:
            seg_t.append(pd.Timestamp(t).to_pydatetime())
            seg_v.append(float(v))
    flush()

    if xs:
        # Isian bergradasi: dasar transparan -> biru dalam -> cyan terang di permukaan
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="lines", fill="toself", connectgaps=False, uid=f"waterfill{key}",
            line=dict(width=0, color="rgba(0,0,0,0)"), showlegend=False, hoverinfo="skip",
            fillgradient=dict(type="vertical", colorscale=[[0.0, c_bot], [0.6, c_mid], [1.0, c_top]]),
        ))
    # Kilau tipis di permukaan air (ikut terputus di celah data, sama seperti garisnya)
    fig.add_trace(go.Scatter(
        x=dg["waktu"], y=dg["nilai"], mode="lines", connectgaps=False,
        line=dict(color=f"rgba(190,235,255,{WATER_SURFACE_ALPHA})", width=WATER_SURFACE_WIDTH),
        showlegend=False, hoverinfo="skip",
    ))
    if WATER_ANIMATE:
        # Kilau tipis yang mengalir di sepanjang permukaan (digerakkan CSS lewat stroke-dashoffset)
        fig.add_trace(go.Scatter(
            x=dg["waktu"], y=dg["nilai"], mode="lines", connectgaps=False, uid=f"waterripple{key}",
            line=dict(color=f"rgba(210,242,255,{WATER_RIPPLE_ALPHA})", width=4),
            showlegend=False, hoverinfo="skip",
        ))
        # Kilau berlapis di dalam air: kurva yang sama digeser turun, makin dalam makin pudar
        smooth = _smooth_decor(dg) if WATER_LAYERS else dg["nilai"]
        hrs = np.asarray((pd.DatetimeIndex(dg["waktu"]) - pd.Timestamp("2000-01-01")).total_seconds()) / 3600
        for i, (off, alpha, _dash, _mult, _dirn) in enumerate(WATER_LAYERS):
            ripple = WATER_LAYER_WAVE * np.sin(2 * np.pi * hrs / (2.0 + 0.8 * i) + 1.7 * i)
            fig.add_trace(go.Scatter(
                x=dg["waktu"], y=smooth - off + ripple, mode="lines", connectgaps=False,
                uid=f"waterlayer{i}{key}",
                line=dict(color=f"rgba(190,235,255,{alpha})", width=3, shape="spline", smoothing=1.0),
                showlegend=False, hoverinfo="skip",
            ))


def add_obs_line(fig: go.Figure, src: ObsSource, dg: pd.DataFrame) -> None:
    fig.add_trace(go.Scatter(
        x=dg["waktu"], y=dg["nilai"], name=src.short, mode="lines", connectgaps=False,
        line=dict(color=src.color, width=2.4), hovertemplate="%{y:.2f} m",
    ))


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
    obs_draw: dict[str, pd.DataFrame] = {}      # data untuk digambar (dengan buffer mundur di awal rentang)
    t_buf = t_start - timedelta(hours=OBS_LOOKBACK_HOURS)
    for src in stn.obs:
        dfull = load_history(src, stn)
        dh = dfull[(dfull["waktu"] >= t_start) & (dfull["waktu"] <= t_end)]
        if not dh.empty:
            obs_series.append((src, dh))
            obs_draw[src.key] = dfull[(dfull["waktu"] >= t_buf) & (dfull["waktu"] <= t_end)]

    if plot is None and not obs_series:
        return None

    all_vals = ([plot[col_v]] if plot is not None else []) + [dh["nilai"] for _, dh in obs_series]
    vmin = min(float(s.min()) for s in all_vals)
    vmax = max(float(s.max()) for s in all_vals)
    y_lo = np.floor((vmin - 0.2) * 10) / 10
    y_hi = max(stn.thr_awas + 0.2, vmax + 0.2) if has_thr(stn) else vmax + 0.2

    fig = go.Figure()

    # Zona dan garis ambang hanya digambar bila ambang sudah ditetapkan
    if has_thr(stn):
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

    gapped = [(src, break_gaps(obs_draw[src.key], stn.gap_min)) for src, _ in obs_series]
    for src, dg in gapped:                       # isian air dulu (lapisan paling bawah)
        if WATER_EFFECT_ALL or src.key in WATER_EFFECT_KEYS:
            add_water_fill(fig, dg, y_lo, src.key)
    for src, dg in gapped:                       # lalu semua garis observasi di atasnya
        add_obs_line(fig, src, dg)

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

    # Penanda bulan baru / purnama (pemicu pasang purnama/spring)
    for t_ev, kind in moon_events(t_start, t_end):
        fig.add_shape(type="line", x0=t_ev, x1=t_ev, y0=0, y1=1, yref="paper",
                      line=dict(color=COLORS["muted"], width=1, dash="dot"))
        fig.add_annotation(x=t_ev, y=0, yref="paper", showarrow=False, xanchor="left", yanchor="bottom",
                           xshift=4, text=("🌑 Bulan Baru" if kind == "new" else "🌕 Purnama"),
                           font=dict(size=11, color=COLORS["muted"]))

    if t_start <= now <= t_end:
        fig.add_shape(type="line", x0=now, x1=now, y0=0, y1=1, yref="paper",
                      line=dict(color=COLORS["text"], width=1.5, dash="dash"))
        fig.add_annotation(x=now, y=1, yref="paper", text=f"Sekarang {now:%H:%M}", showarrow=False,
                           yanchor="bottom", bgcolor=COLORS["text"], borderpad=3,
                           font=dict(size=11, color=COLORS["bg"]))

    dtick = 6 * 3600 * 1000 if n_days <= 4 else (12 * 3600 * 1000 if n_days <= 8 else None)
    grid = "#183049"
    fig.update_layout(
        height=CHART_HEIGHT,
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Barlow, system-ui, sans-serif", size=12, color=COLORS["muted"]),
        margin=dict(l=44, r=12, t=30, b=34),
        hovermode="x unified",
        hoverlabel=dict(bgcolor=COLORS["rail"], bordercolor=COLORS["line"], font=dict(color=COLORS["text"])),
        showlegend=False,
        xaxis=dict(showgrid=True, gridcolor=grid, tickformat="%H:%M<br>%d %b", dtick=dtick,
                   range=[t_start, t_end], linecolor=COLORS["line"]),
        yaxis=dict(title="TMA (m, LAT)" if stn.shift else "TMA (m)", range=[y_lo, y_hi], tickformat=".1f", gridcolor=grid,
                   zeroline=False, linecolor=COLORS["line"]),
    )
    return fig


# =========================================================================
# 9. PUNCAK PREDIKSI BERIKUTNYA
# =========================================================================
def render_next_peaks(stn: Station, df_pred: pd.DataFrame, col_t: str, col_v: str, now: datetime) -> None:
    peaks = []
    for off in range(0, 8):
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
        if len(peaks) == JUMLAH_PUNCAK:
            break
    if not peaks:
        return
    html('<div class="rh" style="margin:2px 0 0 2px">Puncak prediksi berikutnya</div>')
    cards = ""
    for label, t, v in peaks:
        lvl = classify(v, stn) or "netral"      # "netral" bila ambang belum ditetapkan
        cards += (
            f'<div class="pc"><div><div class="pd">{label}, {t:%H:%M} WIB</div>'
            f'<div class="pv">{v:.2f}<small>m</small></div></div>'
            f'<div><span class="lv" style="{lv_vars(lvl)}">{LEVELS[lvl]["label"]}</span>'
            f'<div class="pe">{fmt_countdown(t - now)} lagi</div></div></div>'
        )
    html(f'<div class="pkc">{cards}</div>')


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


# =========================================================================
# 12. MAIN
# =========================================================================
def main() -> None:
    st.set_page_config(page_title=PAGE_TITLE, layout="wide", page_icon=PAGE_ICON,
                       initial_sidebar_state="expanded")
    setup_smart_autorefresh()
    inject_css()

    sekarang, now = get_current_time_jakarta()
    stn, start, end = render_sidebar_top(sekarang, now)

    df_pred, col_t, col_v = load_prediction(stn)
    if df_pred is not None and df_pred.empty:
        df_pred = None
    obs = {src.key: latest_obs(src, stn, now) for src in stn.obs}
    h_now = nearest_value(df_pred, col_t, col_v, now) if df_pred is not None else None

    render_header(stn, sekarang)
    if df_pred is None and all(o is None for o in obs.values()):
        st.error(f"Data {stn.nama} tidak dapat dimuat. Periksa berkas prediksi dan CSV observasi.")
        render_sidebar_bottom(stn, None, None, None, now)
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
    rentang = (f"{fmt_tgl(datetime.combine(start, datetime.min.time()))} sampai "
               f"{fmt_tgl(datetime.combine(end, datetime.min.time()))}")
    fig = build_main_chart(stn, df_pred, col_t, col_v, start, end, now)

    def chart_card() -> None:
        with st.container(border=True):
            html(f'<div class="chh"><div class="ct">Grafik tinggi muka air<small>{rentang}</small></div>'
                 f'<div class="key">{legend}</div></div>')
            if fig is None:
                st.info("Tidak ada data pada rentang tanggal ini. Ubah rentang waktu di sidebar.")
            else:
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

    if df_pred is not None:
        c_chart, c_peaks = st.columns([3.5, 1], gap="small")
        with c_chart:
            chart_card()
        with c_peaks:
            render_next_peaks(stn, df_pred, col_t, col_v, now)
    else:
        chart_card()

    render_sidebar_bottom(stn, df_pred, col_t, col_v, now)


if __name__ == "__main__":
    main()
