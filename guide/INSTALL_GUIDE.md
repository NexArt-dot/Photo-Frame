# Instalace Picframe na Raspberry Pi OS Lite - od prvního startu

## Předpoklady

- Raspberry Pi 4 s čerstvě nainstalovaným **Raspberry Pi OS Lite (Bookworm, 64-bit)**
- Pi Imager: nastaveno hostname, uživatel `pi`, heslo `pi`, Wi-Fi a SSH
- PC a Pi na stejné síti

---

## 1. Přihlášení přes SSH

```bash
ssh pi@raspberrypi.local
# heslo: pi
```

---

## 2. Zkopírování instalačních scriptů na Pi

**Z PC (PowerShell):**

```powershell
scp "z:\_PhotoFrame\picframe-2025.9.10\picframe_prereq.sh" pi@raspberrypi.local:/home/pi/
scp "z:\_PhotoFrame\picframe-2025.9.10\picframe_install.sh" pi@raspberrypi.local:/home/pi/
```

---

## 3. Nastavení oprávnění scriptů

```bash
chmod +x /home/pi/picframe_prereq.sh
chmod +x /home/pi/picframe_install.sh
```

---

## 4. Spuštění prerekvizit

```bash
sudo ./picframe_prereq.sh
```

Co script dělá automaticky (4 kroky + rebooty):

| Krok | Akce | Reboot |
|------|------|--------|
| 1 | `apt update && apt upgrade` | ✅ |
| 2 | `raspi-config` - console boot jako `pi` | ✅ |
| 3 | Instalace a konfigurace Samba | ❌ |
| 4 | Instalace závislostí (SDL2, VLC, Python, labwc...) | ✅ |

> Po každém rebootu se script **automaticky obnoví** přes systemd service.  
> Po dokončení zobrazí: `ALL PREREQUISITES COMPLETED SUCCESSFULLY!`

---

## 5. Spuštění instalace picframe

```bash
sudo ./picframe_install.sh
```

Co script dělá automaticky (3 kroky + reboot):

| Krok | Akce | Reboot |
|------|------|--------|
| 1 | Python venv + pip install picframe + inicializace | ❌ |
| 2 | Vytvoření `start_picframe.sh` autostart scriptu | ❌ |
| 3 | Konfigurace labwc + systemd user service | ✅ |

> Po rebootu se Picframe **spustí automaticky** přes labwc Wayland compositor.

---

## 6. Přidání fotek

**Z Windows Průzkumníku:**

```
\\PHOTO-PI\picframe\Pictures
```

Nebo přidat síťový disk:

```
\\PHOTO-PI\picframe
```

Přihlašovací údaje: `pi` / `pi`

---

## 7. Konfigurace Picframe (volitelné)

```bash
nano /home/pi/picframe/picframe_data/config/configuration.yaml
```

Klíčová nastavení:

```yaml
picture_dir: /home/pi/picframe/Pictures   # složka s fotkami
video_enable_audio: true                  # audio pro videa
```

---

## 8. Správa služby

```bash
# Manuální start/stop
/home/pi/picframe/start_picframe.sh
pkill -f picframe

# Logy
tail -f /home/pi/picframe/picframe_logs/picframe_*.log

# Prerekvizity log
cat /home/pi/prereq_log.txt

# Instalace log
cat /home/pi/install_log.txt
```

---

## Adresářová struktura po instalaci

```
/home/pi/
├── picframe/
│   ├── Pictures/              ← sem kopírujte fotky
│   ├── picframe_logs/         ← logy picframe
│   ├── picframe_data/
│   │   └── config/
│   │       └── configuration.yaml
│   ├── venv_picframe/         ← Python virtual environment
│   └── start_picframe.sh      ← start script
├── prereq_log.txt
└── install_log.txt
```

---

## Poznámka: 32-bit vs. 64-bit image

Tento průvodce předpokládá **64-bit image**. Při použití 32-bit (`armv7l`) mohou nastat tyto problémy:

| Komponenta | Problém na 32-bit |
|------------|-------------------|
| `pi_heif` | Může selhat instalace - žádná podpora HEIC fotek (iPhone) |
| `numpy` | Novější verze nemusí být dostupné pro 32-bit |
| RAM | Na Pi 4 s 8 GB nelze využít více než 4 GB |
| `pi3d` | Nižší výkon bez 64-bit optimalizací |

**Doporučení:** Používejte vždy **64-bit Raspberry Pi OS Lite**.

Pokud musíte použít 32-bit, odstraňte `pi_heif` z instalace v `picframe_install.sh`:

```bash
# Zakomentujte tento řádek:
# su - pi -c "/home/pi/picframe/venv_picframe/bin/pip install 'pi_heif>=0.8.0'"
```

> Přijdete pouze o podporu **HEIC formátu**. JPEG, PNG a videa fungují bez omezení.
