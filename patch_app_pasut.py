"""
Patch app_pasut.py: menambah fitur "Buat prakiraan pasut" (butuh prakiraan_pasut.py di folder yang sama).

Pakai (sekali saja), dari folder yang berisi app_pasut.py:
    python patch_app_pasut.py            # default: app_pasut.py
    python patch_app_pasut.py path/ke/app_pasut.py

Backup otomatis: app_pasut.py.bak. Bila ada anchor yang tidak ditemukan, tidak ada yang diubah.
"""
import shutil
import sys

PATH = sys.argv[1] if len(sys.argv) > 1 else "app_pasut.py"

A_IMPORT = "from streamlit_autorefresh import st_autorefresh\n"
A_CONST = 'FILE_AUDIO_WASPADA = "waspada ROB.mp3"\n'
A_FUNC = "def render_sidebar_bottom("
A_CALL = '        with st.expander("Sumber data"):\n'

NEW_IMPORT = "import prakiraan_pasut as pp\n"
NEW_CONST = ('FILE_LOGO_PUSHIDROSAL = "logo_pushidrosal.png"   # opsional; footer Cirebon tanpa logo bila belum ada\n'
             "PRAKIRAAN_MAX_HARI = pp.MAX_HARI                 # rentang maksimum produk prakiraan (hari)\n")

NEW_CALL = "        render_prakiraan_launcher(stn, now)\n\n"

NEW_BLOCK = '''# =========================================================================
# 5b. PRODUK PRAKIRAAN PASUT (gambar PNG/PDF)
# =========================================================================
@st.cache_data(ttl=1800, show_spinner=False)
def _produk_prakiraan(stn_key, d0, d1, layout, show_thr, datum_mode, mtime, issued_key):
    stn = with_datum(STATIONS[stn_key], datum_mode)   # DATUM_LAT atau DATUM_SENSOR
    df, tc, vc = load_prediction(stn)
    if df is None or df.empty:
        raise ValueError("Berkas prediksi belum tersedia.")
    thr = (stn.thr_waspada, stn.thr_awas, stn.thr_resmi) if (show_thr and has_thr(stn)) else None
    sekarang, _ = get_current_time_jakarta()
    return pp.build_prakiraan(
        df, tc, vc, d0, d1, stn_key, layout, thr=thr,
        datum_note=None if stn.shift else "datum stasiun",   # None = label LAT bawaan
        logo_bmkg=FILE_LOGO, logo_pushidrosal=FILE_LOGO_PUSHIDROSAL,
        issued=sekarang.replace(tzinfo=None))


@st.dialog("Prakiraan pasut", width="large")
def prakiraan_dialog(stn_key, d0, d1, layout, show_thr, datum_mode):
    stn = STATIONS[stn_key]
    path = next((p for p in stn.prediksi_candidates if os.path.exists(p)), None)
    try:
        with st.spinner("Membuat grafik..."):
            res = _produk_prakiraan(stn_key, d0, d1, layout, show_thr, datum_mode,
                                    os.path.getmtime(path) if path else 0.0,
                                    datetime.now().strftime("%Y%m%d%H") + str(datetime.now().minute // 30))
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


def render_prakiraan_launcher(stn: Station, now: datetime) -> None:
    with st.expander("Buat prakiraan pasut"):
        today = now.date()
        rng = st.date_input("Rentang prakiraan (maks 7 hari)", value=(today, today), min_value=today,
                            max_value=today + timedelta(days=PRAKIRAAN_MAX_HARI - 1),
                            format="YYYY/MM/DD", key=f"pk_rng_{stn.key}")
        d0, d1 = (rng[0], rng[-1]) if isinstance(rng, (tuple, list)) and rng else (rng, rng)
        datum_mode = st.radio("Datum", [DATUM_LAT, DATUM_SENSOR], horizontal=True,
                              format_func=lambda m: "LAT" if m == DATUM_LAT else "Datum stasiun",
                              key=f"pk_datum_{stn.key}")
        if datum_mode == DATUM_LAT and STATIONS[stn.key].lat_offset is None:
            st.caption("LAT belum tersedia untuk stasiun ini, produk memakai datum stasiun.")
        layout = "harian"
        if (d1 - d0).days + 1 > 1:
            pilih = st.radio("Format", ["Kontinu (1 gambar)", "Per hari (1 gambar/hari)"], key=f"pk_fmt_{stn.key}")
            layout = "kontinu" if pilih.startswith("Kontinu") else "harian"
        stn_d = with_datum(STATIONS[stn.key], datum_mode)
        show_thr = st.checkbox("Tampilkan garis ambang", value=has_thr(stn_d) and stn_d.thr_resmi,
                               disabled=not has_thr(stn_d), key=f"pk_thr_{stn.key}")
        if st.button("Generate prakiraan", use_container_width=True, key=f"pk_go_{stn.key}"):
            prakiraan_dialog(stn.key, d0, d1, layout, show_thr, datum_mode)


'''


def main() -> None:
    with open(PATH, encoding="utf-8") as f:
        src = f.read()
    if "prakiraan_pasut" in src:
        sys.exit("Sudah ter-patch (ada 'prakiraan_pasut' di file). Tidak ada yang diubah.")
    for name, a in [("import", A_IMPORT), ("konstanta", A_CONST), ("fungsi", A_FUNC), ("pemanggilan", A_CALL)]:
        if src.count(a) != 1:
            sys.exit(f"Anchor '{name}' ditemukan {src.count(a)}x (harus tepat 1x). Tidak ada yang diubah.")
    src = src.replace(A_IMPORT, A_IMPORT + NEW_IMPORT, 1)
    src = src.replace(A_CONST, A_CONST + NEW_CONST, 1)
    src = src.replace(A_FUNC, NEW_BLOCK + A_FUNC, 1)
    src = src.replace(A_CALL, NEW_CALL + A_CALL, 1)
    shutil.copy(PATH, PATH + ".bak")
    with open(PATH, "w", encoding="utf-8") as f:
        f.write(src)
    print(f"Selesai. Backup: {PATH}.bak")


if __name__ == "__main__":
    main()
