# Picframe Installation Scripts

Tento balík obsahuje rozdělené instalační scripty pro picframe na Raspberry Pi 4.

## ✨ Nové funkce verze 2025.9.10

### 🔊 Audio podpora
- **Kompletní audio stack**: ALSA + PulseAudio pro přehrávání zvuku u videí
- **Konfigurace zvuku**: `video_enable_audio: true/false` v configuration.yaml
- **Automatické testování**: Ověření audio zařízení během instalace
- **VLC backend**: Použití PulseAudio výstupu pro kvalitní audio

### 📁 Vylepšená struktura
- **Modulární instalace**: Rozdělení na prerekvizity a hlavní instalaci
- **Koordinovaný proces**: Automatické pokračování mezi fázemi
- **Robustní progress tracking**: Obnova po restartech
- **Komplexní validace**: Ověření všech závislostí před pokračováním

## 📁 Obsah

- `picframe_full_install.sh` - Hlavní koordinátor instalace (doporučeno)
- `picframe_prereq.sh` - Fáze 1: Prerekvizity systému
- `picframe_install.sh` - Fáze 2: Instalace picframe
- `picframe_old.sh` - Původní monolitický script (pro reference)

## 🚀 Doporučené použití

### Automatická instalace (nejjednodušší)
```bash
chmod +x picframe_full_install.sh
sudo ./picframe_full_install.sh
```

## 📋 Manuální instalace po fázích

### Fáze 1: Prerekvizity
```bash
chmod +x picframe_prereq.sh
sudo ./picframe_prereq.sh
```

**Co se nainstaluje:**
- ✅ Aktualizace OS
- ✅ Konfigurace raspi-config (boot do konzole)
- ✅ Samba server pro síťové sdílení
- ✅ Základní balíčky (git, libsdl2-dev, xwayland, labwc, wlr-randr, vlc)
- ✅ Audio stack (alsa-utils, pulseaudio, pulseaudio-utils)
- ✅ Konfigurace audio skupiny pro uživatele pi
- ✅ Vytvoření adresářů /home/pi/picframe/Pictures a /home/pi/picframe/picframe_logs

**Poznámky:**
- Vyžaduje několik restartů
- Po dokončení systém bude připraven pro picframe

### Fáze 2: Instalace Picframe
```bash
chmod +x picframe_install.sh
./picframe_install.sh
```

**Co se nainstaluje:**
- ✅ Python virtuální prostředí
- ✅ Picframe aplikace s audio podporou
- ✅ Inicializace konfigurace
- ✅ Audio testování a konfigurace
- ✅ Autostart konfigurace (labwc + systemd)
- ✅ Start script s PulseAudio inicializací

## 📂 Výsledná struktura

Po instalaci budete mít:

```
/home/pi/
├── picframe/                   # Hlavní adresář picframe
│   ├── Pictures/               # Adresář s obrázky
│   ├── picframe_logs/          # Logy aplikace
│   ├── venv_picframe/          # Python virtuální prostředí
│   ├── start_picframe.sh       # Script pro spuštění
│   └── picframe_data/          # Konfigurační soubory
│       ├── config/
│       │   └── configuration.yaml  # Hlavní konfigurace
│       ├── data/               # Fonty, shadery, atd.
│       └── html/               # Web interface
└── .config/labwc/              # Autostart konfigurace
```

## 🔧 Ovládání picframe

### Manuální spuštění/zastavení
```bash
# Spustit picframe
/home/pi/picframe/start_picframe.sh

# Zastavit picframe
pkill -f picframe
```

### Konfigurace
Hlavní konfigurační soubor: `/home/pi/picframe/picframe_data/config/configuration.yaml`

### Log soubory
- Prerequisites: `/home/pi/prereq_log.txt`
- Picframe instalace: `/home/pi/picframe_install_log.txt`

## 🔍 Odstraněné funkce

Ve srovnání s původním scriptem byly odstraněny:
- ❌ MQTT server (Mosquitto)
- ❌ paho-mqtt Python balíček

Picframe bude fungovat v standalone režimu bez MQTT funkcí.

## � Logy a monitorování

### Sledování logů
```bash
# Nejnovější log
tail -f /home/pi/picframe/picframe_logs/picframe_*.log

# Všechny logy
ls -la /home/pi/picframe/picframe_logs/

# PID procesu
cat /home/pi/picframe/picframe_logs/picframe.pid
```

### Restartování Picframe
```bash
# Zastavení
pkill -f picframe

# Spuštění
/home/pi/picframe/start_picframe.sh
```

## �🛠️ Řešení problémů

### Restart instalace prerekvizit
```bash
rm /home/pi/prereq_progress.txt
sudo ./picframe_prereq.sh
```

### Restart instalace picframe
```bash
rm /home/pi/picframe_install_progress.txt
./picframe_install.sh
```

### Kontrola stavu
```bash
# Zkontrolovat běžící procesy
ps aux | grep picframe

# Zkontrolovat systemd služby
systemctl --user status picframe.service

# Zkontrolovat logy
tail -f /home/pi/picframe_install_log.txt
```

## 📞 Podpora

Pro více informací navštivte:
- [TheDigitalPictureFrame.com](https://www.thedigitalpictureframe.com/)
- [Picframe GitHub](https://github.com/helgeerbe/picframe)
