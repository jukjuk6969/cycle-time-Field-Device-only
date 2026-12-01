# setpoints.py
"""Setpoint warna = koordinat ROI sampling warna yang DIPAKAI BERSAMA semua model (satu file JSON).
XML tiap model hanya menyimpan warna (<color_properties>, dirujuk lewat id setpoint).

File config/setpoints.json (koordinat dinormalisasi 0..1 terhadap frame source -> tahan beda resolusi):
{
  "setpoint_1": {"slot": 1, "frame": [640, 480],
                 "polygon": [[0.2109, 0.4458], [0.2, 0.4958], [0.2219, 0.5271], [0.2297, 0.4792]]},
  "setpoint_2": {"slot": 1, "polygon": [[...], [...], [...]]}
}
  slot    : nomor source (S1, S2, ...)
  polygon : minimal 3 titik [x, y] ternormalisasi
  frame   : (opsional, informasi saja) ukuran frame saat disimpan
Modul murni: tanpa Tk dan tanpa logic_editor.
"""
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).parent / "config" / "setpoints.json"


def _num(v) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float))


def read_setpoints(path, sizes: dict):
    """sizes = {slot: (lebar, tinggi)}. Return (items, warnings).
    items = [(id, slot, [(x, y) piksel int, ...])]; None bila file ada tetapi tidak bisa dibaca
    (pemanggil sebaiknya TIDAK menimpa data yang ada). File tidak ada -> ([], [])."""
    path = Path(path)
    if not path.exists():
        return [], []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, [f"{path.name}: gagal dibaca ({e})"]
    if not isinstance(data, dict):
        return None, [f"{path.name}: isi harus objek JSON {{id: {{...}}}}"]
    items, warns = [], []
    for sid, d in data.items():
        try:
            if not isinstance(d, dict):
                raise ValueError("bukan objek JSON")
            slot = d.get("slot")
            if isinstance(slot, bool) or not isinstance(slot, int) or slot < 1:
                raise ValueError(f"slot harus bilangan bulat >= 1 (dapat {slot!r})")
            wh = sizes.get(slot)
            if not wh or wh[0] <= 0 or wh[1] <= 0:
                raise ValueError(f"ukuran frame source {slot} belum diketahui")
            poly = d.get("polygon")
            if not isinstance(poly, list) or len(poly) < 3:
                raise ValueError("polygon minimal 3 titik")
            pts = []
            for p in poly:
                if not isinstance(p, (list, tuple)) or len(p) != 2 or not all(_num(v) for v in p):
                    raise ValueError(f"titik tidak valid: {p!r}")
                pts.append((int(round(p[0] * wh[0])), int(round(p[1] * wh[1]))))
            items.append((str(sid), slot, pts))
        except ValueError as e:
            warns.append(f"{sid}: dilewati ({e})")
    return items, warns


def write_setpoints(path, items) -> bool:
    """items = [(id, slot, [(x, y) piksel], (lebar, tinggi))]. Tulis atomik."""
    path = Path(path)
    data = {}
    for sid, slot, pts, (w, h) in items:
        data[sid] = {"slot": int(slot), "frame": [int(w), int(h)],
                     "polygon": [[round(x / w, 6), round(y / h, 6)] for x, y in pts]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError as e:
        logger.error(f"[Setpoint] gagal simpan {path}: {e}")
        return False
