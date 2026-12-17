"""
Dashboard Monitoring Tinggi Muka Air (TMA) Real-Time - BMKG Maritim.

Stasiun: Tanjung Priok     (prediksi harmonik + AWS BMKG + Pintu Air Pasar Ikan)
         Cirebon           (prediksi harmonik + telemetri PUSHIDROSAL)
         Kepulauan Seribu  (prediksi harmonik UTide + AWS Maritim BMKG)
         Patimban          (prediksi harmonik UTide + AWS Maritim BMKG)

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
import functools
import math
import os
import random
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
    datum: str = "Sensor"       # (internal) label datum yang sedang tampil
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
            # Warna garis: hijau limau (lime). Kontras tinggi terhadap isian air biru, tidak bentrok dengan
            # warna sumber lain (ungu, kuning, cyan, teal) maupun zona waspada (kuning) dan awas (merah).
            ObsSource("aws", "AWS Patimban", "AWS",
                      "data/patimban/history_aws_patimban.csv", "#A3E635", "Patimban.csv"),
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
    "aman": {"label": "DI BAWAH WASPADA", "color": "#38BDF8", "ink": "#04233A", "soft": "rgba(56,189,248,.14)"},
    "waspada": {"label": "WASPADA", "color": "#FBBF24", "ink": "#2B1A00", "soft": "rgba(251,191,36,.16)"},
    "awas": {"label": "AWAS", "color": "#F87171", "ink": "#2D0606", "soft": "rgba(248,113,113,.18)"},
    # Sensor kosong/tertunda: status tidak boleh disimpulkan dari prediksi saja
    "tanpadata": {"label": "DATA BELUM TERKINI", "color": "#93A9C1", "ink": "#08182A", "soft": "rgba(147,169,193,.14)"},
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
.block-container{max-width:none;padding:2.8rem 1.4rem .6rem}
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
.mh{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.mh-l{display:flex;align-items:center;gap:18px;flex-wrap:wrap}
/* Tombol sidebar di kiri logo, bukan di atasnya */
@media (min-width:1000px){
  .mh{padding-left:28px}
  [data-testid="stExpandSidebarButton"]{transform:translate(-10px,calc(3.4rem * var(--z,1)))}
}
.id{display:flex;align-items:center;gap:12px;padding-right:18px;border-right:1px solid var(--line)}
.id-logo{width:48px;height:48px;border-radius:9px;background:#fff;display:grid;place-items:center;flex:none}
.id-logo img{max-width:40px;max-height:40px;object-fit:contain}
.id-a{font:700 19px/1.15 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.id-b{font-size:12.5px;color:var(--muted);margin-top:2px}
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

/* Fase bulan (di samping angka TMA) — inline SVG: maria, kawah & sinar sesuai selenografi asli */
.rd__top{display:flex;justify-content:flex-start;align-items:center;gap:44px;flex-wrap:wrap}
.mw{display:flex;flex-direction:column;justify-content:center;gap:10px;align-self:stretch;
  border-left:1px solid var(--line);padding-left:30px}
.mw__h{font:600 19px/1.2 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.mw__r{display:flex;gap:18px;align-items:center}
@media (max-width:900px){.mw{border-left:0;padding-left:0;border-top:1px solid var(--line);padding-top:12px;width:100%}}
.mw__t{display:flex;flex-direction:column;gap:4px;min-width:0}
.mw__n{font:700 26px/1.1 'Barlow Semi Condensed',sans-serif;color:var(--text)}
.mw__s{font-size:15px;color:var(--muted)}
.mw__tide{align-self:flex-start;font-size:14px;font-weight:600;padding:2px 9px;border-radius:5px}
.mw__nx{font-size:14px;color:var(--muted);line-height:1.35}
.mw__nx b{color:var(--text);font-weight:600}
.moon-wrap{position:relative;width:104px;height:104px;flex:none}
.moon-wrap--lit{animation:breathe 7s ease-in-out infinite}
.moon__svg{position:absolute;left:-44px;top:-44px;width:192px;height:192px;display:block;pointer-events:none}
@keyframes breathe{0%,100%{filter:brightness(1)}50%{filter:brightness(1.05)}}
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
  .id{border-right:0;padding-right:0}.id-a{font-size:16px}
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


def fit_screen_css() -> str:
    """Satu layar tanpa scroll (layar lebar). Di layar pendek, judul + panel atas + kartu puncak diperkecil,
    dan tinggi grafik mengambil sisa tinggi jendela. Grafik TIDAK di-zoom supaya tooltip tetap pas di kursor.
    TOP_H = tinggi judul + panel atas pada ukuran 100%; REST = jarak + kepala kartu grafik (px)."""
    TOP_H, REST, BASE, STEP = 410, 146, 885, 25
    css = (
        '[data-testid="stMain"] [data-testid="stElementContainer"]:has(style){display:none}'
        '[data-testid="stMain"] [data-testid="stElementContainer"]:has(iframe[title*="autorefresh"]){position:absolute}'
        '@media (min-width:1000px){:root{--z:1}'
        '.mh,.hero,.pkc{zoom:var(--z)}'
        f'[data-testid="stPlotlyChart"],[data-testid="stPlotlyChart"] .js-plotly-plot'
        f'{{height:max(200px,calc(100vh - {REST}px - {TOP_H}px * var(--z)))!important}}}}'
    )
    for h in range(BASE, 560, -STEP):
        css += f'@media (min-width:1000px) and (max-height:{h}px){{:root{{--z:{(h - STEP) / BASE:.3f}}}}}'
    return css


def inject_css() -> None:
    root = ":root{" + "".join(f"--{k}:{v};" for k, v in COLORS.items()) + "}"
    st.markdown(f"<style>{FONT_IMPORT}{root}{CSS}{water_anim_css()}{staff_water_css()}{fit_screen_css()}</style>",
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
# 3b. FASE BULAN & POSISI LANGIT STASIUN (hitungan astronomi lokal presisi, tanpa API)
#     - Waktu bulan baru/purnama: algoritma Meeus "Astronomical Algorithms" bab 49.
#     - Koordinat bulan ELP-2000/82 ringkas (bab 47) & matahari (bab 25), dikoreksi paralaks
#       toposentris (bab 40) sesuai lintang & bujur masing-masing stasiun.
#     - Elongasi, sudut fase & fraksi iluminasi toposentris (bab 48), sudut paralaktik q (bab 14),
#       sudut posisi sisi terang chi (bab 48), sudut sumbu kutub P & librasi optik/diurnal (bab 53).
# =========================================================================
SINODIK_HARI = 29.530588861
DELTA_T_DETIK = 69.0                 # TT - UT, perkiraan untuk 2026
UTC_OFFSET_WIB = timedelta(hours=7)
MOON_OBS_LAT = -6.110                # lintang default Jakarta / Tanjung Priok (derajat, +U / -S)
MOON_OBS_LON = 106.880               # bujur default Jakarta / Tanjung Priok (derajat, +T / -B)
NAMA_FASE_ID = ["Bulan Baru", "Sabit Awal", "Kuartal Pertama", "Cembung Awal",
                "Purnama", "Cembung Akhir", "Kuartal Akhir", "Sabit Akhir"]
ARAH_MATA_ANGIN = ["Utara", "Timur Laut", "Timur", "Tenggara",
                   "Selatan", "Barat Daya", "Barat", "Barat Laut"]
EPOCH_UNIX = datetime(1970, 1, 1)


def _syzygy_ut(k: float) -> datetime:
    """Waktu (UT, naive) bulan baru (k bulat) atau purnama (k + 0.5)."""
    T = k / 1236.85
    jde = (2451550.09766 + 29.530588861 * k + 0.00015437 * T**2
           - 0.000000150 * T**3 + 0.00000000073 * T**4)
    E = 1 - 0.002516 * T - 0.0000074 * T**2
    r = math.radians
    M = r(2.5534 + 29.10535670 * k - 0.0000014 * T**2 - 0.00000011 * T**3)
    Mp = r(201.5643 + 385.81693528 * k + 0.0107582 * T**2 + 0.00001238 * T**3 - 0.000000058 * T**4)
    F = r(160.7108 + 390.67050284 * k - 0.0016118 * T**2 - 0.00000227 * T**3 + 0.000000011 * T**4)
    Om = r(124.7746 - 1.56375588 * k + 0.0020672 * T**2 + 0.00000215 * T**3)
    full = abs((k % 1) - 0.5) < 1e-6
    s = math.sin
    corr = (
        (-0.40614 if full else -0.40720) * s(Mp)
        + (0.17302 if full else 0.17241) * E * s(M)
        + (0.01614 if full else 0.01608) * s(2 * Mp)
        + (0.01043 if full else 0.01039) * s(2 * F)
        + (0.00734 if full else 0.00739) * E * s(Mp - M)
        + (-0.00515 if full else -0.00514) * E * s(Mp + M)
        + (0.00209 if full else 0.00208) * E * E * s(2 * M)
        - 0.00111 * s(Mp - 2 * F) - 0.00057 * s(Mp + 2 * F)
        + 0.00056 * E * s(2 * Mp + M) - 0.00042 * s(3 * Mp)
        + 0.00042 * E * s(M + 2 * F) + 0.00038 * E * s(M - 2 * F)
        - 0.00024 * E * s(2 * Mp - M) - 0.00017 * s(Om)
        - 0.00007 * s(Mp + 2 * M) + 0.00004 * s(2 * Mp - 2 * F)
        + 0.00004 * s(3 * M) + 0.00003 * s(Mp + M - 2 * F)
        + 0.00003 * s(2 * Mp + 2 * F) - 0.00003 * s(Mp + M + 2 * F)
        + 0.00003 * s(Mp - M + 2 * F) - 0.00002 * s(Mp - M - 2 * F)
        - 0.00002 * s(3 * Mp + M) + 0.00002 * s(4 * Mp)
    )
    jd_ut = jde + corr - DELTA_T_DETIK / 86400
    return EPOCH_UNIX + timedelta(days=jd_ut - 2440587.5)


def _syzygies(utc_from: datetime, utc_to: datetime) -> list[tuple[datetime, str]]:
    """Semua bulan baru/purnama pada [utc_from - 40 hari, utc_to + 40 hari], urut waktu."""
    def k_of(dt: datetime) -> int:
        yr = dt.year + (dt.timetuple().tm_yday - 1) / 365.25
        return math.floor((yr - 2000) * 12.3685)
    out = []
    for kk in range(k_of(utc_from) - 3, k_of(utc_to) + 4):
        out.append((_syzygy_ut(kk), "new"))
        out.append((_syzygy_ut(kk + 0.5), "full"))
    return sorted(out)


def moon_events(start_wib: datetime, end_wib: datetime) -> list[tuple[datetime, str]]:
    """Bulan baru / purnama yang jatuh dalam rentang (waktu WIB)."""
    ev = _syzygies(start_wib - UTC_OFFSET_WIB, end_wib - UTC_OFFSET_WIB)
    return [(t + UTC_OFFSET_WIB, kind) for t, kind in ev if start_wib <= t + UTC_OFFSET_WIB <= end_wib]


def _moon_topocentric_state(utc: datetime, lat_deg: float, lon_deg: float) -> dict:
    """Hitung posisi astronomis toposentris bulan secara presisi (Meeus bab 14, 25, 40, 47, 48, 53):
    elongasi, iluminasi, sudut rotasi permukaan & terminator, ketinggian, azimut, dan librasi."""
    ra_geo, dec_geo, lon_ecl, lat_ecl, dist_km, T, eps = _moon_equatorial_full(utc)
    _, _, _, M, _, F, _ = _moon_args(utc)
    r = math.radians

    # Waktu sideris lokal stasiun & paralaks toposentris bulan (Meeus bab 11 & 40)
    jd_ut = 2440587.5 + (utc - EPOCH_UNIX).total_seconds() / 86400
    tu = (jd_ut - 2451545.0) / 36525.0
    gmst = (280.46061837 + 360.98564736629 * (jd_ut - 2451545.0)
            + 0.000387933 * tu**2 - tu**3 / 38710000.0) % 360
    lst = r((gmst + lon_deg) % 360)
    ha_geo = lst - ra_geo
    phi = r(lat_deg)
    u = math.atan(0.99664719 * math.tan(phi))
    rho_sin_phi = 0.99664719 * math.sin(u)
    rho_cos_phi = math.cos(u)
    sin_pi = 6378.137 / dist_km
    dra = math.atan2(-rho_cos_phi * sin_pi * math.sin(ha_geo),
                     math.cos(dec_geo) - rho_cos_phi * sin_pi * math.cos(ha_geo))
    ra = ra_geo + dra
    dec = math.atan2((math.sin(dec_geo) - rho_sin_phi * sin_pi) * math.cos(dra),
                     math.cos(dec_geo) - rho_cos_phi * sin_pi * math.cos(ha_geo))
    ha = lst - ra

    # Koordinat ekuatorial & jarak Matahari (Meeus bab 25)
    L0 = 280.46646 + 36000.76983 * T + 0.0003032 * T**2
    e_earth = 0.016708634 - 0.000042037 * T - 0.0000001267 * T**2
    C = ((1.914602 - 0.004817 * T - 0.000014 * T**2) * math.sin(r(M))
         + (0.019993 - 0.000101 * T) * math.sin(r(2 * M)) + 0.000289 * math.sin(r(3 * M)))
    Om = r(125.04452 - 1934.136261 * T)
    lam0 = r(L0 + C - 0.00569 - 0.00478 * math.sin(Om))
    nu_sun = r(M) + r(C)
    R_sun_km = (1.000001018 * (1 - e_earth**2) / (1 + e_earth * math.cos(nu_sun))) * 149597870.7
    ra0 = math.atan2(math.cos(eps) * math.sin(lam0), math.cos(lam0))
    dec0 = math.asin(math.sin(eps) * math.sin(lam0))

    # Elongasi toposentris, sudut fase & fraksi iluminasi aktual (Meeus bab 48)
    cos_psi = max(-1.0, min(1.0, math.sin(dec0) * math.sin(dec)
                            + math.cos(dec0) * math.cos(dec) * math.cos(ra0 - ra)))
    psi = math.acos(cos_psi)
    inc_phase = math.atan2(R_sun_km * math.sin(psi), dist_km - R_sun_km * cos_psi)
    illum = (1.0 + math.cos(inc_phase)) / 2.0
    waxing = math.sin(ra - ra0) > 0
    elong = math.degrees(psi) if waxing else 360.0 - math.degrees(psi)

    # Sudut posisi sisi terang chi (Meeus bab 48)
    chi = math.degrees(math.atan2(
        math.cos(dec0) * math.sin(ra0 - ra),
        math.sin(dec0) * math.cos(dec) - math.cos(dec0) * math.sin(dec) * math.cos(ra0 - ra),
    )) % 360

    # Sudut posisi sumbu kutub utara bulan P & librasi optik + diurnal (Meeus bab 53)
    inc = r(1.54242)
    x = math.sin(inc) * math.sin(Om)
    y = math.sin(inc) * math.cos(Om) * math.cos(eps) - math.cos(inc) * math.sin(eps)
    omega = math.atan2(x, y)
    pa_axis_rad = math.asin(max(-1.0, min(1.0, math.hypot(x, y) * math.cos(ra - omega) / math.cos(dec))))
    pa_axis = math.degrees(pa_axis_rad)

    W = lon_ecl - Om
    A_lib = math.atan2(math.sin(W) * math.cos(lat_ecl) * math.cos(inc) - math.sin(lat_ecl) * math.sin(inc),
                       math.cos(W) * math.cos(lat_ecl))
    lib_l = ((math.degrees(A_lib) - F + 180.0) % 360.0) - 180.0
    lib_b = -math.degrees(math.asin(max(-1.0, min(1.0,
        math.sin(W) * math.cos(lat_ecl) * math.sin(inc) + math.sin(lat_ecl) * math.cos(inc)))))
    ddec = dec - dec_geo
    lib_l -= math.degrees(dra * math.cos(dec) * math.cos(pa_axis_rad) - ddec * math.sin(pa_axis_rad))
    lib_b -= math.degrees(dra * math.cos(dec) * math.sin(pa_axis_rad) + ddec * math.cos(pa_axis_rad))

    # Sudut paralaktik q, ketinggian (dengan refraksi atmosfer), dan azimut lokal stasiun (bab 13 & 14)
    q = math.degrees(math.atan2(math.sin(ha), math.tan(phi) * math.cos(dec) - math.sin(dec) * math.cos(ha)))
    alt_true = math.degrees(math.asin(max(-1.0, min(1.0,
        math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(ha)))))
    alt = alt_true
    if alt_true > -1.0:
        ref = 1.02 / math.tan(r(alt_true + 10.3 / (alt_true + 5.11))) / 60.0
        alt = alt_true + max(0.0, ref)
    az = (math.degrees(math.atan2(math.sin(ha), math.cos(ha) * math.sin(phi) - math.tan(dec) * math.cos(phi))) + 180.0) % 360

    rot_tex = (q - pa_axis) % 360
    rot_lit = (q - chi + 270) % 360
    return {
        "elong": elong, "illum": illum, "waxing": waxing,
        "rot_tex": rot_tex, "rot_lit": rot_lit,
        "alt": alt, "az": az,
        "lib_x": max(-3.8, min(3.8, -lib_l * 0.42)),
        "lib_y": max(-3.8, min(3.8, lib_b * 0.42)),
    }


def moon_info(now_wib: datetime, stn: Optional[Station] = None) -> dict:
    utc = now_wib - UTC_OFFSET_WIB
    lat = stn.lat if stn is not None else MOON_OBS_LAT
    lon = stn.lon if stn is not None else MOON_OBS_LON
    lokasi = stn.nama if stn is not None else "Jakarta"
    ev = _syzygies(utc, utc)
    topo = _moon_topocentric_state(utc, lat, lon)
    elong = topo["elong"]                                           # 0 = baru, 180 = purnama
    illum = topo["illum"]
    prev_new = max(e[0] for e in ev if e[1] == "new" and e[0] <= utc)
    next_new = min(e[0] for e in ev if e[1] == "new" and e[0] > utc)
    next_full = min(e[0] for e in ev if e[1] == "full" and e[0] > utc)

    sektor = int(((elong + 22.5) % 360) // 45)                      # 0..7 -> NAMA_FASE_ID
    jarak_sy = min(abs((utc - e[0]).total_seconds()) for e in ev) / 86400
    if sektor in (0, 4) and jarak_sy > 0.75:
        sektor = {0: (1 if elong < 180 else 7), 4: (3 if elong < 180 else 5)}[sektor]
    d = min(elong % 180, 180 - elong % 180)
    q = abs((elong % 180) - 90)
    if d <= 24:
        tide, tide_key = "Pasang purnama (spring)", "spring"
    elif q <= 24:
        tide, tide_key = "Pasang perbani (neap)", "neap"
    else:
        tide, tide_key = "Transisi spring dan neap", "mid"
    arah = ARAH_MATA_ANGIN[int(((topo["az"] + 22.5) % 360) // 45)]
    return {
        "elong": elong, "illum": illum, "waxing": topo["waxing"],
        "nama": NAMA_FASE_ID[sektor], "umur": (utc - prev_new).total_seconds() / 86400,
        "next_new": next_new + UTC_OFFSET_WIB, "next_full": next_full + UTC_OFFSET_WIB,
        "tide": tide, "tide_key": tide_key,
        "rot_tex": topo["rot_tex"], "rot_lit": topo["rot_lit"],
        "alt": topo["alt"], "az": topo["az"], "arah": arah,
        "lib_x": topo["lib_x"], "lib_y": topo["lib_y"], "lokasi": lokasi,
    }


def _lit_phase_path(f: float, r: float = 52.0) -> str:
    """Path SVG kurva bukaan bulan pada koordinat lokal (pusat r,r; arah matahari di kanan +x)."""
    if f <= 0.004:
        return ""
    if f >= 0.996:
        return f"M {r:g} 0 A {r:g} {r:g} 0 1 1 {r:g} {2 * r:g} A {r:g} {r:g} 0 1 1 {r:g} 0 Z"
    rx = abs(1.0 - 2.0 * f) * r
    sweep = 1 if f > 0.5 else 0
    return f"M {r:g} 0 A {r:g} {r:g} 0 0 1 {r:g} {2 * r:g} A {rx:.2f} {r:g} 0 0 {sweep} {r:g} 0 Z"


# -------------------------------------------------------------------------
# Tekstur permukaan bulan berbasis SELENOGRAFI ASLI.
# Setiap fitur didefinisikan dengan (bujur, lintang) selenografis nyata lalu diproyeksikan ortografik
# ke piringan 104x104, sehingga bentuk & posisinya seperti bulan yang dilihat mata dari Bumi
# (utara di atas, Mare Crisium di kanan, Tycho dengan sinar panjang di bawah, Oceanus Procellarum di kiri).
# Pinggir piringan otomatis terproyeksi miring (foreshortening) seperti aslinya.
# -------------------------------------------------------------------------
# (nama, [(bujur, lintang), ...] searah keliling, warna basal)
_MOON_MARIA: list[tuple[str, list[tuple[float, float]], str]] = [
    ("Procellarum", [(-27, 21), (-34, 29), (-43, 38), (-54, 44), (-62, 40), (-68, 29), (-72, 16), (-71, 2),
                     (-64, -8), (-53, -13), (-43, -7), (-36, 0), (-29, 6), (-24, 13)], "#8F7C62"),
    ("Imbrium", [(-34, 37), (-30, 45), (-20, 48), (-8, 46), (0, 41), (6, 34), (3, 28), (-5, 24),
                 (-15, 22), (-25, 24), (-32, 30)], "#7E7466"),
    ("Frigoris", [(-36, 57), (-22, 61), (-2, 62), (18, 60), (34, 57), (30, 52), (14, 55), (-2, 56),
                  (-20, 55), (-33, 52)], "#9A8B72"),
    ("Serenitatis", [(8, 33), (14, 38), (22, 36), (28, 31), (30, 25), (26, 19), (18, 17), (10, 20),
                     (6, 26)], "#6677A0"),
    ("Tranquillitatis", [(19, 13), (26, 19), (36, 20), (44, 16), (48, 8), (42, 1), (34, -3), (26, -1),
                         (20, 5)], "#5F7098"),
    ("Vaporum", [(-2, 16), (5, 17), (9, 12), (5, 7), (-2, 9)], "#85806F"),
    ("Medii", [(-6, 4), (3, 4), (4, -3), (-5, -3)], "#8A8070"),
    ("Aestuum", [(-14, 13), (-6, 13), (-5, 7), (-13, 6)], "#8F8068"),
    ("Cognitum", [(-31, -7), (-23, -4), (-15, -4), (-16, -11), (-25, -14), (-31, -12)], "#8A7A64"),
    ("Nubium", [(-26, -18), (-18, -13), (-8, -15), (-4, -22), (-8, -28), (-18, -29), (-26, -24)], "#857868"),
    ("Humorum", [(-47, -20), (-40, -20), (-35, -24), (-37, -29), (-43, -30), (-48, -25)], "#7C7064"),
    ("Nectaris", [(30, -12), (35, -12), (38, -16), (35, -20), (30, -19), (28, -15)], "#7A8296"),
    ("Fecunditatis", [(44, -2), (50, 0), (56, -3), (59, -10), (55, -17), (47, -18), (42, -10)], "#7A7F90"),
    ("Crisium", [(52, 19), (56, 25), (62, 25), (67, 20), (66, 13), (60, 10), (54, 13)], "#606E92"),
]

_MOON_MARIA += [
    ("Jembatan-Barat", [(-52, -8), (-40, -3), (-30, -5), (-30, -15), (-40, -18), (-52, -14)], "#8A7A64"),
    ("Jembatan-Imbrium", [(-27, 22), (-14, 25), (-5, 20), (-5, 10), (-16, 7), (-27, 12)], "#857868"),
    ("Jembatan-Nubium", [(-30, -8), (-18, -10), (-12, -18), (-16, -26), (-28, -22)], "#857868"),
    ("Jembatan-Timur", [(3, 26), (12, 24), (17, 16), (13, 9), (4, 11), (1, 19)], "#74799A"),
]

# Kawah terang: (nama, bujur, lintang, jari-jari halo px, jari-jari inti px, kecerahan 0..1)
_MOON_BRIGHT = [
    ("Tycho", -11.0, -43.4, 4.2, 1.3, 0.95), ("Copernicus", -20.1, 9.7, 3.6, 1.1, 0.85),
    ("Kepler", -38.0, 8.1, 3.0, 0.9, 0.75), ("Aristarchus", -47.4, 23.7, 4.2, 1.1, 1.00),
    ("Proclus", 46.9, 16.1, 3.0, 0.8, 0.85), ("Langrenus", 60.9, -8.9, 2.6, 0.9, 0.55),
    ("Messier", 47.6, -1.9, 1.6, 0.6, 0.55), ("Anaxagoras", -10.1, 73.4, 2.4, 0.7, 0.55),
    ("Stevinus", 54.2, -32.5, 1.8, 0.7, 0.55), ("Furnerius", 60.6, -36.0, 1.8, 0.7, 0.4),
]

# Sinar kawah: nama -> [(sudut SVG derajat dari +x searah jarum jam, panjang px, tebal px, kepekatan)]
_MOON_RAYS = {
    "Tycho": [(-92, 66, 1.1, .30), (-72, 60, .9, .26), (-112, 58, .9, .26), (-55, 50, .8, .22),
              (-130, 46, .8, .22), (-30, 42, .7, .20), (-152, 40, .7, .20), (-8, 36, .7, .18),
              (-175, 36, .7, .18), (14, 24, .6, .16), (166, 26, .6, .16), (-100, 44, .6, .20),
              (-82, 50, .6, .20), (-42, 34, .5, .16), (-140, 30, .5, .16)],
    "Copernicus": [(0, 11, .6, .24), (40, 9, .5, .20), (80, 12, .6, .24), (120, 9, .5, .20), (160, 11, .6, .24),
                   (200, 10, .5, .20), (240, 12, .6, .24), (280, 9, .5, .20), (320, 11, .6, .24)],
    "Kepler": [(20, 8, .5, .20), (100, 7, .5, .18), (200, 8, .5, .20), (290, 7, .5, .18)],
    "Aristarchus": [(10, 7, .5, .22), (70, 6, .5, .20), (150, 7, .5, .22), (230, 6, .5, .20), (300, 7, .5, .22)],
    "Proclus": [(150, 10, .5, .20), (172, 9, .5, .18), (195, 8, .5, .18), (215, 7, .5, .16)],
}

def _sel_xy(lon: float, lat: float, r: float = 52.0) -> tuple[float, float]:
    """Proyeksi ortografik selenografis (bujur, lintang) -> koordinat SVG piringan (pusat r,r; utara di atas)."""
    lo, la = math.radians(lon), math.radians(lat)
    return r + r * math.cos(la) * math.sin(lo), r - r * math.sin(la)


def _smooth_closed(pts: list[tuple[float, float]]) -> str:
    """Path tertutup mulus (Catmull-Rom -> Bezier) dari daftar titik."""
    n = len(pts)
    d = f"M {pts[0][0]:.2f} {pts[0][1]:.2f}"
    for i in range(n):
        p0, p1, p2, p3 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d += f" C {c1[0]:.2f} {c1[1]:.2f} {c2[0]:.2f} {c2[1]:.2f} {p2[0]:.2f} {p2[1]:.2f}"
    return d + " Z"


def _scaled(pts: list[tuple[float, float]], k: float) -> list[tuple[float, float]]:
    """Perbesar poligon (bujur, lintang) sebesar k terhadap titik beratnya."""
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    return [(cx + (lo - cx) * k, cy + (la - cy) * k) for lo, la in pts]


def _wash_svg() -> str:
    """Rona tan samar di separuh barat bulan (di bawah maria): membuat transisi maria-dataran tinggi
    menyatu, seperti nada merata pada foto, bukan pulau-pulau terpisah."""
    pts = [(-82, -30), (-70, -5), (-72, 25), (-62, 48), (-40, 58), (-12, 50), (-6, 30), (-8, 5),
           (-14, -20), (-34, -38), (-60, -42)]
    d = _smooth_closed([_sel_xy(lo, la) for lo, la in pts])
    return f'<path d="{d}" fill="#A8977F" opacity="0.30" filter="url(#bmkgWash)"/>'


def _ray_lines(cx: float, cy: float, rays: list[tuple[float, float, float, float]]) -> str:
    """Sinar kawah: tiap sinar dipecah 3 ruas dengan kepekatan menurun agar memudar ke ujung."""
    out = ""
    for ang, length, width, op in rays:
        a = math.radians(ang)
        ca, sa = math.cos(a), math.sin(a)
        prev = 0.0
        for frac, mult in ((0.38, 1.0), (0.70, 0.6), (1.0, 0.28)):
            out += (f'<line x1="{cx + ca * length * prev:.2f}" y1="{cy + sa * length * prev:.2f}" '
                    f'x2="{cx + ca * length * frac:.2f}" y2="{cy + sa * length * frac:.2f}" '
                    f'stroke-opacity="{op * mult:.3f}" stroke-width="{width}"/>')
            prev = frac
    return f'<g stroke="#FFFDF8" stroke-linecap="round">{out}</g>'


@functools.lru_cache(maxsize=1)
def _moon_texture() -> str:
    """Lapisan permukaan bulan (utara di atas), dibangun sekali lalu di-cache."""
    # Dataran basal (maria): satu grup dengan opasitas tunggal agar area tumpang tindih tidak menggelap dua kali
    maria = "".join(
        f'<path d="{_smooth_closed([_sel_xy(lo, la) for lo, la in _scaled(pts, 1.2)])}" fill="{col}"/>'
        for _, pts, col in _MOON_MARIA
    )
    out = (
        '<ellipse cx="52" cy="86" rx="40" ry="20" fill="url(#bmkgHighland)"/>'
        f'{_wash_svg()}<g filter="url(#bmkgMareBlur)" opacity="0.52">{maria}</g>'
    )

    # Bercak lembut dataran tinggi (bukan kawah bertepi tegas): di mata telanjang kawah kecil tidak terlihat,
    # yang tampak hanya variasi kecerahan samar. Deterministik agar stabil antar refresh.
    rnd = random.Random(20260)
    soft = ""
    for _ in range(46):
        lo, la = rnd.uniform(-80, 80), rnd.uniform(-76, 76)
        x, y = _sel_xy(lo, la)
        rr = rnd.uniform(1.2, 3.4)
        rx = max(0.6, rr * math.cos(math.radians(lo)))
        ry = max(0.6, rr * math.cos(math.radians(la)))
        op = rnd.uniform(0.04, 0.10) * (1.4 if la < -12 else 1.0)
        soft += (f'<ellipse cx="{x:.2f}" cy="{y:.2f}" rx="{rx:.2f}" ry="{ry:.2f}" '
                 f'fill="#4B4741" opacity="{op:.3f}"/>')
    out += f'<g filter="url(#bmkgSoftBlur)">{soft}</g>'

    # Butiran sangat halus: bintik terang (tepi kawah) dan bintik gelap, lebih padat di maria barat & selatan
    bright_sp, dark_sp = "", ""
    for i in range(210):
        lo, la = rnd.uniform(-84, 70), rnd.uniform(-76, 70)
        if rnd.random() < 0.35:                      # sebagian dikonsentrasikan di barat (Procellarum)
            lo, la = rnd.uniform(-75, -20), rnd.uniform(-35, 45)
        x, y = _sel_xy(lo, la)
        rr = rnd.uniform(0.35, 0.85)
        rx = max(0.25, rr * math.cos(math.radians(lo)))
        ry = max(0.25, rr * math.cos(math.radians(la)))
        if i % 3:
            bright_sp += (f'<ellipse cx="{x:.2f}" cy="{y:.2f}" rx="{rx:.2f}" ry="{ry:.2f}" fill="#FFFDF8" '
                          f'opacity="{rnd.uniform(0.30, 0.65):.2f}"/>')
        else:
            dark_sp += (f'<ellipse cx="{x:.2f}" cy="{y:.2f}" rx="{rx:.2f}" ry="{ry:.2f}" fill="#4A4038" '
                        f'opacity="{rnd.uniform(0.12, 0.26):.2f}"/>')
    out += f'<g filter="url(#bmkgSpeck)">{dark_sp}{bright_sp}</g>'

    # Sinar kawah (Tycho paling panjang) lalu titik terang kawah di atasnya
    pos = {n: _sel_xy(lo, la) for n, lo, la, *_ in _MOON_BRIGHT}
    rays_svg = "".join(_ray_lines(*pos[name], rays) for name, rays in _MOON_RAYS.items())
    spots = ""
    for name, lo, la, halo, core, bright in _MOON_BRIGHT:
        x, y = pos[name]
        spots += (f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{halo * 1.15:.2f}" fill="url(#bmkgRayGlow)" opacity="{bright:.2f}"/>'
                  f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{core:.2f}" fill="#FFFDF8" opacity="{0.30 + 0.35 * bright:.2f}"/>')
    out += f'<g filter="url(#bmkgCraterSoft)">{rays_svg}{spots}</g>'
    return out


def moon_disc_html(info: dict) -> str:
    """Render piringan bulan sebagai inline SVG murni, meniru bulan yang dilihat mata dari Bumi:
    - Permukaan kelabu netral (regolith) dengan maria, kawah & sinar sesuai selenografi asli, diputar
      mengikuti sudut paralaktik langit stasiun dan digeser sesuai librasi.
    - Butiran halus (noise) agar tidak tampak seperti gambar vektor yang mulus.
    - Terminator lembut; sisi dekat terminator meredup (matahari rendah), purnama datar tanpa bayangan.
    - Bagian gelap tampak samar oleh cahaya bumi (earthshine): hampir transparan saat cembung dan
      memudar total di tepi, sehingga tidak membentuk siluet lingkaran.
    - Halo tipis dan bulat (bukan mengikuti bentuk fase); saat bulan baru = 0 cahaya."""
    f = max(0.0, min(1.0, float(info["illum"])))
    rot_lit = info["rot_lit"]
    rot_tex = info["rot_tex"]
    lib_x = info.get("lib_x", 0.0)
    lib_y = info.get("lib_y", 0.0)
    lit_path = _lit_phase_path(f, 52.0)
    tex = _moon_texture()

    # Pendar bulan = hamburan cahaya di atmosfer Bumi (bulan sendiri tidak punya atmosfer):
    # paling terang menempel di tepi, lalu memudar cepat. Kekuatannya mengikuti kurva terang
    # fase (Allen): separuh bulan hanya ~9% dari purnama, dipangkatkan 0.4 agar tetap terlihat.
    if f <= 0.015 or not lit_path:
        glow_op = 0.0
        glow_layer = ""
    else:
        sudut = math.degrees(math.acos(2.0 * f - 1.0))              # sudut fase (0 = purnama)
        fluks = 10 ** (-0.4 * (0.026 * sudut + 4e-9 * sudut ** 4))  # terang relatif thd purnama
        glow_op = fluks ** 0.4
        # Bulan rendah tampak jingga karena cahayanya menembus atmosfer lebih tebal
        alt = info.get("alt", 45.0)
        warna = "#FFB870" if 0 <= alt < 10 else "#FFE0B5" if 10 <= alt < 25 else "#E6EEFF"
        geser = 7.0 * (1.0 - f)                                     # pusat pendar condong ke sisi terang
        stops = "".join(
            f'<stop offset="{o}" stop-color="{warna}" stop-opacity="{v}"/>'
            for o, v in ((0.50, 0.70), (0.58, 0.40), (0.67, 0.19), (0.80, 0.07), (1.0, 0.0))
        )
        # Sisi gelap tidak berpendar: aura dipudarkan mulai dari garis terminator
        batas = 52 + 52 * (1.0 - 2.0 * f) - 45 * max(0.0, 2.0 * f - 1.0)
        glow_layer = (
            f'<linearGradient id="bmkgLitFade" gradientUnits="userSpaceOnUse" '
            f'x1="{batas - 4:.1f}" y1="0" x2="{batas + 28:.1f}" y2="0">'
            f'<stop offset="0" stop-color="#000"/><stop offset="1" stop-color="#fff"/></linearGradient>'
            f'<mask id="bmkgLitSide" maskUnits="userSpaceOnUse" x="-60" y="-60" width="224" height="224">'
            f'<rect x="-60" y="-60" width="224" height="224" fill="url(#bmkgLitFade)"/></mask>'
            f'<radialGradient id="bmkgAura" gradientUnits="userSpaceOnUse" cx="52" cy="52" r="89">'
            f'{stops}</radialGradient>'
            # pendar hanya di LUAR cakram, supaya sisi gelap tidak ikut menyala
            f'<mask id="bmkgOutside" maskUnits="userSpaceOnUse" x="-44" y="-44" width="192" height="192">'
            f'<rect x="-44" y="-44" width="192" height="192" fill="#fff"/>'
            f'<circle cx="52" cy="52" r="51.5" fill="#000"/></mask>'
            f'<g mask="url(#bmkgOutside)" opacity="{glow_op:.3f}">'
            f'<g transform="rotate({rot_lit:.1f} 52 52)"><g mask="url(#bmkgLitSide)">'
            f'<circle cx="{52 + geser:.1f}" cy="52" r="89" fill="url(#bmkgAura)"/>'
            f'<path d="{lit_path}" fill="{warna}" opacity="0.75" filter="url(#bmkgMoonGlow)"/>'
            f'</g></g></g>'
        )

    shade = 0.18 * (1.0 - f) ** 0.7              # peredupan dekat terminator (0 saat purnama)
    earth_op = 0.05 + 0.20 * (1.0 - f) ** 2      # keterlihatan tekstur sisi gelap (earthshine)
    dark_op = 0.018 + 0.60 * (1.0 - f) ** 1.5     # cakram sisi gelap: 88% ≈ 0.13, bulan baru ≈ 0.70

    if lit_path:
        lit_layer = (
            f'<g mask="url(#bmkgMoonPhaseMask)">'
            f'<circle cx="52" cy="52" r="52" fill="url(#bmkgRegolith)"/>'
            f'<g transform="translate({lib_x:.1f} {lib_y:.1f}) rotate({rot_tex:.1f} 52 52)">{tex}</g>'
            f'<rect x="0" y="0" width="104" height="104" fill="#000" filter="url(#bmkgMottle)" opacity="0.30"/>'
            f'<rect x="0" y="0" width="104" height="104" fill="#000" filter="url(#bmkgGrain)" opacity="0.22"/>'
            f'<g transform="rotate({rot_lit:.1f} 52 52)">'
            f'<circle cx="52" cy="52" r="52" fill="url(#bmkgTermShade)"/></g>'
            f'<circle cx="52" cy="52" r="52" fill="url(#bmkgLimb)"/>'
            f'</g>'
        )
    else:
        lit_layer = ""

    lokasi = info.get("lokasi", "Jakarta")
    arah = info.get("arah", "")
    ket_langit = (f"ketinggian {info['alt']:.0f}° ({arah}) di atas horizon {lokasi}"
                  if info["alt"] >= 0 else f"{abs(info['alt']):.0f}° ({arah}) di bawah horizon {lokasi}")
    label = f"{info['nama']}, iluminasi {f * 100:.0f}%, {ket_langit}"
    wrap_cls = "moon-wrap moon-wrap--lit" if glow_op > 0 else "moon-wrap"

    svg = (
        f'<svg class="moon__svg" viewBox="-44 -44 192 192" aria-hidden="true">'
        f'<defs>'
        f'<clipPath id="bmkgMoonDisc"><circle cx="52" cy="52" r="52"/></clipPath>'
        f'<filter id="bmkgMoonGlow" x="-60%" y="-60%" width="220%" height="220%">'
        f'<feGaussianBlur in="SourceGraphic" stdDeviation="5"/>'
        f'</filter>'
        f'<filter id="bmkgTermBlur" x="-15%" y="-15%" width="130%" height="130%">'
        f'<feGaussianBlur stdDeviation="1.6"/>'
        f'</filter>'
        f'<filter id="bmkgMareBlur" x="-15%" y="-15%" width="130%" height="130%">'
        f'<feTurbulence type="fractalNoise" baseFrequency="0.07" numOctaves="3" seed="5" result="t"/>'
        f'<feDisplacementMap in="SourceGraphic" in2="t" scale="6" xChannelSelector="R" yChannelSelector="G" result="d"/>'
        f'<feGaussianBlur in="d" stdDeviation="2.0"/>'
        f'</filter>'
        f'<filter id="bmkgCraterSoft" x="-10%" y="-10%" width="120%" height="120%">'
        f'<feGaussianBlur stdDeviation="0.55"/>'
        f'</filter>'
        f'<filter id="bmkgSpeck" x="-5%" y="-5%" width="110%" height="110%">'
        f'<feGaussianBlur stdDeviation="0.28"/>'
        f'</filter>'
        f'<filter id="bmkgWash" x="-30%" y="-30%" width="160%" height="160%">'
        f'<feGaussianBlur stdDeviation="5"/>'
        f'</filter>'
        f'<filter id="bmkgSoftBlur" x="-20%" y="-20%" width="140%" height="140%">'
        f'<feGaussianBlur stdDeviation="1.3"/>'
        f'</filter>'
        f'<filter id="bmkgMottle" x="0" y="0" width="100%" height="100%">'
        f'<feTurbulence type="fractalNoise" baseFrequency="0.045" numOctaves="3" seed="11" result="n"/>'
        f'<feColorMatrix in="n" type="matrix" '
        f'values="0 0 0 0 0.55  0 0 0 0 0.45  0 0 0 0 0.35  0 0 0 1.4 -0.50"/>'
        f'</filter>'
        f'<filter id="bmkgGrain" x="0" y="0" width="100%" height="100%">'
        f'<feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" seed="7" result="n"/>'
        f'<feColorMatrix in="n" type="matrix" '
        f'values="0 0 0 0 0.20  0 0 0 0 0.19  0 0 0 0 0.18  0 0 0 1.6 -0.62"/>'
        f'</filter>'
        f'<mask id="bmkgMoonPhaseMask" maskUnits="userSpaceOnUse" x="0" y="0" width="104" height="104">'
        f'<rect x="0" y="0" width="104" height="104" fill="#000"/>'
        f'<g transform="rotate({rot_lit:.1f} 52 52)" filter="url(#bmkgTermBlur)">'
        f'<path d="{lit_path}" fill="#fff"/>'
        f'</g></mask>'
        f'<radialGradient id="bmkgDarkFade" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="#fff"/>'
        f'<stop offset="55%" stop-color="#fff"/>'
        f'<stop offset="100%" stop-color="#000"/>'
        f'</radialGradient>'
        f'<mask id="bmkgDarkMask" maskUnits="userSpaceOnUse" x="0" y="0" width="104" height="104">'
        f'<circle cx="52" cy="52" r="52" fill="url(#bmkgDarkFade)"/></mask>'
        f'<radialGradient id="bmkgEarthshine" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="#22354D"/>'
        f'<stop offset="72%" stop-color="#142238"/>'
        f'<stop offset="100%" stop-color="#0B1524"/>'
        f'</radialGradient>'
        f'<radialGradient id="bmkgRegolith" cx="50%" cy="50%" r="50%">'
        f'<stop offset="0%" stop-color="#FFFBF5"/>'
        f'<stop offset="60%" stop-color="#FBF3E7"/>'
        f'<stop offset="88%" stop-color="#F0E4D3"/>'
        f'<stop offset="100%" stop-color="#E0D0BB"/>'
        f'</radialGradient>'
        f'<linearGradient id="bmkgTermShade" x1="0" y1="0" x2="1" y2="0">'
        f'<stop offset="0" stop-color="#0B0E14" stop-opacity="{shade:.3f}"/>'
        f'<stop offset="0.55" stop-color="#0B0E14" stop-opacity="{shade * 0.35:.3f}"/>'
        f'<stop offset="1" stop-color="#0B0E14" stop-opacity="0"/>'
        f'</linearGradient>'
        f'<radialGradient id="bmkgLimb" cx="50%" cy="50%" r="50%">'
        f'<stop offset="86%" stop-color="#E8A27F" stop-opacity="0"/>'
        f'<stop offset="100%" stop-color="#E8A27F" stop-opacity="0.28"/>'
        f'</radialGradient>'
        f'<radialGradient id="bmkgRayGlow">'
        f'<stop offset="0%" stop-color="#FFFDF8" stop-opacity="0.55"/>'
        f'<stop offset="45%" stop-color="#FFFDF8" stop-opacity="0.18"/>'
        f'<stop offset="100%" stop-color="#FFFDF8" stop-opacity="0"/>'
        f'</radialGradient>'
        f'<radialGradient id="bmkgHighland">'
        f'<stop offset="0%" stop-color="#FFFDF8" stop-opacity="0.22"/>'
        f'<stop offset="100%" stop-color="#FFFDF8" stop-opacity="0"/>'
        f'</radialGradient>'
        f'</defs>'
        f'{glow_layer}'
        f'<g clip-path="url(#bmkgMoonDisc)">'
        f'<circle cx="52" cy="52" r="52" fill="url(#bmkgEarthshine)" '
        f'opacity="{dark_op:.3f}" mask="url(#bmkgDarkMask)"/>'
        f'<g transform="translate({lib_x:.1f} {lib_y:.1f}) rotate({rot_tex:.1f} 52 52)" '
        f'opacity="{earth_op:.3f}">{tex}</g>'
        f'{lit_layer}'
        f'</g></svg>'
    )
    return f'<div class="{wrap_cls}" role="img" aria-label="{label}" title="{label}">{svg}</div>'
         
def moon_widget_html(now: datetime, stn: Optional[Station] = None) -> str:
    mi = moon_info(now, stn)
    chip = {"spring": "background:rgba(251,191,36,.16);color:#FCD34D",
            "neap": "background:rgba(56,189,248,.14);color:#7DD3FC",
            "mid": "background:rgba(147,169,193,.14);color:#93A9C1"}[mi["tide_key"]]

    # Bahasa awam untuk pengunjung posko
    nama = {"Kuartal Pertama": "Bulan separuh (kuartal pertama)",
            "Kuartal Akhir": "Bulan separuh (kuartal akhir)"}.get(mi["nama"], mi["nama"])
    ket_pasut = {"spring": "Selisih pasang-surut biasanya besar",
                 "neap": "Selisih pasang-surut biasanya kecil",
                 "mid": "Selisih pasang-surut biasanya sedang"}[mi["tide_key"]]

    def fmt(dt: datetime) -> str:
        return f"{dt:%d} {BULAN_SINGKAT[dt.month - 1]}, {dt:%H:%M}"

    return (
        f'<div class="mw"><div class="mw__h">🌙 Kondisi bulan saat ini</div>'
        f'<div class="mw__r">{moon_disc_html(mi)}<div class="mw__t">'
        f'<div class="mw__n">{nama}</div>'
        f'<div class="mw__s">Bagian terang {mi["illum"] * 100:.0f}%, umur bulan {mi["umur"]:.1f} hari</div>'
        f'<div class="mw__tide" style="{chip}">{ket_pasut}</div>'
        f'<div class="mw__nx">Bulan baru berikutnya <b>{fmt(mi["next_new"])}</b><br>Purnama berikutnya <b>{fmt(mi["next_full"])}</b></div>'
        f'</div></div></div>'
    )


# =========================================================================
# 3c. FAKTOR ASTRONOMIS BULAN (jarak, perigee/apogee, deklinasi), hitungan lokal tanpa API
#     Suku utama teori ELP-2000/82 versi ringkas Meeus "Astronomical Algorithms" bab 47
#     (jarak, bujur dan lintang ekliptika bulan), lalu deklinasi dari transformasi ekliptika-ekuator.
#     Besaran geosentris: sama untuk semua stasiun. Akurasi cukup untuk tampilan operasional
#     (jarak beberapa puluh km, deklinasi sekitar 0.1 derajat, waktu perigee/apogee dalam hitungan menit).
# =========================================================================
MOON_MEAN_KM = 384400.0
MOON_PERIGEE_MIN_KM = 356400.0     # perigee terdekat yang mungkin
MOON_APOGEE_MAX_KM = 406700.0      # apogee terjauh yang mungkin
SPRING_PERIGEE_TOL_HARI = 2.0      # perigee dalam +-2 hari dari bulan baru/purnama = perigean spring

# (D, M, M', F, suku bujur [1e-6 derajat], suku jarak [meter])
_MOON_LR = [
    (0, 0, 1, 0, 6288774, -20905355), (2, 0, -1, 0, 1274027, -3699111),
    (2, 0, 0, 0, 658314, -2955968), (0, 0, 2, 0, 213618, -569925),
    (0, 1, 0, 0, -185116, 48888), (0, 0, 0, 2, -114332, -3149),
    (2, 0, -2, 0, 58793, 246158), (2, -1, -1, 0, 57066, -152138),
    (2, 0, 1, 0, 53322, -170733), (2, -1, 0, 0, 45758, -204586),
    (0, 1, -1, 0, -40923, -129620), (1, 0, 0, 0, -34720, 108743),
    (0, 1, 1, 0, -30383, 104755), (2, 0, 0, -2, 15327, 10321),
    (0, 0, 1, 2, -12528, 0), (0, 0, 1, -2, 10980, 79661),
    (4, 0, -1, 0, 10675, -34782), (0, 0, 3, 0, 10034, -23210),
    (4, 0, -2, 0, 8548, -21636), (2, 1, -1, 0, -7888, 24208),
    (2, 1, 0, 0, -6766, 30824), (1, 0, -1, 0, -5163, -8379),
    (1, 1, 0, 0, 4987, -16675), (2, -1, 1, 0, 4036, -12831),
    (2, 0, 2, 0, 3994, -10445), (4, 0, 0, 0, 3861, -11650),
    (2, 0, -3, 0, 3665, 14403), (0, 1, -2, 0, -2689, -7003),
]
# (D, M, M', F, suku lintang [1e-6 derajat])
_MOON_B = [
    (0, 0, 0, 1, 5128122), (0, 0, 1, 1, 280602), (0, 0, 1, -1, 277693),
    (2, 0, 0, -1, 173237), (2, 0, -1, 1, 55413), (2, 0, -1, -1, 46271),
    (2, 0, 0, 1, 32573), (0, 0, 2, 1, 17198), (2, 0, 1, -1, 9266),
    (0, 0, 2, -1, 8822), (2, -1, 0, -1, 8216), (2, 0, -2, -1, 4324),
    (2, 0, 1, 1, 4200), (2, 1, 0, -1, -3359), (2, -1, -1, 1, 2463),
    (2, -1, 0, 1, 2211), (2, -1, -1, -1, 2065), (0, 1, -1, -1, -1870),
    (4, 0, -1, -1, 1828), (0, 1, 0, 1, -1794), (0, 0, 0, 3, -1749),
    (0, 1, -1, 1, -1565), (1, 0, 0, 1, -1491), (0, 1, 1, 1, -1475),
    (0, 1, 1, -1, -1410), (0, 1, 0, -1, -1344), (1, 0, 0, -1, -1335),
    (0, 0, 3, 1, 1107),
]


def _moon_args(utc: datetime) -> tuple:
    jde = 2440587.5 + (utc - EPOCH_UNIX).total_seconds() / 86400 + DELTA_T_DETIK / 86400
    T = (jde - 2451545.0) / 36525
    Lp = 218.3164477 + 481267.88123421 * T - 0.0015786 * T**2 + T**3 / 538841 - T**4 / 65194000
    D = 297.8501921 + 445267.1114034 * T - 0.0018819 * T**2 + T**3 / 545868 - T**4 / 113065000
    M = 357.5291092 + 35999.0502909 * T - 0.0001536 * T**2 + T**3 / 24490000
    Mp = 134.9633964 + 477198.8675055 * T + 0.0087414 * T**2 + T**3 / 69699 - T**4 / 14712000
    F = 93.2720950 + 483202.0175233 * T - 0.0036539 * T**2 - T**3 / 3526000 + T**4 / 863310000
    E = 1 - 0.002516 * T - 0.0000074 * T**2
    return T, Lp, D, M, Mp, F, E


def _moon_equatorial_full(utc: datetime) -> tuple[float, float, float, float, float, float, float]:
    """Koordinat geosentris bulan lengkap: (ra, dec, lon_ecl, lat_ecl, dist_km, T, eps)."""
    T, Lp, D, M, Mp, F, E = _moon_args(utc)
    r = math.radians
    A1, A2, A3 = 119.75 + 131.849 * T, 53.09 + 479264.290 * T, 313.45 + 481266.484 * T
    sl = sum(c * E ** abs(m) * math.sin(r(d * D + m * M + mp * Mp + f * F)) for d, m, mp, f, c, _ in _MOON_LR)
    sl += 3958 * math.sin(r(A1)) + 1962 * math.sin(r(Lp - F)) + 318 * math.sin(r(A2))
    sr = sum(c * E ** abs(m) * math.cos(r(d * D + m * M + mp * Mp + f * F)) for d, m, mp, f, _, c in _MOON_LR if c)
    sb = sum(c * E ** abs(m) * math.sin(r(d * D + m * M + mp * Mp + f * F)) for d, m, mp, f, c in _MOON_B)
    sb += (-2235 * math.sin(r(Lp)) + 382 * math.sin(r(A3)) + 175 * math.sin(r(A1 - F))
           + 175 * math.sin(r(A1 + F)) + 127 * math.sin(r(Lp - Mp)) - 115 * math.sin(r(Lp + Mp)))
    dist_km = 385000.56 + sr / 1000.0
    lon_ecl = r((Lp + sl / 1e6) % 360)
    lat_ecl = r(sb / 1e6)
    eps = r(23.439291 - 0.0130042 * T)
    ra = math.atan2(math.sin(lon_ecl) * math.cos(eps) - math.tan(lat_ecl) * math.sin(eps), math.cos(lon_ecl))
    dec = math.asin(math.sin(lat_ecl) * math.cos(eps) + math.cos(lat_ecl) * math.sin(eps) * math.sin(lon_ecl))
    return ra, dec, lon_ecl, lat_ecl, dist_km, T, eps


def _moon_distance(utc: datetime) -> float:
    """Jarak pusat bumi ke pusat bulan (km)."""
    _, _, D, M, Mp, F, E = _moon_args(utc)
    r = math.radians
    sr = sum(c * E ** abs(m) * math.cos(r(d * D + m * M + mp * Mp + f * F))
             for d, m, mp, f, _sl, c in _MOON_LR if c)
    return 385000.56 + sr / 1000


def _moon_equatorial(utc: datetime) -> tuple[float, float, float, float]:
    """Asensio rekta & deklinasi bulan (radian), beserta T dan kemiringan ekliptika eps (radian)."""
    ra, dec, _, _, _, T, eps = _moon_equatorial_full(utc)
    return ra, dec, T, eps


def moon_declination(utc: datetime) -> float:
    """Deklinasi bulan (derajat, + utara / - selatan)."""
    _, dec, _, _ = _moon_equatorial(utc)
    return math.degrees(dec)


def _moon_extreme(utc: datetime, kind: str, direction: int = 1, step_h: int = 6,
                  max_days: int = 32) -> Optional[tuple[datetime, float]]:
    """Perigee (kind='min') atau apogee (kind='max') terdekat sesudah (direction=1) / sebelum (-1) `utc`.
    Pindai kasar tiap `step_h` jam, lalu haluskan dengan pencarian terner. Mengembalikan (waktu UT, jarak km)."""
    sg = 1.0 if kind == "max" else -1.0

    def f(t: datetime) -> float:
        return sg * _moon_distance(t)

    h = timedelta(hours=step_h * direction)
    t0, t1 = utc - h, utc
    f0, f1 = f(t0), f(t1)
    for _ in range(int(max_days * 24 / step_h)):
        t2 = t1 + h
        f2 = f(t2)
        if f1 >= f0 and f1 >= f2:
            a, b = (t0, t2) if direction > 0 else (t2, t0)
            for _ in range(40):
                m1, m2 = a + (b - a) / 3, b - (b - a) / 3
                if f(m1) < f(m2):
                    a = m1
                else:
                    b = m2
            t = a + (b - a) / 2
            if (t - utc) * direction >= timedelta(0):
                return t, _moon_distance(t)
        t0, f0, t1, f1 = t1, f1, t2, f2
    return None


def moon_astro(now_wib: datetime) -> dict:
    utc = now_wib - UTC_OFFSET_WIB
    dist = _moon_distance(utc)
    mendekat = _moon_distance(utc + timedelta(hours=1)) < dist
    dec = moon_declination(utc)
    peri_n, apo_n = _moon_extreme(utc, "min", 1), _moon_extreme(utc, "max", 1)
    peri_p = _moon_extreme(utc, "min", -1)
    sy = _syzygies(utc, utc)

    def gap_syzygy(peri: Optional[tuple[datetime, float]]) -> Optional[tuple[float, str]]:
        """Selisih (hari, + = perigee sesudah syzygy) ke bulan baru/purnama terdekat."""
        if peri is None:
            return None
        ev = min(sy, key=lambda e: abs((e[0] - peri[0]).total_seconds()))
        return (peri[0] - ev[0]).total_seconds() / 86400, ev[1]

    g_next, g_prev = gap_syzygy(peri_n), gap_syzygy(peri_p)
    flag_next = g_next is not None and abs(g_next[0]) <= SPRING_PERIGEE_TOL_HARI
    flag_prev = g_prev is not None and abs(g_prev[0]) <= SPRING_PERIGEE_TOL_HARI
    aktif = (flag_next and (peri_n[0] - utc) <= timedelta(days=7)) or \
            (flag_prev and (utc - peri_p[0]) <= timedelta(days=3))

    def wib(x):
        return None if x is None else (x[0] + UTC_OFFSET_WIB, x[1])

    return {"dist": dist, "mendekat": mendekat, "dec": dec,
            "peri": wib(peri_n), "apo": wib(apo_n),
            "gap_peri": g_next if flag_next else None, "pspring": aktif}


def astro_panel_html(now: datetime) -> str:
    a = moon_astro(now)

    def km(v: float) -> str:
        return f"{round(v, -2):,.0f}".replace(",", "\u00a0")

    def fmt(dt: datetime) -> str:
        return f"{dt:%d} {BULAN_SINGKAT[dt.month - 1]}, {dt:%H:%M}"

    d = a["dist"]
    pos = max(0.0, min(100.0, (d - MOON_PERIGEE_MIN_KM) / (MOON_APOGEE_MAX_KM - MOON_PERIGEE_MIN_KM) * 100))
    tren = "Mendekat" if a["mendekat"] else "Menjauh"
    chip = ('<span class="as__chip" title="Perigee berdekatan dengan bulan baru/purnama: '
            'pasang spring cenderung lebih tinggi dari biasanya">Perigean spring</span>') if a["pspring"] else ""

    def cell(key: str, val: str, sub: str, warn: str = "", tip: str = "") -> str:
        w = f'<div class="as__s w">{warn}</div>' if warn else ""
        return (f'<div class="as__c" title="{tip}"><div class="as__k">{key}</div><div class="as__n">{val}</div>'
                f'<div class="as__s">{sub}</div>{w}</div>')

    cells = ""
    if a["peri"]:
        warn = ""
        if a["gap_peri"]:
            gap, kind = a["gap_peri"]
            warn = (f'{abs(gap):.1f} hari {"setelah" if gap > 0 else "sebelum"} '
                    f'{"bulan baru" if kind == "new" else "purnama"}')
        cells += cell("Perigee berikutnya", fmt(a["peri"][0]), f'{km(a["peri"][1])} km', warn,
                      "Titik terdekat bulan ke bumi: gaya pasang maksimum")
    if a["apo"]:
        cells += cell("Apogee berikutnya", fmt(a["apo"][0]), f'{km(a["apo"][1])} km', "",
                      "Titik terjauh bulan dari bumi: gaya pasang minimum")
    dec = a["dec"]
    ket = ("Ketimpangan harian besar" if abs(dec) >= 18
           else "Ketimpangan harian kecil" if abs(dec) <= 8 else "Ketimpangan harian sedang")
    cells += cell("Deklinasi bulan", f'{abs(dec):.1f}° {"U" if dec >= 0 else "S"}', ket, "",
                  "Makin jauh bulan dari ekuator, makin besar beda dua pasang tinggi dalam sehari "
                  "(pasang tunggal makin dominan)")

    return (
        f'<div class="as">'
        f'<div class="as__h"><span>Faktor astronomis</span>{chip}</div>'
        f'<div class="as__d"><span class="as__v">{km(d)}<small>km</small></span>'
        f'<span class="as__t">{tren}, {d / MOON_MEAN_KM * 100:.1f}% jarak rata-rata</span></div>'
        f'<div><div class="as__bar" title="Jarak bulan saat ini di antara perigee terdekat dan apogee terjauh">'
        f'<i style="left:{pos:.1f}%"></i></div>'
        f'<div class="as__ends"><span>Perigee {km(MOON_PERIGEE_MIN_KM)}</span>'
        f'<span>Apogee {km(MOON_APOGEE_MAX_KM)}</span></div></div>'
        f'<div class="as__g">{cells}</div></div>'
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
            chip = f'<span class="lv" style="{lv_vars(lvl)}">{LEVELS[lvl]["label"]}</span>' if lvl and lvl != "aman" else ""
            if obs_ok:
                src, o = obs_ok[0]
                val = f'{o.value:.2f}<small>m</small>'
                meta = f'{src.short}, {"data terakhir" if o.stale else "obs."} {o.waktu:%H:%M}'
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
    logo = logo_b64()
    mark = (f'<div class="id-logo"><img src="data:image/png;base64,{logo}" alt="Logo BMKG"></div>'
            if logo else "")
    html(
        f"""
        <div class="mh">
          <div class="mh-l">
            <div class="id">{mark}<div>
              <div class="id-a">Stasiun Meteorologi Kelas I<br>Maritim Tanjung Priok</div>
              <div class="id-b">BMKG</div></div></div>
            <div><div class="mt">Monitoring Tinggi Muka Air Real-Time</div>
            <div class="ms">{stn.nama}, {stn.judul} &middot; Datum: {stn.datum}</div></div>
          </div>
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

    if level == "aman" and not any((o := obs[src.key]) and not o.stale for src in stn.obs):
        level = "tanpadata"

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
        jam = f"{o0.waktu:%H:%M}" if o0.waktu.date() == now.date() else f"{o0.waktu:%d %b %H:%M}"
        meta = f'<span class="meta">{"Data terakhir" if o0.stale else "Obs."} {jam} WIB</span>'
    elif h_now is not None:
        big, label = f"{h_now:.2f}", "Prediksi pasut saat ini (observasi tidak tersedia)"
        delta, meta = "", ""
    else:
        big, label, delta, meta = "N/A", "Data tidak tersedia", "", ""

    # Kalimat status
    if not thr_ok:
        msg = "Ambang waspada/awas belum ditetapkan, status rob tidak dihitung."
        chip_level = "netral"
    elif level not in ("aman", "tanpadata"):
        msg = f"Ambang {LEVELS[level]['label'].lower()} terlampaui pada: {', '.join(triggered)}."
        chip_level = level
    elif peak_level and peak_level != "aman":
        msg = (f"Potensi {LEVELS[peak_level]['label']} pukul {peak[1]:%H:%M} WIB, prediksi {peak[0]:.2f} m, "
               f"{fmt_countdown(peak[1] - now)} lagi.")
        chip_level = peak_level
    else:
        msg = ""                      # di bawah waspada / data tertunda: tanpa komentar
        chip_level = level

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

    badge = (f'<span class="bd" style="{lv_vars(level)}">{LEVELS[level]["label"]}</span>'
             if level in ("waspada", "awas", "netral") else "")
    pot = f'<div class="pot">{msg}</div>' if msg else ""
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
            <div class="row">{badge}{delta}{meta}</div>
            {pot}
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
        height=None,
        autosize=True,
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
            + "<div>"
            + (f'<span class="lv" style="{lv_vars(lvl)}">{LEVELS[lvl]["label"]}</span>' if lvl != "aman" else "")
            + f'<div class="pe">{fmt_countdown(t - now)} lagi</div></div></div>'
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
                       initial_sidebar_state="collapsed")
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
                st.plotly_chart(fig, use_container_width=True, height="stretch",
                                config={"displayModeBar": False, "responsive": True})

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
