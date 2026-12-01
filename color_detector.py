# color_detector.py
"""Evaluator deteksi model by warna (pengganti color_model.ColorModelDetector).

- Profil warna tiap model = <color_properties> di XML model (setup-model/*.xml), dibuat lewat
  dialog "Definisi Warna Part" di logic editor.
- Posisi sampling = ROI warna (color_samples) dari config aktif.
- Hanya mengevaluasi saat IDLE; model dikonfirmasi bila confidence tertinggi stabil selama `dwell`.
Modul ini tidak mengimpor Tk. logic_editor hanya diimpor di dalam load_profiles().
"""
import logging
import time
from pathlib import Path
from typing import Callable, Optional

import color_profile as cprof

logger = logging.getLogger(__name__)


def rois_from_cfg(cfg) -> dict:
    """{roi_id: (slot, polygon)} dari ROI warna sebuah LogicConfig."""
    return {r.id: (int(r.source), [tuple(p) for p in r.points()]) for r in cfg.color_rois}


def load_profiles(preset_dir, base_cfg=None, base_name: Optional[str] = None):
    """Muat profil warna semua model di `preset_dir`.

    Return (profiles, warnings, base_cfg). `profiles` = {nama_model: ModelProfile}.
    Model dilewati (dengan peringatan) bila: XML gagal dimuat, belum punya warna part,
    warna kedaluwarsa (ROI berubah), geometri ROI warna beda dari acuan, atau ada ROI tanpa warna.
    Acuan geometri = base_cfg, atau XML `base_name`, atau geometri yang dipakai paling banyak model.
    """
    from logic_editor import load_logic_xml, color_geometry_hash, color_refs_stale

    warnings, cfgs = [], {}
    for p in sorted(Path(preset_dir).glob("*.xml")):
        try:
            cfgs[p.stem] = load_logic_xml(p)
        except Exception as e:                      # noqa: BLE001 - XML rusak tidak boleh menjatuhkan semuanya
            warnings.append(f"{p.name}: gagal dimuat ({e})")

    if base_cfg is None:
        if base_name:
            base_cfg = cfgs.get(base_name)
            if base_cfg is None:
                warnings.append(f"Acuan '{base_name}' tidak ditemukan di {preset_dir}")
        else:                                       # acuan = geometri yang dipakai paling banyak model
            groups = {}
            for _, c in sorted(cfgs.items()):
                if c.color_rois and c.color_refs and not color_refs_stale(c):
                    groups.setdefault(color_geometry_hash(c), []).append(c)
            if groups:
                base_cfg = max(groups.values(), key=len)[0]
    if base_cfg is None or not base_cfg.color_rois:
        warnings.append("Tidak ada XML dengan ROI warna + warna part sebagai acuan.")
        return {}, warnings, None

    base_hash = color_geometry_hash(base_cfg)
    base_ids = {r.id for r in base_cfg.color_rois}
    profiles = {}
    for name, cfg in sorted(cfgs.items()):
        if not cfg.color_refs:
            warnings.append(f"{name}: belum ada warna part (dilewati)")
        elif color_refs_stale(cfg):
            warnings.append(f"{name}: ROI warna berubah sejak warna diambil, ambil ulang (dilewati)")
        elif color_geometry_hash(cfg) != base_hash:
            warnings.append(f"{name}: geometri ROI warna berbeda dari acuan (dilewati)")
        elif not base_ids.issubset(cfg.color_refs):
            miss = ", ".join(sorted(base_ids - set(cfg.color_refs)))
            warnings.append(f"{name}: ROI belum punya warna: {miss} (dilewati)")
        else:
            profiles[name] = cprof.ModelProfile(name, dict(cfg.color_refs))
    return profiles, warnings, base_cfg


class ColorDetector:
    """Panggil evaluate(get_frame, idle) berkala dari main thread."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self.profiles = {}
        self.rois = {}                 # roi_id -> (slot, poly)
        self.weights = {}
        self.dwell = 5.0
        self.min_score = cprof.MIN_SCORE
        self.margin = cprof.MARGIN
        self.eval_interval = 0.2
        self.current = None            # model terkonfirmasi
        self.candidate = None
        self.live = {}                 # model -> cprof.ModelScore terakhir
        self.decision = None           # cprof.Decision terakhir
        self.on_change = None          # callback(model)
        self._since = None
        self._last_eval = None

    def configure(self, profiles: dict, rois: dict, dwell=None, min_score=None, margin=None):
        self.profiles = dict(profiles)
        self.rois = dict(rois)
        if dwell is not None:
            self.dwell = float(dwell)
        if min_score is not None:
            self.min_score = float(min_score)
        if margin is not None:
            self.margin = float(margin)
        self.weights = (cprof.discriminative_weights(self.profiles, list(self.rois))
                        if self.profiles and self.rois else {})
        self.reset()

    def reset(self):
        self.current = self.candidate = self._since = self._last_eval = None
        self.live, self.decision = {}, None

    def _reset_candidate(self):
        self.candidate, self._since = None, None

    def progress(self) -> float:
        return 0.0 if self._since is None else self._clock() - self._since

    def evaluate(self, get_frame, idle: bool):
        if not self.profiles or not self.rois:
            self._reset_candidate()
            self.live, self.decision = {}, None
            return
        if not idle:                    # siklus berjalan: dwell dibatalkan, model terakhir dipertahankan
            self._reset_candidate()
            return
        now = self._clock()
        if self._last_eval is not None and now - self._last_eval < self.eval_interval:
            return
        self._last_eval = now

        by_slot = {}
        for rid, (slot, poly) in self.rois.items():
            by_slot.setdefault(slot, {})[rid] = poly
        samples = {}
        for slot, polys in by_slot.items():
            f = get_frame(int(slot))
            if f is not None:
                samples.update(cprof.sample_rois(f, polys))
        if not samples:
            self._reset_candidate()
            self.live, self.decision = {}, None
            return

        scores = cprof.score_models(samples, self.profiles, self.weights)
        self.live = scores
        d = cprof.decide(scores, self.min_score, self.margin)
        self.decision = d
        cand = d.best
        if cand != self.candidate:      # kandidat berubah -> dwell mulai lagi
            self.candidate = cand
            self._since = now if cand else None
            return
        if cand and cand != self.current and now - self._since >= self.dwell:
            self.current = cand
            logger.info(f"[Color] Model terkonfirmasi: {cand} (skor {d.score:.2f}, peringkat 2: {d.runner_up:.2f})")
            if self.on_change:
                try:
                    self.on_change(cand)
                except Exception as e:  # noqa: BLE001
                    logger.error(f"[Color] on_change error: {e}", exc_info=True)
