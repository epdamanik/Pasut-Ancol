"""
UI 'Buat prakiraan pasut' untuk app_pasut.py (tombol + dialog + unduhan).
Dipakai dari app_pasut.py lewat dua baris:
    import prakiraan_ui as pk_ui                       # bagian import
    pk_ui.render_launcher(stn, now, globals())         # di render_sidebar_bottom, sebelum expander "Sumber data"
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

import streamlit as st

import prakiraan_pasut as pp

FILE_LOGO_PUSHIDROSAL = "logo_pushidrosal.png"   # opsional; footer Cirebon tanpa logo bila belum ada
_APP: dict = {}                                   # namespace app_pasut (STATIONS, with_datum, dst.)


@st.cache_data(ttl=1800, show_spinner=False)
def _produk(stn_key, d0, d1, layout, show_thr, datum_mode, mtime, issued_key):
    A = _APP
    stn = A["with_datum"](A["STATIONS"][stn_key], datum_mode)       # DATUM_LAT atau DATUM_SENSOR
    df, tc, vc = A["load_prediction"](stn)
    if df is None or df.empty:
        raise ValueError("Berkas prediksi belum tersedia.")
    thr = (stn.thr_waspada, stn.thr_awas, stn.thr_resmi) if (show_thr and A["has_thr"](stn)) else None
    sekarang, _ = A["get_current_time_jakarta"]()
    return pp.build_prakiraan(
        df, tc, vc, d0, d1, stn_key, layout, thr=thr,
        datum_note=None if stn.shift else "datum stasiun",           # None = label LAT bawaan
        logo_bmkg=A["FILE_LOGO"], logo_pushidrosal=FILE_LOGO_PUSHIDROSAL,
        issued=sekarang.replace(tzinfo=None),
        # Datum stasiun: sumbu harian dipotong di sekitar data terendah (= offset LAT di datum sensor).
        # Diabaikan otomatis oleh prakiraan_pasut bila datum LAT (sumbu selalu dari 0).
        y_floor=A["STATIONS"][stn_key].lat_offset)


@st.dialog("Prakiraan pasut", width="large")
def _dialog(stn_key, d0, d1, layout, show_thr, datum_mode):
    stn = _APP["STATIONS"][stn_key]
    path = next((p for p in stn.prediksi_candidates if os.path.exists(p)), None)
    try:
        with st.spinner("Membuat grafik..."):
            now = datetime.now()
            res = _produk(stn_key, d0, d1, layout, show_thr, datum_mode,
                          os.path.getmtime(path) if path else 0.0,
                          now.strftime("%Y%m%d%H") + str(now.minute // 30))
    except Exception as e:
        st.error(str(e))
        return
    for w in res["warnings"]:
        st.warning(w)
    for cap, png in res["previews"]:
        st.caption(cap)
        st.image(png, use_container_width=True)
    cols = st.columns(len(res["files"]))
    for c, (name, data, mime) in zip(cols, res["files"]):
        c.download_button(f"Unduh {name.rsplit('.', 1)[-1].upper()}", data, name, mime=mime,
                          use_container_width=True, key=f"pk_{name}_{datum_mode}")


def render_launcher(stn, now: datetime, app_ns: dict) -> None:
    _APP.clear()
    _APP.update(app_ns)
    A = _APP
    DLAT, DSEN = A["DATUM_LAT"], A["DATUM_SENSOR"]
    with st.expander("Buat prakiraan pasut"):
        today = now.date()
        rng = st.date_input("Rentang prakiraan (maks 7 hari)", value=(today, today), min_value=today,
                            max_value=today + timedelta(days=pp.MAX_HARI - 1),
                            format="YYYY/MM/DD", key=f"pk_rng_{stn.key}")
        d0, d1 = (rng[0], rng[-1]) if isinstance(rng, (tuple, list)) and rng else (rng, rng)
        datum_mode = st.radio("Datum", [DLAT, DSEN], horizontal=True,
                              format_func=lambda m: "LAT" if m == DLAT else "Datum stasiun",
                              key=f"pk_datum_{stn.key}")
        if datum_mode == DLAT and A["STATIONS"][stn.key].lat_offset is None:
            st.caption("LAT belum tersedia untuk stasiun ini, produk memakai datum stasiun.")
        layout = "harian"
        if (d1 - d0).days + 1 > 1:
            pilih = st.radio("Format", ["Kontinu (1 gambar)", "Per hari (1 gambar/hari)"],
                             key=f"pk_fmt_{stn.key}")
            layout = "kontinu" if pilih.startswith("Kontinu") else "harian"
        stn_d = A["with_datum"](A["STATIONS"][stn.key], datum_mode)
        show_thr = st.checkbox("Tampilkan garis ambang",
                               value=A["has_thr"](stn_d) and stn_d.thr_resmi,
                               disabled=not A["has_thr"](stn_d), key=f"pk_thr_{stn.key}")
        if st.button("Generate prakiraan", use_container_width=True, key=f"pk_go_{stn.key}"):
            _dialog(stn.key, d0, d1, layout, show_thr, datum_mode)
