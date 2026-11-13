import os
import time
import re
import requests
import pandas as pd
from datetime import datetime, timedelta
import pytz
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

FILE_HISTORY_BPBD = 'history_bpbd_pasarikan.csv'

# --- KONFIGURASI FILTER (default, dipakai BPBD Pasar Ikan) ---
LIMIT_SENSOR_ERROR = 3.5  # Batas Atas (Maksimal)
MIN_VALID_VALUE = 1.2      # Batas Bawah (Minimal) - Data di bawah ini dianggap sampah

# --- AWS BMKG: tiap stasiun punya file & rentang valid sendiri ---
# Sumber utama: endpoint JSON (presisi 3 desimal + timestamp sensor UTC).
# Cadangan: baca halaman web via Selenium (angka dibulatkan 1 desimal) bila JSON gagal.
AWS_JSON_URL = "http://202.90.199.132/aws-new/data/station/latest/{}"
AWS_PAGE_URL = "http://202.90.199.132/aws-new/monitoring/{}"
AWS_TARGETS = {
    "priok": dict(id="3000000009", file="history_aws_priok.csv",
                  vmin=1.2, vmax=3.5),
    "seribu": dict(id="3000000018", file="data/seribu/history_aws_kepseribu.csv",
                   vmin=0.0, vmax=3.5),   # rapatkan vmin setelah beberapa hari data terkumpul
}
UTC_TO_WIB = timedelta(hours=7)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def round_15(t):
    """Bulatkan ke kelipatan 15 menit TERDEKAT (waktu observasi sensor jarang tepat di :00/:15/:30/:45)."""
    return pd.Timestamp(t).round("15min").to_pydatetime()


def save_to_csv(filename, waktu, nilai, vmin=MIN_VALID_VALUE, vmax=LIMIT_SENSOR_ERROR):
    # FILTER: Cek batas bawah dan batas atas
    if nilai is None or nilai > vmax or nilai < vmin:
        print(f"DEBUG: Nilai {nilai} m diblokir (di luar range {vmin} - {vmax})")
        return

    # Buat folder bila belum ada (mis. data/seribu/)
    os.makedirs(os.path.dirname(filename) or ".", exist_ok=True)

    # Logika pembulatan 15 menit (ke bawah)
    menit_bulat = (waktu.minute // 15) * 15
    waktu_fixed = waktu.replace(minute=menit_bulat, second=0, microsecond=0)
    waktu_str = waktu_fixed.strftime('%Y-%m-%d %H:%M')
    new_data = pd.DataFrame({'waktu': [waktu_str], 'nilai': [nilai]})

    if not os.path.exists(filename):
        new_data.to_csv(filename, index=False)
    else:
        try:
            old_data = pd.read_csv(filename)
            # Samakan format waktu lama (mis. "2026-01-01 00:00:00" dari Jupyter) ke "YYYY-MM-DD HH:MM"
            # agar perbandingan duplikat akurat; baris yang gagal diparse dipertahankan apa adanya
            parsed = pd.to_datetime(old_data['waktu'], errors='coerce')
            old_data['waktu'] = parsed.dt.strftime('%Y-%m-%d %H:%M').fillna(old_data['waktu'].astype(str))
            # Hapus data lama jika waktunya sama agar tidak duplikat (Update data terbaru)
            old_data = old_data[old_data['waktu'] != waktu_str]
            combined = pd.concat([old_data, new_data]).sort_values('waktu')
            combined.to_csv(filename, index=False)
        except Exception as e:
            print(f"Error simpan CSV: {e}")


def fetch_aws_json(station_id, retries=3):
    """Ambil TMA terbaru dari endpoint JSON AWS. Return (nilai_m, waktu_WIB) atau None."""
    for i in range(retries):
        try:
            r = requests.get(AWS_JSON_URL.format(station_id), timeout=15, headers={"User-Agent": UA})
            r.raise_for_status()
            d = r.json()
            nilai = float(d["waterlevel"])
            t_utc = datetime.strptime(d["waktu"], "%Y-%m-%d %H:%M:%S")
            return nilai, t_utc + UTC_TO_WIB
        except Exception as e:
            print(f"   JSON percobaan {i + 1}/{retries} gagal: {e}")
            time.sleep(3)
    return None


def scrape_aws_page(driver, station_id):
    """Cadangan: baca elemen #waterlevel dari halaman web (dibulatkan 1 desimal oleh situsnya)."""
    driver.get(AWS_PAGE_URL.format(station_id))
    el = WebDriverWait(driver, 20).until(EC.visibility_of_element_located((By.ID, "waterlevel")))
    time.sleep(2)
    return float(re.search(r"(\d+[\.,]?\d*)", el.text).group(1).replace(',', '.'))


def make_driver():
    options = Options()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument(f"user-agent={UA}")
    return webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)


def scrape_bpbd(driver):
    """BPBD Pasar Ikan (logika tidak diubah)."""
    bpbd = None
    try:
        print("\n--- Scraping BPBD (Metode Deep Scan 3.0) ---")
        driver.get("https://poskobanjir.dsdadki.web.id/")
        time.sleep(15)

        print("Mencari baris Pasar Ikan...")
        all_elements = driver.find_elements(By.XPATH, "//*[contains(text(), 'Pasar Ikan')]/ancestor::tr")

        for row in all_elements:
            row_text = row.get_attribute("innerText")
            nums = re.findall(r"(\d{3})", row_text)
            for n in nums:
                val_n = int(n)
                # Filter angka CM (biasanya 120cm - 350cm)
                if 120 <= val_n <= 350:
                    bpbd = val_n / 100.0
                    print(f"✅ BPBD Berhasil (Row Text): {bpbd} m")
                    break
            if bpbd:
                break

        if not bpbd:
            print("Skenario 1 gagal, mencari snippet...")
            all_text = driver.find_element(By.TAG_NAME, "body").get_attribute("innerText")
            pos = all_text.find("Pasar Ikan")
            if pos != -1:
                snippet = all_text[pos:pos + 200]
                nums = re.findall(r"(\d{3})", snippet)
                for n in nums:
                    val_n = int(n)
                    if 120 <= val_n <= 350:
                        bpbd = val_n / 100.0
                        print(f"✅ BPBD Berhasil (Snippet): {bpbd} m")
                        break
    except Exception as e:
        print(f"❌ BPBD Gagal: {e}")
    return bpbd


if __name__ == "__main__":
    tz_jkt = pytz.timezone('Asia/Jakarta')
    sekarang = datetime.now(tz_jkt).replace(tzinfo=None)
    print(f"\nEksekusi: {sekarang.strftime('%Y-%m-%d %H:%M:%S')} WIB")

    # ---------- 1) AWS via JSON (cepat, tanpa browser) ----------
    aws_hasil = {}      # nama -> (nilai, waktu_WIB)
    perlu_fallback = []
    for name, cfg in AWS_TARGETS.items():
        print(f"\n--- AWS {name} (JSON) ---")
        hasil = fetch_aws_json(cfg["id"])
        if hasil is None:
            print(f"⚠️ AWS {name}: JSON gagal, akan dicoba lewat halaman web")
            perlu_fallback.append(name)
            continue
        nilai, t_wib = hasil
        umur = (sekarang - t_wib).total_seconds() / 60
        ket = f"(data sensor berumur {umur:.0f} menit)" if umur > 30 else ""
        print(f"✅ AWS {name}: {nilai} m, obs. {t_wib:%Y-%m-%d %H:%M} WIB {ket}")
        aws_hasil[name] = (nilai, round_15(t_wib))   # waktu observasi sensor, ke kelipatan 15 menit terdekat

    # ---------- 2) Browser: BPBD + cadangan AWS ----------
    bpbd = None
    driver = None
    try:
        driver = make_driver()
        for name in perlu_fallback:
            try:
                print(f"\n--- AWS {name} (Selenium, cadangan) ---")
                val = scrape_aws_page(driver, AWS_TARGETS[name]["id"])
                print(f"✅ AWS {name}: {val} m (cadangan, waktu = waktu eksekusi)")
                aws_hasil[name] = (val, sekarang)
            except Exception as e:
                print(f"❌ AWS {name} Gagal total: {e}")
        bpbd = scrape_bpbd(driver)
    except Exception as e:
        print(f"Driver Error: {e}")
    finally:
        if driver:
            driver.quit()

    # ---------- 3) Simpan ----------
    for name, (nilai, t) in aws_hasil.items():
        cfg = AWS_TARGETS[name]
        save_to_csv(cfg["file"], t, nilai, cfg["vmin"], cfg["vmax"])

    # Menyimpan data BPBD Pasar Ikan (waktu eksekusi, pembulatan 15 menit di save_to_csv)
    if bpbd is not None:
        save_to_csv(FILE_HISTORY_BPBD, sekarang, bpbd)
