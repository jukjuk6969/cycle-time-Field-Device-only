# color_model.py
"""Deteksi model (A/B/...) dari warna di dalam polygon, hanya saat IDLE, dengan dwell time.
Data ROI warna ada di LogicConfig.color_rois (lihat logic_editor.py):
r.model, r.colors (list BGR), r.tol (%), r.match_mode ("OR"|"AND"), r.source, r.points()
Parameter global: cfg.color_params = {"dwell": detik, "min_ratio": 0..1}
"""
import logging
import time
import cv2
import numpy as np

logger = logging.getLogger(__name__)


def _crop_mask(frame, poly):
    """Return (crop, mask) hanya di bounding box polygon (hemat CPU)."""
    h, w = frame.shape[:2]
    pts = np.array(poly, np.int32).reshape(-1, 2)
    x0, y0 = np.maximum(pts.min(axis=0), 0)
    x1, y1 = np.minimum(pts.max(axis=0) + 1, [w, h])
    if x1 <= x0 or y1 <= y0:
        return None, None
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillPoly(mask, [(pts - [x0, y0]).reshape(-1, 1, 2)], 255)
    return frame[y0:y1, x0:x1], mask


def sample_color(frame, poly):
    """Warna median (B, G, R) di dalam polygon. None bila polygon di luar frame."""
    crop, mask = _crop_mask(frame, poly)
    if crop is None:
        return None
    px = crop[mask > 0]
    if len(px) == 0:
        return None
    return [int(v) for v in np.median(px, axis=0)]


def match_ratio(frame, poly, ref_bgr, tol_pct):
    """Porsi piksel (0..1) di polygon yang tiap kanal BGR-nya dalam ref +/- tol_pct% dari 255.
    Untuk kompatibilitas dengan single color (format lama)."""
    crop, mask = _crop_mask(frame, poly)
    if crop is None:
        return 0.0
    px = crop[mask > 0].astype(np.int16)
    if len(px) == 0:
        return 0.0
    tol = tol_pct / 100.0 * 255.0
    ok = np.all(np.abs(px - np.array(ref_bgr, np.int16)) <= tol, axis=1)
    return float(ok.mean())

def match_ratio_multi(frame, poly, ref_colors, tol_pct, match_mode="OR"):
    """Porsi piksel (0..1) di polygon yang cocok dengan beberapa warna referensi."""
    if not ref_colors:
        return 0.0
    
    crop, mask = _crop_mask(frame, poly)
    if crop is None:
        return 0.0
    
    px = crop[mask > 0].astype(np.int16)
    if len(px) == 0:
        return 0.0
    
    tol = tol_pct / 100.0 * 255.0
    
    if match_mode == "OR":
        matched = np.zeros(len(px), dtype=bool)
        for bgr in ref_colors:
            diff = np.abs(px - np.array(bgr, np.int16))
            ok = np.all(diff <= tol, axis=1)
            matched |= ok
        return float(matched.mean())
    
    else:  # AND
        min_ratio_per_color = 0.01
        ratios = []
        for bgr in ref_colors:
            diff = np.abs(px - np.array(bgr, np.int16))
            ok = np.all(diff <= tol, axis=1)
            ratio = float(ok.mean())
            if ratio < min_ratio_per_color:
                return 0.0
            ratios.append(ratio)
        return sum(ratios) / len(ratios) if ratios else 0.0
class ColorModelDetector:
    def __init__(self, get_cfg):
        """get_cfg() -> LogicConfig aktif (boleh None)."""
        self._get_cfg = get_cfg
        self.margin = 0.15        # selisih minimal skor dengan model terbaik ke-2
        self.eval_interval = 0.2
        self.current = None       # model terkonfirmasi
        self.candidate = None
        self.live = {}            # model -> skor terakhir
        self.on_change = None     # callback(model)
        self._since = None
        self._last_eval = 0.0

    # ---- akses config ----
    def rois(self, slot=None):
        # Sementara dinonaktifkan: ColorRoi kini hanya berisi geometri (tanpa model/warna).
        # Digantikan evaluator color_profile di langkah 5.
        return []

    def _params(self):
        cfg = self._get_cfg()
        p = getattr(cfg, "color_params", None) or {}
        return float(p.get("dwell", 5.0)), float(p.get("min_ratio", 0.6))

    @property
    def dwell(self) -> float:
        return self._params()[0]

    def progress(self) -> float:
        return 0.0 if self._since is None else time.monotonic() - self._since

    def _reset_candidate(self):
        self.candidate, self._since = None, None

    # ---- logika utama ----
    def evaluate(self, get_frame, idle: bool):
        """Panggil berkala dari main thread. get_frame(slot) -> frame BGR / None."""
        rs = self.rois()
        if not rs:
            self._reset_candidate()
            self.current = None
            self.live = {}
            return
        
        if not idle:                       # siklus berjalan: dwell dibatalkan, model terakhir dipertahankan
            self._reset_candidate()
            return
        
        now = time.monotonic()
        if now - self._last_eval < self.eval_interval:
            return
        self._last_eval = now
        
        dwell, min_ratio = self._params()
        scores = {}
        
        for r in rs:
            f = get_frame(int(r.source))
            if f is None:
                continue
            
            # Support multi-drop colors
            if hasattr(r, 'colors') and r.colors:
                # New format: multiple colors
                match_mode = getattr(r, 'match_mode', 'OR')
                s = match_ratio_multi(f, r.points(), r.colors, float(r.tol), match_mode)
            else:
                # Legacy format: single color
                s = match_ratio(f, r.points(), r.color, float(r.tol))
            
            scores[r.model] = max(scores.get(r.model, 0.0), s)
        
        self.live = scores
        
        ok = sorted(((s, m) for m, s in scores.items() if s >= min_ratio), reverse=True)
        cand = None
        if ok and (len(ok) == 1 or ok[0][0] - ok[1][0] >= self.margin):
            cand = ok[0][1]                # ambigu (dua model mirip) -> tidak ada kandidat
        
        if cand != self.candidate:         # kandidat berubah -> dwell mulai lagi
            self.candidate = cand
            self._since = now if cand else None
            return
        
        if cand and cand != self.current and now - self._since >= dwell:
            self.current = cand
            logger.info(f"[Color] Model terkonfirmasi: {cand} (skor {scores})")
            if self.on_change:
                try:
                    self.on_change(cand)
                except Exception as e:
                    logger.error(f"[Color] on_change error: {e}", exc_info=True)