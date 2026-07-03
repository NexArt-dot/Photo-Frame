#!/usr/bin/env python3
"""Overlay hostname, IPs and hardware info onto no_pictures.jpg at startup."""
import os, socket, subprocess
from pathlib import Path

DATA_DIR = os.environ.get('PHOTOFRAME_DATA_DIR', str(Path.home() / 'PhotoFrame' / 'PhotoFrame_data' / 'data'))
BASE_IMG = os.path.join(DATA_DIR, 'no_pictures_base.jpg')
OUT_IMG  = os.path.join(DATA_DIR, 'no_pictures.jpg')
FONT     = os.path.join(DATA_DIR, 'fonts/NotoSans-Regular.ttf')

def _pi_model():
    try:
        return Path('/proc/device-tree/model').read_text().rstrip('\x00')
    except Exception:
        pass
    try:
        for line in open('/proc/cpuinfo'):
            if line.startswith('Model'):
                return line.split(':', 1)[1].strip()
    except Exception:
        pass
    return 'Unknown'

def _ram():
    try:
        for line in open('/proc/meminfo'):
            if line.startswith('MemTotal:'):
                kb = int(line.split()[1])
                gb = round(kb / 1024 / 1024, 1)
                return f'{gb} GB' if gb >= 1.0 else f'{round(kb // 1024)} MB'
    except Exception:
        pass
    return 'Unknown'

def _ips():
    try:
        r = subprocess.run(['ip', '-4', 'addr', 'show'], capture_output=True, text=True)
        return [ln.split()[1].split('/')[0]
                for ln in r.stdout.splitlines()
                if ln.strip().startswith('inet ') and not ln.split()[1].startswith('127.')]
    except Exception:
        return []

def main():
    if not os.path.exists(BASE_IMG):
        return
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return

    im = Image.open(BASE_IMG).convert('RGB')
    w, h = im.size

    hostname = socket.gethostname()
    ips      = _ips()
    model    = _pi_model()
    ram      = _ram()

    lines = [
        f'Host  : {hostname}.local',
        f'IP    : {", ".join(ips) if ips else "not connected"}',
        f'Model : {model}',
        f'RAM   : {ram}',
        '',
        f'Admin : http://{ips[0] if ips else hostname + ".local"}:9000/admin.html',
    ]

    try:
        font = ImageFont.truetype(FONT, 28)
    except Exception:
        font = ImageFont.load_default()

    pad    = 16
    line_h = 38
    box_h  = len(lines) * line_h + pad * 2

    overlay   = Image.new('RGBA', (w, box_h), (0, 0, 0, 172))
    base_rgba = im.convert('RGBA')
    base_rgba.paste(overlay, (0, h - box_h), overlay)
    im   = base_rgba.convert('RGB')
    draw = ImageDraw.Draw(im)

    for i, line in enumerate(lines):
        y = (h - box_h) + pad + i * line_h
        draw.text((pad + 1, y + 1), line, font=font, fill=(0, 0, 0))       # shadow
        draw.text((pad,     y    ), line, font=font, fill=(255, 255, 220))  # text

    im.save(OUT_IMG, 'JPEG', quality=92)

if __name__ == '__main__':
    main()
