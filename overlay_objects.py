# overlay_objects.py
"""Objek overlay untuk uji deteksi model by warna - menutupi piksel kamera yang dibaca program.

File JSON (nama objek = kunci). Contoh config/test_objects.json:
{
  "objek1": {
    "slot": 1,
    "polygon": [[400, 300], [640, 300], [640, 420], [400, 420]],
    "frame": [640, 480],
    "model": "K1AL"
  },
  "objek2": {"slot": 1, "polygon": [[10, 10], [90, 10], [50, 80]], "bgr": [40, 40, 200]}
}
  slot     : nomor source (sama dengan S1, S2, ... di logic editor)
  polygon  : minimal 3 titik [x, y] dalam piksel frame source tsb
  frame    : (opsional) [lebar, tinggi] saat objek dibuat; bila resolusi kamera berbeda, polygon diskalakan
  model    : (opsional) nama model (nama file XML di setup-model). Bagian objek yang menutupi ROI warna
             akan "terlihat" memakai warna part model itu di ROI tersebut
  bgr      : (opsional) [B, G, R] warna rata untuk seluruh objek (dipakai bila tidak ada model)
  visible  : (opsional, bawaan true)
Tanpa model dan bgr, objek berwarna abu-abu.

apply(frame, slot, ...) mengembalikan salinan frame yang sudah ditutup objek (frame asli tidak diubah).
Bila tidak ada objek untuk slot itu, frame asli dikembalikan apa adanya (tanpa salinan).
Modul murni: tanpa Tk.
"""
import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

import color_profile as cprof

logger = logging.getLogger(__name__)

BODY_BGR = (70, 70, 70)       # bagian objek model yang tidak menutupi ROI warna
GRAY_BGR = (128, 128, 128)    # objek tanpa model dan tanpa bgr


@dataclass
class OverlayObject:
    name: str
    slot: int
    polygon: list                      # [[x, y], ...] dalam piksel frame (ukuran `frame`)
    frame: Optional[tuple] = None      # (w, h) saat dibuat; None = tanpa penskalaan
    model: str = ""
    bgr: Optional[tuple] = None
    visible: bool = True

    def scale_for(self, fw: int, fh: int):
        if not self.frame or not self.frame[0] or not self.frame[1]:
            return 1.0, 1.0
        return fw / self.frame[0], fh / self.frame[1]

    def points_for(self, fw: int, fh: int) -> np.ndarray:
        """Titik polygon (N,2 int32) dalam koordinat frame berukuran fw x fh."""
        sx, sy = self.scale_for(fw, fh)
        p = np.array(self.polygon, np.float64).reshape(-1, 2) * [sx, sy]
        return np.round(p).astype(np.int32)

    def to_json(self) -> dict:
        d = {"slot": int(self.slot),
             "polygon": [[round(float(x), 1), round(float(y), 1)] for x, y in self.polygon]}
        if self.frame:
            d["frame"] = [int(self.frame[0]), int(self.frame[1])]
        if self.model:
            d["model"] = self.model
        if self.bgr is not None:
            d["bgr"] = [int(v) for v in self.bgr]
        if not self.visible:
            d["visible"] = False
        return d


def _parse_object(name: str, d) -> OverlayObject:
    """Raise ValueError bila tidak valid."""
    if not isinstance(d, dict):
        raise ValueError("bukan objek JSON")
    slot = d.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int) or slot < 1:
        raise ValueError(f"slot harus bilangan bulat >= 1 (dapat {slot!r})")
    poly = d.get("polygon")
    if not isinstance(poly, list) or len(poly) < 3:
        raise ValueError("polygon minimal 3 titik")
    pts = []
    for p in poly:
        if (not isinstance(p, (list, tuple)) or len(p) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in p)):
            raise ValueError(f"titik tidak valid: {p!r}")
        pts.append([float(p[0]), float(p[1])])
    frame = d.get("frame")
    if frame is not None:
        if (not isinstance(frame, (list, tuple)) or len(frame) != 2
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in frame)):
            raise ValueError(f"frame harus [lebar, tinggi] positif (dapat {frame!r})")
        frame = (int(frame[0]), int(frame[1]))
    bgr = d.get("bgr")
    if bgr is not None:
        if (not isinstance(bgr, (list, tuple)) or len(bgr) != 3
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 255 for v in bgr)):
            raise ValueError(f"bgr harus [B, G, R] 0..255 (dapat {bgr!r})")
        bgr = tuple(int(v) for v in bgr)
    model = d.get("model", "")
    if not isinstance(model, str):
        raise ValueError("model harus teks")
    return OverlayObject(name=name, slot=slot, polygon=pts, frame=frame, model=model.strip(),
                         bgr=bgr, visible=bool(d.get("visible", True)))


class OverlayStore:
    """Kumpulan objek overlay. Urutan = urutan gambar (terakhir = paling atas)."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.objects = {}              # name -> OverlayObject
        self._order = []
        self.dirty = False

    # ── file ───────────────────────────────────────────────────────────────
    def load(self) -> list:
        """Muat dari self.path. Return daftar peringatan. File tidak ada = kosong (bukan error)."""
        warnings = []
        self.objects, self._order, self.dirty = {}, [], False
        if self.path is None or not self.path.exists():
            return warnings
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            return [f"{self.path.name}: gagal dibaca ({e})"]
        if not isinstance(data, dict):
            return [f"{self.path.name}: isi harus objek JSON {{nama: {{...}}}}"]
        for name, d in data.items():
            try:
                self.objects[name] = _parse_object(name, d)
                self._order.append(name)
            except ValueError as e:
                warnings.append(f"{name}: dilewati ({e})")
        return warnings

    def save(self) -> bool:
        if self.path is None:
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            data = {n: self.objects[n].to_json() for n in self._order}
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            self.dirty = False
            return True
        except OSError as e:
            logger.error(f"[Overlay] gagal simpan {self.path}: {e}")
            return False

    # ── kelola objek ───────────────────────────────────────────────────────
    def unique_name(self, prefix: str = "objek") -> str:
        i = 1
        while f"{prefix}{i}" in self.objects:
            i += 1
        return f"{prefix}{i}"

    def add(self, slot: int, points, frame_size=None, name: Optional[str] = None,
            model: str = "", bgr=None) -> str:
        """Buat objek baru. points: minimal 3 titik (x, y). Raise ValueError bila tidak valid."""
        name = (name or "").strip() or self.unique_name()
        if name in self.objects:
            raise ValueError(f"nama '{name}' sudah dipakai")
        d = {"slot": int(slot), "polygon": [list(p) for p in points], "model": model}
        if frame_size:
            d["frame"] = list(frame_size)
        if bgr is not None:
            d["bgr"] = list(bgr)
        obj = _parse_object(name, d)
        self.objects[name] = obj
        self._order.append(name)
        self.dirty = True
        return name

    def remove(self, name: str):
        if name in self.objects:
            del self.objects[name]
            self._order.remove(name)
            self.dirty = True

    def set_fill(self, name: str, model: Optional[str] = None, bgr=None):
        o = self.objects[name]
        if model is not None:
            o.model = model.strip()
        if bgr is not None:
            o.bgr = tuple(int(v) for v in bgr)
        self.dirty = True

    def bring_front(self, name: str):
        if name in self._order:
            self._order.remove(name)
            self._order.append(name)

    def names(self, slot: Optional[int] = None) -> list:
        return [n for n in self._order if slot is None or self.objects[n].slot == slot]

    def move(self, name: str, dx: float, dy: float, fw: int, fh: int):
        """Geser objek sebesar (dx, dy) piksel pada frame berukuran fw x fh."""
        o = self.objects[name]
        sx, sy = o.scale_for(fw, fh)
        o.polygon = [[x + dx / sx, y + dy / sy] for x, y in o.polygon]
        self.dirty = True

    def hit_test(self, slot: int, x: float, y: float, fw: int, fh: int) -> Optional[str]:
        """Objek teratas (visible) di titik (x, y) pada frame fw x fh, atau None."""
        for n in reversed(self._order):
            o = self.objects[n]
            if o.slot != slot or not o.visible:
                continue
            pts = o.points_for(fw, fh).reshape(-1, 1, 2).astype(np.float32)
            if cv2.pointPolygonTest(pts, (float(x), float(y)), False) >= 0:
                return n
        return None

    # ── terapkan ke frame ──────────────────────────────────────────────────
    def apply(self, frame, slot: int, rois: Optional[dict] = None, profiles: Optional[dict] = None):
        """Frame setelah ditutup objek `slot` (salinan). Tanpa objek: frame asli dikembalikan.
        rois = {roi_id: (slot, polygon)} dan profiles = {model: ModelProfile} dipakai untuk objek ber-model."""
        objs = [self.objects[n] for n in self._order
                if self.objects[n].visible and self.objects[n].slot == slot]
        if not objs or frame is None:
            return frame
        out = frame.copy()
        h, w = out.shape[:2]
        for o in objs:
            pts = o.points_for(w, h)
            x0, y0 = max(int(pts[:, 0].min()), 0), max(int(pts[:, 1].min()), 0)
            x1, y1 = min(int(pts[:, 0].max()) + 1, w), min(int(pts[:, 1].max()) + 1, h)
            if x1 <= x0 or y1 <= y0:
                continue                                    # seluruhnya di luar frame
            origin = np.array([x0, y0], np.int32)
            om = np.zeros((y1 - y0, x1 - x0), np.uint8)
            cv2.fillPoly(om, [(pts - origin).reshape(-1, 1, 2)], 255)
            inside = om > 0
            region = out[y0:y1, x0:x1]
            prof = (profiles or {}).get(o.model) if o.model else None
            if prof is not None:
                region[inside] = BODY_BGR
                for rid, (rslot, rpoly) in (rois or {}).items():
                    ref = prof.refs.get(rid)
                    if rslot != slot or ref is None:
                        continue
                    rm = np.zeros_like(om)
                    rp = (np.array(rpoly, np.int32).reshape(-1, 2) - origin).astype(np.int32)
                    cv2.fillPoly(rm, [rp.reshape(-1, 1, 2)], 255)
                    region[(rm > 0) & inside] = cprof.lab_to_bgr(ref.lab)
            elif o.bgr is not None:
                region[inside] = o.bgr
            else:
                region[inside] = GRAY_BGR
        return out
