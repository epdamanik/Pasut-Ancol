"""
Produk Prakiraan Pasang Surut (gambar PNG/PDF) untuk dashboard app_pasut.py.

Dua tata letak:
  - "harian"  : template Excel-style asli (24 batang + tabel jam), SATU gambar per hari.
  - "kontinu" : SATU gambar untuk 2-7 hari: kurva kontinu + penanda HW/LW (jam & tinggi)
                + tabel matriks tanggal x jam ke-1..24 + kolom maks/min harian.

Modul ini tidak menyentuh Streamlit. Input = DataFrame prediksi (sudah dalam datum yang diinginkan,
mis. LAT), keluaran = bytes file siap unduh.
"""
from __future__ import annotations

import io
import os
import textwrap
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

import matplotlib
import matplotlib.image as mimg
import matplotlib.patches as patches
import matplotlib.transforms as transforms
import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.figure import Figure

# ------------------------------------------------------------------ konfigurasi
MAX_HARI = 7            # rentang maksimum satu produk
DESIMAL = 1             # desimal pada label/tabel (template asli = 1)
MIN_SWING_HWLW = 0.08   # beda tinggi minimum (m) agar sebuah puncak/lembah diberi label
FONT_SERIF = ["Times New Roman", "Liberation Serif", "DejaVu Serif"]
BAR_BLUE, BAND_GRAY, GRID_GRAY, BORDER = "#4F81BD", "#F2F2F2", "#8C8C8C", "#595959"
C_WASPADA, C_AWAS = "#D69E00", "#C53030"

HARI_SINGKAT = ["SEN", "SEL", "RAB", "KAM", "JUM", "SAB", "MIN"]
HARI_PANJANG = ["SENIN", "SELASA", "RABU", "KAMIS", "JUMAT", "SABTU", "MINGGU"]
BULAN = ["JANUARI", "FEBRUARI", "MARET", "APRIL", "MEI", "JUNI", "JULI", "AGUSTUS",
         "SEPTEMBER", "OKTOBER", "NOVEMBER", "DESEMBER"]
BULAN3 = ["JAN", "FEB", "MAR", "APR", "MEI", "JUN", "JUL", "AGU", "SEP", "OKT", "NOV", "DES"]

CATATAN_LAT = ("Catatan datum: 0 m (LAT) adalah pendekatan dari muka air terendah pada data observasi stasiun, "
               "bukan LAT hasil analisis harmonik jangka panjang.")
DISCLAIMER = ("Prakiraan dihitung dari konstanta harmonik (komponen astronomis). Pengaruh cuaca "
              "(angin, tekanan udara, gelombang, debit sungai) tidak diperhitungkan.")


@dataclass(frozen=True)
class ProdukInfo:
    judul: str
    koordinat: Optional[str]        # None = baris koordinat tidak ditampilkan
    sumber: str                     # teks setelah "SUMBER DATA REALTIME"
    sumber_logo: bool               # True = tampilkan logo Pushidrosal di footer
    datum: str                      # singkat, mis. "LAT" / "LAT (sementara)"
    metode: str = ""                # kalimat metode prakiraan (setelah "Prakiraan: ")


PRODUK: dict[str, ProdukInfo] = {
    "priok": ProdukInfo(
        "PRAKIRAAN TINGGI PASANG SURUT TANJUNG PRIOK",
        '(Lintang 06° 05\' 45" S, Bujur 106° 53\' 10" T)',
        "AWS Maritim Tanjung Priok (BMKG) dan TMA Pintu Air Pasar Ikan I (DSDA)",
        False, "LAT",
        "analisis harmonik data TMA Pasar Ikan I (DSDA) tahun 2025 s.d. 2027."),
    "cirebon": ProdukInfo(
        "PRAKIRAAN TINGGI PASANG SURUT CIREBON",
        '(Lintang 06° 42\' 59" S, Bujur 108° 34\' 17" T)',   # -6.716258, 108.571275 (telemetri Pushidrosal)
        "Telemetri Pusat Hidrografi dan Oseanografi TNI Angkatan Laut (telemetri.pushidrosal.id)",
        True, "LAT (sementara)",
        "disusun BMKG melalui analisis harmonik data telemetri PUSHIDROSAL Stasiun Cirebon tahun 2023 s.d. 2026."),
    "seribu": ProdukInfo(
        "PRAKIRAAN TINGGI PASANG SURUT KEPULAUAN SERIBU",
        None,   # TODO isi koordinat AWS Kep. Seribu
        "AWS Maritim Kepulauan Seribu (BMKG)",
        False, "LAT (sementara)",
        "analisis harmonik (UTide) data AWS Maritim Kepulauan Seribu tahun 2026."),
"patimban": ProdukInfo(
        "PRAKIRAAN TINGGI PASANG SURUT PATIMBAN",
        '(Lintang 06° 14\' 01" S, Bujur 107° 54\' 30" T)',   # -6.233567, 107.908435
        "AWS Maritim Patimban (BMKG)",
        False, "Datum stasiun",
        "analisis harmonik (UTide) data AWS Maritim Patimban."),
}


# ------------------------------------------------------------------ util data
def _periode_str(d0: date, d1: date) -> str:
    if d0 == d1:
        return f"TANGGAL {d0.day} {BULAN[d0.month - 1]} {d0.year}"
    if (d0.year, d0.month) == (d1.year, d1.month):
        return f"TANGGAL {d0.day} – {d1.day} {BULAN[d0.month - 1]} {d0.year}"
    if d0.year == d1.year:
        return f"TANGGAL {d0.day} {BULAN[d0.month - 1]} – {d1.day} {BULAN[d1.month - 1]} {d0.year}"
    return (f"TANGGAL {d0.day} {BULAN[d0.month - 1]} {d0.year} – "
            f"{d1.day} {BULAN[d1.month - 1]} {d1.year}")


def _hourly(df: pd.DataFrame, col_t: str, col_v: str, d0: date, d1: date) -> pd.Series:
    """Deret per jam dari 00:00 d0 sampai 00:00 hari sesudah d1 (jam ekstra untuk menutup kurva)."""
    s = df.set_index(col_t)[col_v].sort_index().resample("1h").mean()
    start = datetime.combine(d0, time.min)
    idx = pd.date_range(start, start + timedelta(days=(d1 - d0).days + 1), freq="1h")
    return s.reindex(idx)


def _merge_same(ext: list) -> list:
    res: list = []
    for e in ext:
        if res and res[-1][2] == e[2]:
            better = e[1] > res[-1][1] if e[2] == "hi" else e[1] < res[-1][1]
            if better:
                res[-1] = e
        else:
            res.append(e)
    return res


def _extrema(s: pd.Series) -> list[tuple[datetime, float, str]]:
    """Puncak (hi) dan lembah (lo) dari deret per jam, dihaluskan parabola 3 titik (waktu & tinggi
    sub-jam), lalu riak kecil (< MIN_SWING_HWLW) dibuang."""
    v, t = s.values.astype(float), s.index.to_pydatetime()
    ext = []
    for i in range(1, len(v) - 1):
        a, b, c = v[i - 1], v[i], v[i + 1]
        if np.isnan([a, b, c]).any():
            continue
        if (b >= a and b > c) or (b > a and b >= c):
            kind = "hi"
        elif (b <= a and b < c) or (b < a and b <= c):
            kind = "lo"
        else:
            continue
        den = a - 2 * b + c
        off = 0.0 if den == 0 else float(np.clip(0.5 * (a - c) / den, -0.5, 0.5))
        ext.append((t[i] + timedelta(hours=off), b - 0.25 * (a - c) * off, kind))
    ext = _merge_same(ext)
    changed = True
    while changed and len(ext) > 2:
        changed = False
        for i in range(len(ext) - 1):
            if abs(ext[i][1] - ext[i + 1][1]) < MIN_SWING_HWLW:
                del ext[i:i + 2]
                ext = _merge_same(ext)
                changed = True
                break
    return ext


def _smooth(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    m = ~np.isnan(y)
    xs, ys = x[m], y[m]
    xd = np.arange(xs[0], xs[-1] + 1e-9, 1 / 12)
    try:
        from scipy.interpolate import PchipInterpolator
        return xd, PchipInterpolator(xs, ys)(xd)
    except Exception:
        return xd, np.interp(xd, xs, ys)


def _thr_items(thr: Optional[tuple], vmax: float) -> list[tuple[float, str, str]]:
    """Garis ambang yang relevan (hanya bila puncak prakiraan sudah mendekati ambang)."""
    if not thr or thr[0] is None or thr[1] is None:
        return []
    w, a, resmi = thr
    suf = "" if resmi else " (sementara)"
    out = []
    if vmax >= w - 0.4:
        out.append((w, C_WASPADA, f"WASPADA {w:.2f} m{suf}"))
    if vmax >= a - 0.4:
        out.append((a, C_AWAS, f"AWAS {a:.2f} m{suf}"))
    return out


# ------------------------------------------------------------------ komponen gambar
def _header(fig: Figure, info: ProdukInfo, periode: str, H: float) -> None:
    ys = [0.40, 0.70, 0.98] if info.koordinat else [0.40, 0.74]
    lines = [(info.judul, 15.5)] + ([(info.koordinat, 15.0)] if info.koordinat else []) + [(periode, 12.5)]
    for (txt, fs), y in zip(lines, ys):
        fig.text(0.515, 1 - y / H, txt, ha="center", va="center", fontsize=fs, fontweight="bold")


def _notes(info: ProdukInfo, datum: str, axis_start: Optional[float] = None) -> list[str]:
    """Baris catatan di paling bawah gambar (atas ke bawah)."""
    out = [f"Prakiraan: {info.metode}"] if info.metode else []
    out.append(DISCLAIMER)
    if datum.upper().startswith("LAT"):
        out.append(CATATAN_LAT)
    if axis_start is not None:
        out.append(f"Sumbu tinggi dimulai dari {axis_start:.1f} m (bukan 0); perhatikan skala "
                   f"saat membandingkan tinggi antarjam.")
    return out


def _reserve(n_notes: int) -> float:
    """Tinggi (inci) area bawah: catatan rapat + footer logo/sumber."""
    return (0.16 + max(0, n_notes - 1) * 0.17) + 0.22 + 0.85


def _footer(fig: Figure, info: ProdukInfo, logos: dict, W: float, H: float,
            issued: Optional[datetime], notes: list[str]) -> None:
    lw = lh = 0.62
    nh = 0.16 + max(0, len(notes) - 1) * 0.17      # tinggi baris catatan teratas dari dasar
    y0 = nh + 0.22                                 # dasar logo/footer
    sans = dict(family="sans-serif", fontweight="bold", color="black", ha="left", va="center")

    for i, txt in enumerate(notes):                # catatan rapat, rata kiri, paling bawah
        fig.text(0.7 / W, (nh - i * 0.17) / H, txt, ha="left", va="center", fontsize=8, style="italic",
                 color="#404040", family="sans-serif")
    if issued:
        fig.text((W - 0.45) / W, 0.16 / H,
                 f"Diterbitkan: {issued.day} {BULAN3[issued.month - 1]} {issued.year} "
                 f"{issued:%H.%M} WIB", ha="right", va="center", fontsize=7.5, color="#666666",
                 family="sans-serif")

    def put_logo(x: float, path: Optional[str]) -> bool:
        if path and os.path.exists(path):
            ax = fig.add_axes([x / W, y0 / H, lw / W, lh / H])
            ax.imshow(mimg.imread(path))
            ax.axis("off")
            return True
        return False

    xl = 0.7
    has = put_logo(xl, logos.get("bmkg"))
    xt = xl + (lw + 0.12 if has else 0.0)
    fig.text(xt / W, (y0 + 0.42) / H, "BADAN METEOROLOGI KLIMATOLOGI DAN GEOFISIKA", fontsize=10.2, **sans)
    fig.text(xt / W, (y0 + 0.19) / H, "Stasiun Meteorologi Maritim Klas I Tanjung Priok Jakarta",
             fontsize=10.0, **sans)

    # blok sumber data: header + baris sumber dipusatkan secara vertikal ke tengah logo / blok BMKG
    xr = W * 0.55
    x2 = xr
    if info.sumber_logo and put_logo(xr, logos.get("pushidrosal")):
        x2 = xr + lw + 0.12
    wrapped = textwrap.wrap(info.sumber, 50 if x2 > xr else 58)[:3]
    lines = ["SUMBER DATA REALTIME"] + wrapped
    gap = 0.19                                   # jarak antar baris (inci)
    yc = y0 + lh / 2                             # sejajar tengah logo & blok BMKG
    for i, ln in enumerate(lines):
        y = yc + (len(lines) - 1) * gap / 2 - i * gap
        fig.text((xr if i == 0 else x2) / W, y / H, ln, fontsize=9.6, **sans)


def _frame(fig: Figure) -> None:
    fig.add_artist(patches.Rectangle((0.004, 0.006), 0.992, 0.988, transform=fig.transFigure,
                                     facecolor="none", edgecolor="#808080", linewidth=1.0))


def _note(fig: Figure, txt: str, y_in: float, H: float, size: float = 8, style: str = "italic",
          x: float = 0.5, ha: str = "center") -> None:
    fig.text(x, 1 - y_in / H, txt, ha=ha, va="center", fontsize=size, style=style, color="#404040",
             family="sans-serif")


# ------------------------------------------------------------------ tata letak HARIAN
def _fig_harian(values: np.ndarray, d: date, info: ProdukInfo, logos: dict, issued, datum: str,
                thr, y_floor: Optional[float] = None) -> Figure:
    vals = np.round(values, DESIMAL)
    vmin = np.nanmin(vals) if not np.all(np.isnan(vals)) else 0.0
    # LAT: sumbu selalu dari 0. Datum stasiun: sumbu dipotong di sekitar data terendah (y_floor).
    cut = y_floor is not None and not datum.upper().startswith("LAT")
    if cut:
        y_min = float(np.floor(min(y_floor, vmin) / 0.2) * 0.2)     # mis. 1.1 -> 1.0
    else:
        y_min = 0.0 if vmin >= 0 else np.floor(vmin / 0.2) * 0.2
    notes = _notes(info, datum, y_min if cut else None)
    W, H = 14.0, 7.95 + _reserve(len(notes))
    fig = Figure(figsize=(W, H), dpi=100, facecolor="white")
    _frame(fig)
    _header(fig, info, f"TANGGAL {d.day} {BULAN[d.month - 1]} {d.year}", H)

    top_in, plot_h = 1.30, 5.5
    ax = fig.add_axes([0.135, 1 - (top_in + plot_h) / H, 0.835, plot_h / H])
    hours = np.arange(1, 25)

    vmax = np.nanmax(vals) if not np.all(np.isnan(vals)) else 1.0
    items = _thr_items(thr, vmax)
    top_need = max([vmax + 0.06] + [t[0] + 0.1 for t in items])
    y_max = max(y_min + 0.4, np.ceil(top_need / 0.2) * 0.2)
    ticks = np.round(np.arange(y_min, y_max + 0.001, 0.2), 1)
    ax.set_xlim(0.5, 24.5)
    ax.set_ylim(y_min, y_max)

    for i in range(len(ticks) - 1):
        if i % 2 == 1:
            ax.axhspan(ticks[i], ticks[i + 1], facecolor=BAND_GRAY, edgecolor="none", zorder=0)
    for y in ticks[1:-1]:
        ax.axhline(y, color=GRID_GRAY, linewidth=0.65, zorder=1)
    for val, col, lab in items:
        ax.axhline(val, color=col, linewidth=1.3, linestyle="--", zorder=2)
        ax.text(24.4, val, lab, ha="right", va="bottom", fontsize=9, color=col, fontweight="bold", zorder=5)
    for sp in ax.spines.values():
        sp.set_edgecolor(BORDER)
        sp.set_linewidth(0.85)
        sp.set_zorder(4)
    ax.set_xticks([])
    ax.set_yticks([])
    # angka sumbu-Y (di versi awal tidak digambar)
    ytr = transforms.blended_transform_factory(ax.transAxes, ax.transData)
    for y in ticks:
        ax.text(-0.008, y, f"{y:.1f}", transform=ytr, ha="right", va="center", fontsize=10.5, clip_on=False)
    fig.text(0.052, 1 - (top_in + plot_h / 2) / H, f"TINGGI (m)\nterhadap {datum}", ha="center",
             va="center", rotation=90, fontsize=11.5, fontweight="bold", linespacing=1.3)

    bars = ax.bar(hours, vals, width=0.43, color=BAR_BLUE, edgecolor="none", zorder=3)
    for bar, v in zip(bars, vals):
        if not np.isnan(v):
            ax.text(bar.get_x() + bar.get_width() / 2, v + (y_max - y_min) * 0.018, f"{v:.{DESIMAL}f}",
                    ha="center", va="bottom", fontsize=10.5, zorder=5)

    # tabel menempel di bawah sumbu-X
    tr = transforms.blended_transform_factory(ax.transData, ax.transAxes)
    rh, x_stub = 0.062, -1.75
    for h, v in zip(hours, vals):
        for k, txt in enumerate([str(h), "-" if np.isnan(v) else f"{v:.{DESIMAL}f}"]):
            ax.add_patch(patches.Rectangle((h - 0.5, -rh * (k + 1)), 1.0, rh, transform=tr, facecolor="white",
                                           edgecolor=BORDER, linewidth=0.75, clip_on=False, zorder=4))
            ax.text(h, -rh * (k + 0.5), txt, transform=tr, ha="center", va="center", fontsize=10.5,
                    fontweight="bold", clip_on=False, zorder=5)
    ax.add_patch(patches.Rectangle((x_stub, -2 * rh), 0.5 - x_stub, rh, transform=tr, facecolor="white",
                                   edgecolor=BORDER, linewidth=0.75, clip_on=False, zorder=4))
    ax.add_patch(patches.Rectangle((x_stub + 0.16, -2 * rh + rh * 0.30), 0.24, rh * 0.40, transform=tr,
                                   facecolor=BAR_BLUE, edgecolor="none", clip_on=False, zorder=5))
    ax.text(x_stub + 0.50, -1.5 * rh, d.strftime("%d/%m/%Y"), transform=tr, ha="left", va="center",
            fontsize=10.2, fontweight="bold", clip_on=False, zorder=5)
    ax.text(x_stub + 0.50, -0.5 * rh, "JAM KE-", transform=tr, ha="left", va="center", fontsize=9.5,
            fontweight="bold", clip_on=False, zorder=5)
    ax.text(12.5, -2 * rh - 0.045, "WAKTU (WIB)", transform=tr, ha="center", va="center", fontsize=10.5,
            fontweight="bold", clip_on=False)

    _footer(fig, info, logos, W, H, issued, notes)
    return fig


# ------------------------------------------------------------------ tata letak KONTINU
def _fig_kontinu(s: pd.Series, d0: date, d1: date, info: ProdukInfo, logos: dict, issued, datum: str,
                 thr) -> Figure:
    n = (d1 - d0).days + 1
    W = 14.0
    mat_top, rh, hh = 6.20, 0.30, 0.34
    notes = _notes(info, datum)
    H = mat_top + hh + rh * n + 0.45 + _reserve(len(notes))
    fig = Figure(figsize=(W, H), dpi=100, facecolor="white")
    _frame(fig)
    _header(fig, info, _periode_str(d0, d1), H)

    # ---------------- kurva kontinu
    c_top, c_h, c_left, c_right = 1.55, 3.9, 0.95, 0.60
    ax = fig.add_axes([c_left / W, 1 - (c_top + c_h) / H, (W - c_left - c_right) / W, c_h / H])
    x0 = datetime.combine(d0, time.min)
    x = np.array([(t - x0).total_seconds() / 3600 for t in s.index.to_pydatetime()])
    y = s.values.astype(float)
    x_end = 24.0 * n if not np.isnan(y[-1]) else 24.0 * n - 1
    ax.set_xlim(0, x_end)

    vmax, vmin = np.nanmax(y), np.nanmin(y)
    items = _thr_items(thr, vmax)
    span = max(0.4, vmax - vmin)
    hi_lim = max([vmax + 0.22 * span] + [t[0] + 0.1 for t in items])
    lo_lim = vmin - 0.18 * span
    if datum.upper().startswith("LAT"):      # nol bermakna hanya di LAT
        lo_lim = min(lo_lim, 0.0 if vmin >= 0 else vmin - 0.1)
    ax.set_ylim(lo_lim, hi_lim)
    step = 0.2 if (hi_lim - lo_lim) <= 2.4 else 0.5
    yt = np.arange(np.ceil(lo_lim / step) * step, hi_lim + 1e-9, step)
    ax.set_yticks(yt)
    ax.set_yticklabels([f"{v:.1f}" for v in yt], fontsize=10.5)
    ax.grid(axis="y", color="#D0D0D0", linewidth=0.7, zorder=1)

    for k in range(n):
        if k % 2 == 1:
            ax.axvspan(24 * k, 24 * (k + 1), facecolor=BAND_GRAY, edgecolor="none", zorder=0)
    for k in range(1, n):
        ax.axvline(24 * k, color=BORDER, linewidth=0.9, zorder=2)
    trx = transforms.blended_transform_factory(ax.transData, ax.transAxes)
    for k in range(n):
        dd = d0 + timedelta(days=k)
        ax.text(24 * k + 12, 1.012, f"{HARI_PANJANG[dd.weekday()]}, {dd.day} {BULAN3[dd.month - 1]}",
                transform=trx, ha="center", va="bottom", fontsize=9.5, fontweight="bold", clip_on=False)

    xd, yd = _smooth(x, y)
    ax.fill_between(xd, lo_lim, yd, color=BAR_BLUE, alpha=0.22, linewidth=0, zorder=2)
    ax.plot(xd, yd, color="#1F4E79", linewidth=1.9, zorder=4, label="Prakiraan")
    ax.plot(x, y, linestyle="none", marker="o", markersize=2.6, color="#1F4E79", zorder=4)

    for val, col, lab in items:
        ax.axhline(val, color=col, linewidth=1.3, linestyle="--", zorder=3)
        ax.text(0.4, val, lab, ha="left", va="bottom", fontsize=9, color=col, fontweight="bold",
                zorder=5)

    ext = _extrema(s)
    first_hi = first_lo = True
    for t, v, kind in ext:
        xe = (t - x0).total_seconds() / 3600
        if not (0 <= xe <= x_end):
            continue
        col = "#C0392B" if kind == "hi" else "#2E75B6"
        lab = ("Puncak (HW)" if kind == "hi" else "Lembah (LW)") if (first_hi if kind == "hi" else first_lo) else None
        first_hi, first_lo = (False if kind == "hi" else first_hi), (False if kind == "lo" else first_lo)
        ax.plot([xe], [v], marker="o", markersize=6, color=col, markeredgecolor="white", zorder=6, label=lab,
                linestyle="none")
        ax.annotate(f"{v:.{DESIMAL}f}\n{t:%H:%M}", (xe, v), xytext=(0, 8 if kind == "hi" else -8),
                    textcoords="offset points", ha="center", va="bottom" if kind == "hi" else "top",
                    fontsize=8.6, fontweight="bold", color=col, zorder=7, linespacing=1.05)

    tstep = 3 if n <= 2 else 6
    ticks = np.arange(0, x_end + 1e-9, tstep)
    ax.set_xticks(ticks)
    ax.set_xticklabels([f"{int(h % 24):02d}" for h in ticks], fontsize=9.5)
    ax.set_xlabel("WAKTU (WIB)", fontsize=10.5, fontweight="bold", labelpad=6)
    for sp in ax.spines.values():
        sp.set_edgecolor(BORDER)
        sp.set_linewidth(0.85)
    ax.legend(loc="upper right", bbox_to_anchor=(1.0, -0.085), fontsize=8.5, frameon=False, ncol=3)
    fig.text(0.30 / W, 1 - (c_top + c_h / 2) / H, f"TINGGI (m)\nterhadap {datum}", ha="center", va="center",
             rotation=90, fontsize=11.5, fontweight="bold", linespacing=1.3)

    # ---------------- matriks tanggal x jam
    ml = 0.60
    d_w, e_w = 1.45, 0.95
    h_w = (W - 2 * ml - d_w - 2 * e_w) / 24
    Wt, Ht = W - 2 * ml, hh + rh * n
    axm = fig.add_axes([ml / W, 1 - (mat_top + Ht) / H, Wt / W, Ht / H])
    axm.set_xlim(0, Wt)
    axm.set_ylim(Ht, 0)
    axm.axis("off")

    def cell(xx, yy, ww, hh_, txt, fs=8.2, bold=False, fc="white", ha="center", pad=0.0):
        axm.add_patch(patches.Rectangle((xx, yy), ww, hh_, facecolor=fc, edgecolor=BORDER, linewidth=0.7))
        axm.text(xx + (pad if ha == "left" else ww / 2), yy + hh_ / 2, txt, ha=ha, va="center", fontsize=fs,
                 fontweight="bold" if bold else "normal")

    cell(0, 0, d_w, hh, "TANGGAL  \\  JAM KE-", 8, True, "#D9E2F3")
    for j in range(24):
        cell(d_w + j * h_w, 0, h_w, hh, str(j + 1), 8.2, True, "#D9E2F3")
    cell(d_w + 24 * h_w, 0, e_w, hh, "MAKS (jam)", 8, True, "#D9E2F3")
    cell(d_w + 24 * h_w + e_w, 0, e_w, hh, "MIN (jam)", 8, True, "#D9E2F3")

    for r in range(n):
        dd = d0 + timedelta(days=r)
        row = np.round(s.values[r * 24:(r + 1) * 24].astype(float), DESIMAL)
        yy = hh + r * rh
        cell(0, yy, d_w, rh, f"{HARI_SINGKAT[dd.weekday()]} {dd:%d/%m/%Y}", 8.2, True, ha="left", pad=0.07)
        ok = ~np.isnan(row)
        j_max = int(np.nanargmax(row)) if ok.any() else -1
        j_min = int(np.nanargmin(row)) if ok.any() else -1
        for j in range(24):
            fc = "#FADBD8" if j == j_max else "#D6EAF8" if j == j_min else "white"
            cell(d_w + j * h_w, yy, h_w, rh, "-" if np.isnan(row[j]) else f"{row[j]:.{DESIMAL}f}", 8.2,
                 j in (j_max, j_min), fc)
        if ok.any():
            cell(d_w + 24 * h_w, yy, e_w, rh, f"{row[j_max]:.{DESIMAL}f}  ({j_max:02d}:00)", 8.2, True, "#FADBD8")
            cell(d_w + 24 * h_w + e_w, yy, e_w, rh, f"{row[j_min]:.{DESIMAL}f}  ({j_min:02d}:00)", 8.2, True,
                 "#D6EAF8")
        else:
            cell(d_w + 24 * h_w, yy, e_w, rh, "-")
            cell(d_w + 24 * h_w + e_w, yy, e_w, rh, "-")

    y_note = mat_top + Ht + 0.17
    _note(fig, "Jam ke-1 = pukul 00.00 WIB, jam ke-24 = pukul 23.00 WIB. Sel merah = tertinggi harian, "
               "sel biru = terendah harian (per jam).", y_note, H, 8, "normal", x=ml / W, ha="left")
    _footer(fig, info, logos, W, H, issued, notes)
    return fig


# ------------------------------------------------------------------ keluaran
def _png(fig: Figure, dpi: int) -> bytes:
    FigureCanvasAgg(fig)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="white")
    return buf.getvalue()


def _pdf(figs: list[Figure]) -> bytes:
    buf = io.BytesIO()
    with PdfPages(buf) as pdf:
        for f in figs:
            FigureCanvasAgg(f)
            pdf.savefig(f, facecolor="white")
    return buf.getvalue()


def build_prakiraan(df: pd.DataFrame, col_t: str, col_v: str, d0: date, d1: date, stn_key: str,
                    layout: str = "kontinu", *, thr: Optional[tuple] = None,
                    datum_note: Optional[str] = None, logo_bmkg: Optional[str] = None,
                    logo_pushidrosal: Optional[str] = None, issued: Optional[datetime] = None,
                    dpi: int = 250, y_floor: Optional[float] = None) -> dict:
    """
    df: prediksi (kolom waktu `col_t`, nilai `col_v`) SUDAH dalam datum produk (mis. LAT).
    thr: (waspada, awas, resmi) dalam datum yang sama, atau None (tanpa garis ambang).
    y_floor: hanya untuk datum non-LAT (mis. datum stasiun), layout harian: nilai terendah observasi;
             dasar sumbu dibulatkan turun ke kelipatan 0.2. Diabaikan untuk LAT (selalu dari 0).
    Mengembalikan {"files": [(nama, bytes, mime)], "previews": [(caption, png_bytes)], "warnings": [str]}.
    """
    n = (d1 - d0).days + 1
    if n < 1 or n > MAX_HARI:
        raise ValueError(f"Rentang harus 1 sampai {MAX_HARI} hari.")
    info = PRODUK[stn_key]
    datum = datum_note or info.datum
    logos = {"bmkg": logo_bmkg, "pushidrosal": logo_pushidrosal}
    s = _hourly(df, col_t, col_v, d0, d1)
    warnings: list[str] = []
    tag = f"{d0:%Y%m%d}" + (f"-{d1:%Y%m%d}" if n > 1 else "")
    base = f"Prakiraan_Pasut_{stn_key}_{tag}"

    import matplotlib as mpl
    rc = {"font.family": "serif", "font.serif": FONT_SERIF, "axes.unicode_minus": False}
    files, previews, figs = [], [], []
    with mpl.rc_context(rc):
        if layout == "kontinu" and n > 1:
            if s.iloc[:-1].isna().all():
                raise ValueError("Tidak ada data prediksi pada rentang ini.")
            if s.iloc[:-1].isna().any():
                warnings.append(f"{int(s.iloc[:-1].isna().sum())} jam tanpa data prediksi (ditandai '-').")
            figs = [_fig_kontinu(s, d0, d1, info, logos, issued, datum, thr)]
            png = _png(figs[0], dpi)
            files.append((f"{base}_kontinu.png", png, "image/png"))
            previews.append((_periode_str(d0, d1).title(), png))
        else:
            pngs = []
            for k in range(n):
                dd = d0 + timedelta(days=k)
                vals = s.values[k * 24:(k + 1) * 24].astype(float)
                if np.isnan(vals).all():
                    warnings.append(f"{dd:%d/%m/%Y}: tidak ada data prediksi, dilewati.")
                    continue
                if np.isnan(vals).any():
                    warnings.append(f"{dd:%d/%m/%Y}: {int(np.isnan(vals).sum())} jam kosong.")
                fig = _fig_harian(vals, dd, info, logos, issued, datum, thr, y_floor)
                figs.append(fig)
                png = _png(fig, dpi)
                pngs.append((f"Prakiraan_Pasut_{stn_key}_{dd:%Y%m%d}.png", png))
                previews.append((f"{HARI_PANJANG[dd.weekday()].title()}, {dd:%d/%m/%Y}", png))
            if not figs:
                raise ValueError("Tidak ada data prediksi pada rentang ini.")
            if len(pngs) == 1:
                files.append((pngs[0][0], pngs[0][1], "image/png"))
            else:
                zbuf = io.BytesIO()
                with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_STORED) as z:
                    for nm, b in pngs:
                        z.writestr(nm, b)
                files.append((f"{base}_harian.zip", zbuf.getvalue(), "application/zip"))
        files.append((f"{base}.pdf", _pdf(figs), "application/pdf"))
    return {"files": files, "previews": previews, "warnings": warnings}
