# Potřebné změny v `picframe_autoinstall.sh`

Tento soubor popisuje úpravy, které je nutné zapracovat do instalačního skriptu
na základě změn provedených v session 2025–2026 (web admin panel, síťové sdílení,
oprava videí).

---

## STATE 1 – Systémové balíčky

### 1. Přidat balíčky do `apt_install`

```bash
apt_install \
    ...stávající balíčky...
    ffmpeg \          # extrakce metadat videí (ffprobe) + přehrávání
    cifs-utils \      # mount SMB/CIFS sdílení
    nfs-common        # mount NFS sdílení
```

> **Pozor:** bez `ffmpeg` se `.mp4` a jiná videa nenačtou do DB —
> `get_video_info()` vyhodí `FileNotFoundError` a celý průchod adresářem selže.

Také doplnit do `verify_packages`:

```bash
verify_packages \
    ...stávající...
    ffmpeg \
    cifs-utils \
    nfs-common
```

### 2. Vytvořit sudoers pravidlo pro mount bez hesla

```bash
log "Configuring sudoers for picframe mount..."
cat > /etc/sudoers.d/picframe-mount <<'SUDOEOF'
# Allow picframe to mount/umount network shares without password
pi ALL=(ALL) NOPASSWD: /bin/mount, /bin/umount, /usr/bin/mount, /usr/bin/umount
SUDOEOF
chmod 0440 /etc/sudoers.d/picframe-mount
```

---

## STATE 2 – Instalace souborů picframe

### 3. Zkopírovat `admin.html` do `picframe_data/html/`

```bash
cp "$INSTALL_DIR/src/html/admin.html" "$INSTALL_DIR/picframe_data/html/admin.html"
```

(Soubor `admin.html` je webový admin panel dostupný na `http://<PI_IP>:9000/admin.html`.)

### 4. Vytvořit prázdný `shares.json`

```bash
echo '[]' > "$INSTALL_DIR/picframe_data/config/shares.json"
chown pi:pi "$INSTALL_DIR/picframe_data/config/shares.json"
```

### 5. Vytvořit adresář pro mountpointy síťových sdílení

```bash
mkdir -p /home/pi/mnt
chown pi:pi /home/pi/mnt
```

---

## STATE 3 – Autostart a systemd service

Stávající přístup (labwc autostart → `start_picframe.sh`) **nahradit** systemd
user service + wrapper skriptem s auto-remount logikou.

### 6. Vytvořit `start_picframe_service.sh`

Skript čeká na Wayland socket a před spuštěním picframe re-mountuje nakonfigurovaná
sdílení ze `shares.json`.

```bash
cat > "$INSTALL_DIR/start_picframe_service.sh" <<'SVCSCRIPT'
#!/bin/bash
# Wrapper for systemd – waits for Wayland socket and auto-remounts shares

export HOME=/home/pi
export XDG_RUNTIME_DIR=/run/user/1000

# Wait for Wayland socket (up to 30 s)
for i in $(seq 1 30); do
    SOCK=$(ls /run/user/1000/wayland-* 2>/dev/null | grep -v '\.lock$' | head -1)
    if [ -n "$SOCK" ]; then
        export WAYLAND_DISPLAY=$(basename "$SOCK")
        break
    fi
    sleep 1
done

if [ -z "$WAYLAND_DISPLAY" ]; then
    echo "ERROR: Wayland socket not found after 30 s" >&2
    exit 1
fi

# Re-mount configured network shares
SHARES_FILE="/home/pi/picframe/picframe_data/config/shares.json"
if [ -f "$SHARES_FILE" ]; then
    /home/pi/picframe/venv_picframe/bin/python3 - "$SHARES_FILE" << 'PYEOF'
import json, subprocess, os, tempfile, sys
shares_file = sys.argv[1]
try:
    shares = json.load(open(shares_file))
except Exception as e:
    print(f"shares load error: {e}", file=sys.stderr); sys.exit(0)
for s in shares:
    mp = s.get('mountpoint', '')
    if not mp or os.path.ismount(mp):
        continue
    os.makedirs(mp, exist_ok=True)
    stype = s.get('type', 'smb')
    if stype == 'smb':
        device = '//{}/{}'.format(s['host'], s['share'])
        opts = ['uid={},gid={}'.format(os.getuid(), os.getgid())]
        cred_file = None
        try:
            if s.get('username') or s.get('password'):
                fd, cred_file = tempfile.mkstemp(suffix='.cred')
                with os.fdopen(fd, 'w') as cf:
                    if s.get('username'): cf.write('username={}\n'.format(s['username']))
                    if s.get('password'): cf.write('password={}\n'.format(s['password']))
                os.chmod(cred_file, 0o600)
                opts.append('credentials={}'.format(cred_file))
            if s.get('options'):
                opts.append(s['options'])
            r = subprocess.run(['sudo', 'mount', '-t', 'cifs', device, mp, '-o', ','.join(opts)],
                               capture_output=True, text=True, timeout=30)
            print("Mounted" if r.returncode == 0 else f"Mount failed: {(r.stderr or r.stdout).strip()}")
        finally:
            if cred_file and os.path.exists(cred_file): os.unlink(cred_file)
    elif stype == 'nfs':
        device = '{}:{}'.format(s['host'], s['share'])
        cmd = ['sudo', 'mount', '-t', 'nfs', device, mp]
        if s.get('options'): cmd += ['-o', s['options']]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        print("Mounted" if r.returncode == 0 else f"Mount failed: {(r.stderr or r.stdout).strip()}")
PYEOF
fi

exec /home/pi/picframe/venv_picframe/bin/picframe \
     /home/pi/picframe/picframe_data/config/configuration.yaml
SVCSCRIPT
chmod +x "$INSTALL_DIR/start_picframe_service.sh"
chown pi:pi "$INSTALL_DIR/start_picframe_service.sh"
```

### 7. Vytvořit systemd user service

```bash
log "Creating picframe systemd user service..."
su - pi -c "mkdir -p /home/pi/.config/systemd/user"
cat > /home/pi/.config/systemd/user/picframe.service <<'UNITEOF'
[Unit]
Description=PicFrame digital photo frame
After=graphical-session.target

[Service]
Type=simple
ExecStart=/home/pi/picframe/start_picframe_service.sh
Restart=on-failure
RestartSec=5
StandardOutput=append:/home/pi/picframe/picframe_logs/picframe.log
StandardError=append:/home/pi/picframe/picframe_logs/picframe.log

[Install]
WantedBy=default.target
UNITEOF
chown pi:pi /home/pi/.config/systemd/user/picframe.service
```

### 8. Aktivovat user service (místo labwc autostart)

Nahradit nebo doplnit labwc autostart tak, aby se service povolila a spustila:

```bash
# Povolit lingering (user daemon se spustí při bootu)
loginctl enable-linger pi

# Povolit service jako user pi
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user daemon-reload"
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user enable picframe.service"
```

> **Poznámka:** labwc autostart (`/home/pi/.config/labwc/autostart`) stále může
> zůstat pro případ manuálního spuštění, ale primárně startuje service přes systemd.

---

## Shrnutí nových souborů/adresářů

| Cesta | Popis |
|---|---|
| `/etc/sudoers.d/picframe-mount` | NOPASSWD pro mount/umount |
| `/home/pi/mnt/` | Adresář pro mountpointy síťových sdílení |
| `picframe_data/html/admin.html` | Webový admin panel (port 9000) |
| `picframe_data/config/shares.json` | Konfigurace sdílení (inicializovat jako `[]`) |
| `start_picframe_service.sh` | Wrapper s auto-remount logikou |
| `~/.config/systemd/user/picframe.service` | Systemd user service |

## Závislosti – upravené Python soubory

Tyto soubory byly změněny a musí být v `src/` aktuální před spuštěním installu:

| Soubor | Změna |
|---|---|
| `src/interface_http.py` | ShareManager, REST API, webadmin, `_trigger_rescan` |
| `src/controller.py` | `restart()`, `purge_files()`, `update_image_cache()`, `set_follow_links()` |
| `src/model.py` | `get_configfile()`, `update_image_cache()`, `set_follow_links()` |
| `src/image_cache.py` | `set_follow_links()` setter, ochrana smyčky v `update_cache()` |
| `src/video_streamer.py` | Zachycení `FileNotFoundError` při chybějícím ffprobe |
| `src/start.py` | `os.execv` restart smyčka |

---

## Dnešní doplnění (2026-05-20) – stabilita na RPi s nízkou RAM

Níže jsou změny, které je vhodné zahrnout do `picframe_autoinstall.sh`, aby se
po čisté instalaci minimalizovaly OOM pády (`Out of memory`) při načítání
větších fotografií.

### A) OOM fix v rendereru (Python kód)

V `src/viewer_display.py` je doplněný ochranný downscale před tvorbou textury:

- v `__tex_load()` se dopočítá `max_dimension = int(max(size) * 1.5)`
- velké obrázky se před dalším zpracováním zmenší přes `image.thumbnail(...)`
- tím se omezí alokace obřích textur (typicky 12MP+ fotky na 1080p displeji)

Tato změna musí být v `src/` přítomná před instalací (kopíruje se při deploy).

### B) Low-memory výchozí profil v `configuration.yaml`

Po vytvoření/kopii `picframe_data/config/configuration.yaml` doporučeno provést
automatickou úpravu hodnot na úspornější profil:

```bash
CFG="$INSTALL_DIR/picframe_data/config/configuration.yaml"

# Viewer
sed -i 's/^\([[:space:]]*fps:[[:space:]]*\).*/\110/' "$CFG"
sed -i 's/^\([[:space:]]*show_text_tm:[[:space:]]*\).*/\18/' "$CFG"
sed -i 's/^\([[:space:]]*show_text:[[:space:]]*\).*/\1name/' "$CFG"
sed -i 's/^\([[:space:]]*video_enable_audio:[[:space:]]*\).*/\1false/' "$CFG"
sed -i 's/^\([[:space:]]*show_clock:[[:space:]]*\).*/\1false/' "$CFG"

# Model
sed -i 's/^\([[:space:]]*time_delay:[[:space:]]*\).*/\120.0/' "$CFG"
sed -i 's/^\([[:space:]]*fade_time:[[:space:]]*\).*/\11.0/' "$CFG"
sed -i 's/^\([[:space:]]*update_interval:[[:space:]]*\).*/\1900.0/' "$CFG"
sed -i 's/^\([[:space:]]*follow_links:[[:space:]]*\).*/\1false/' "$CFG"
sed -i 's/^\([[:space:]]*log_level:[[:space:]]*\).*/\1WARNING/' "$CFG"
```

### C) Swap pro zařízení s 1 GB RAM (doporučeno)

V instalačním skriptu přidat vytvoření persistentního disk swapu (kromě zram):

```bash
if [ ! -f /swapfile ]; then
    fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
    chmod 600 /swapfile
    mkswap /swapfile
fi
swapon -p 10 /swapfile || true
grep -qE '^/swapfile\s+none\s+swap\s' /etc/fstab || \
    echo '/swapfile none swap sw,pri=10 0 0' >> /etc/fstab
```

Pozn.: `zram` má vyšší prioritu, ale diskový swap výrazně zvyšuje rezervu proti
OOM kill při špičkách.

---

## Dnešní doplnění (2026-05-20) – pasparta, admin UI, fit+blur logika

### E) Oprava asymetrických okrajů při fit=True + pasparta (`mat_image.py`)

Při `fit: true` se fotka škálovala na plnou výšku displeje (1080 px). Jenže
`__add_drop_shadow` přidá 15 px pouze vpravo a dole → celková výška plátna
přesáhla 1080 px → fotka přečnívala přes okraj a okraje pasparty nebyly symetrické.

**Oprava** v `__scale_image()` — větev `if self.fit:`:

```python
def __scale_image(self, image, size=None):
    if self.fit:
        # Nechej malý okraj, aby se vešel drop shadow a byl symetrický
        width = self.display_width - self.outer_mat_border // 3
        height = self.display_height - self.outer_mat_border // 3
    elif size is None:
        width, height = self.display_size
    else:
        width, height = size
    scale = min(width / image.width, height / image.height)
    image = image.resize((int(image.width * scale), int(image.height * scale)),
                         resample=Image.BICUBIC)
    return image
```

S výchozím `outer_mat_border: 75` vznikne rezerva ~25 px → po zahrnutí stínu
(15 px) zůstane ~5 px symetrický okraj nahoře i dole.

### F) Výběr stylu pasparty v admin UI (`admin.html`)

Do sekce "🖼 Zobrazení obrazu" přidán select pro `mat_type` (aktivní pouze když
je pasparta zapnutá):

```html
<div class="row kb-disabled" id="row-mat_type" style="margin-top:8px">
  <label>Styl pasparty <span class="hint">mat_type</span></label>
  <select id="v-mat_type">
    <option value="random">Náhodný</option>
    <option value="float">Float</option>
    <option value="float_polaroid">Float polaroid</option>
    <option value="float_color_wrap">Float color wrap</option>
    <option value="single_bevel">Zkosení</option>
  </select>
</div>
```

CSS pro zašednutí (přidat do stávajících stylů):

```css
.toggle-row.kb-disabled, .row.kb-disabled {
    opacity: 0.35;
    pointer-events: none;
}
```

Funkce `updateMatUI()` — zapíná/vypíná `row-mat_type` a při zapnutí pasparity
odškrtává a zakazuje `row-blur_edges` a `row-kenburns`:

```javascript
function updateMatUI() {
    const on = gc('v-mat_images');
    const rows = ['row-blur_edges', 'row-kenburns'];
    const checks = ['v-blur_edges', 'v-kenburns'];
    if (on) {
        checks.forEach(id => { const el = document.getElementById(id); if (el) el.checked = false; });
    }
    rows.forEach(id => { const el = document.getElementById(id); if (el) el.classList.toggle('kb-disabled', on); });
    const matTypeRow = document.getElementById('row-mat_type');
    if (matTypeRow) matTypeRow.classList.toggle('kb-disabled', !on);
}
```

V `populate()` doplnit obnovení select hodnoty a volání `updateMatUI()`:

```javascript
setSelect('v-mat_type', v.mat_type || 'random');
updateMatUI();
```

V `saveLook()` doplnit uložení:

```javascript
mat_images: gc('v-mat_images'),
mat_type: gv('v-mat_type') || null,
```

### G) Náhodný výběr stylu pasparty per-snímek (`viewer_display.py`)

Když je `mat_type: random` (nebo `null`), vybere se styl náhodně pro každý snímek.
Přidat `import random` na začátek souboru a v `__tex_load()` před voláním
`self.__matter.mat_image(...)`:

```python
if self.__mat_images and diff_aspect > self.__mat_images_tol:
    if self.__mat_type == 'random':
        self.__matter.mat_type = random.choice(
            ['float', 'float_polaroid', 'float_color_wrap', 'single_bevel'])
    if not pics[1]:
        im = self.__matter.mat_image((im,))
    else:
        im = self.__matter.mat_image((im, im2))
```

> **Poznámka:** `double_bevel` a `double_flat` jsou záměrně vynechány — méně
> časté typy, které admin UI nenabízí ani v náhodném výběru.

### H) Černé okraje při fit=True bez blur_edges (`viewer_display.py`)

Při `fit: true` a `blur_edges: false` se dříve zobrazovalo zrcadlené plnění okrajů
(nevhodné). Nyní se nastaví průhlednost (černá) dynamicky v `slideshow_is_running()`:

```python
# Po bloku výpočtu wh_rat:
if self.__fit and not self.__blur_edges:
    self.__slide.unif[47] = 0.0
else:
    self.__slide.unif[47] = self.__edge_alpha
```

### Závislosti – soubory změněné v této session

| Soubor | Změna |
|---|---|
| `src/mat_image.py` | `__scale_image`: fit=True větev omezuje rozměry o `outer_mat_border // 3` |
| `src/viewer_display.py` | `import random`; dynamické `unif[47]` pro fit+blur; náhodný `mat_type` per snímek |
| `picframe_data/html/admin.html` | Select `mat_type`, CSS disabled stav, `updateMatUI()`, Ken Burns/mat vzájemné blokování |

### D) Poznámka k restartu služby

Picframe běží jako **user service** (`~/.config/systemd/user/picframe.service`).
Pro restart po změně konfigurace používat:

```bash
su - pi -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user restart picframe.service"
```

Ne systémový příkaz `systemctl restart picframe.service` (ten vrací unit not found).
