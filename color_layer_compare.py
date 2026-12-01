# color_layer_compare.py
"""
Color Layer Compare - Sistem deteksi model berdasarkan warna di posisi yang sama.

color-layer-compare.xml berisi koordinat ROI (posisi sampling).
Setiap model XML berisi properti warna untuk posisi-posisi tersebut.
Saat IDLE, sistem membandingkan warna aktual dengan properti warna tiap model.
"""
import logging
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from dataclasses import dataclass, field
import cv2
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class CompareRoi:
    """ROI di color-layer-compare.xml (hanya koordinat)."""
    id: str
    nx1: float
    ny1: float
    nx2: float
    ny2: float
    
    def to_pixels(self, frame_w, frame_h):
        """Konversi koordinat ternormalisasi ke piksel."""
        return (
            int(self.nx1 * frame_w),
            int(self.ny1 * frame_h),
            int(self.nx2 * frame_w),
            int(self.ny2 * frame_h)
        )


@dataclass
class ColorProperty:
    """Properti warna di model XML."""
    roi_id: str
    bgr: tuple  # (B, G, R)
    tol: float  # toleransi %


@dataclass
class ModelColorProfile:
    """Profil warna sebuah model."""
    model_name: str
    xml_path: Path
    colors: dict = field(default_factory=dict)  # roi_id -> ColorProperty
    
    def has_all_rois(self, compare_rois):
        """Cek apakah model punya warna untuk semua ROI di compare."""
        compare_ids = {r.id for r in compare_rois}
        return compare_ids.issubset(set(self.colors.keys()))


def load_compare_rois(path: Path) -> list:
    """Load daftar ROI dari color-layer-compare.xml."""
    if not path.exists():
        logger.warning(f"[ColorCompare] File tidak ditemukan: {path}")
        return []
    
    try:
        root = ET.parse(path).getroot()
        if root.tag != "color_layer_compare":
            logger.error(f"[ColorCompare] Bukan file color_layer_compare: {path}")
            return []
        
        rois = []
        for e in root.findall("roi"):
            roi = CompareRoi(
                id=e.get("id", ""),
                nx1=float(e.get("nx1", 0)),
                ny1=float(e.get("ny1", 0)),
                nx2=float(e.get("nx2", 0)),
                ny2=float(e.get("ny2", 0))
            )
            rois.append(roi)
        
        logger.info(f"[ColorCompare] Loaded {len(rois)} ROI dari {path.name}")
        return rois
    except Exception as e:
        logger.error(f"[ColorCompare] Gagal load {path}: {e}")
        return []


def load_model_color_profile(path: Path) -> ModelColorProfile:
    """Load profil warna dari model XML."""
    model_name = path.stem
    profile = ModelColorProfile(model_name=model_name, xml_path=path)
    
    try:
        root = ET.parse(path).getroot()
        cp = root.find("color_properties")
        if cp is None:
            return profile
        
        for e in cp.findall("color"):
            roi_id = e.get("roi_id", "")
            bgr_str = e.get("bgr", "0,0,0")
            bgr = tuple(int(v) for v in bgr_str.split(","))
            tol = float(e.get("tol", "10"))
            
            profile.colors[roi_id] = ColorProperty(
                roi_id=roi_id,
                bgr=bgr,
                tol=tol
            )
        
        logger.info(f"[ColorCompare] Loaded {len(profile.colors)} warna dari {path.name}")
    except Exception as e:
        logger.error(f"[ColorCompare] Gagal load profil warna dari {path}: {e}")
    
    return profile


def sample_color_at_roi(frame, rect):
    """Sample warna median di dalam ROI."""
    x1, y1, x2, y2 = rect
    h, w = frame.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    
    if x2 <= x1 or y2 <= y1:
        return None
    
    crop = frame[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    
    return [int(v) for v in np.median(crop.reshape(-1, 3), axis=0)]


def match_color(actual_bgr, ref_bgr, tol_pct):
    """Cek apakah warna aktual cocok dengan referensi (dalam toleransi)."""
    tol = tol_pct / 100.0 * 255.0
    diff = np.abs(np.array(actual_bgr) - np.array(ref_bgr))
    return np.all(diff <= tol)


class ColorLayerCompare:
    """Evaluator untuk color layer compare."""
    
    def __init__(self, compare_path: Path, preset_dir: Path):
        self.compare_path = compare_path
        self.preset_dir = preset_dir
        self.compare_rois = []
        self.model_profiles = {}  # model_name -> ModelColorProfile
        self.current = None  # model terkonfirmasi
        self.candidate = None
        self.live = {}  # model_name -> score
        self.on_change = None
        self._since = None
        self._last_eval = 0.0
        self.eval_interval = 0.5
        self.dwell = 3.0
        self.min_score = 0.6
        self.margin = 0.15
    
    def load(self):
        """Load compare ROIs dan semua model profiles."""
        self.compare_rois = load_compare_rois(self.compare_path)
        self.model_profiles = {}
        
        if not self.compare_rois:
            logger.warning("[ColorCompare] Tidak ada ROI di compare file")
            return
        
        # Scan semua XML di preset_dir
        for xml_path in self.preset_dir.glob("*.xml"):
            profile = load_model_color_profile(xml_path)
            if profile.colors:
                self.model_profiles[profile.model_name] = profile
                logger.info(f"[ColorCompare] Registered model: {profile.model_name} ({len(profile.colors)} warna)")
    
    def evaluate(self, get_frame, idle: bool):
        """Evaluasi model berdasarkan warna. Hanya saat IDLE."""
        if not idle or not self.compare_rois or not self.model_profiles:
            if not idle:
                self._reset_candidate()
            return
        
        now = time.monotonic()
        if now - self._last_eval < self.eval_interval:
            return
        self._last_eval = now
        
        # Ambil frame dari slot 1 (asumsi single camera)
        frame = get_frame(1)
        if frame is None:
            return
        
        h, w = frame.shape[:2]
        
        # Sample warna aktual di setiap ROI
        actual_colors = {}
        for roi in self.compare_rois:
            rect = roi.to_pixels(w, h)
            color = sample_color_at_roi(frame, rect)
            if color is not None:
                actual_colors[roi.id] = color
        
        if not actual_colors:
            return
        
        # Hitung skor untuk setiap model
        scores = {}
        for model_name, profile in self.model_profiles.items():
            matched = 0
            total = 0
            
            for roi_id, actual_bgr in actual_colors.items():
                if roi_id in profile.colors:
                    total += 1
                    prop = profile.colors[roi_id]
                    if match_color(actual_bgr, prop.bgr, prop.tol):
                        matched += 1
            
            if total > 0:
                scores[model_name] = matched / total
        
        self.live = scores
        
        # Cari model terbaik
        if scores:
            sorted_scores = sorted(scores.items(), key=lambda x: x[1], reverse=True)
            best_model, best_score = sorted_scores[0]
            
            # Cek margin dengan runner-up
            if len(sorted_scores) > 1:
                second_score = sorted_scores[1][1]
                if best_score - second_score < self.margin:
                    best_model = None  # ambigu
            
            if best_model and best_score >= self.min_score:
                if self.candidate != best_model:
                    self.candidate = best_model
                    self._since = now
                elif now - self._since >= self.dwell:
                    if self.current != best_model:
                        self.current = best_model
                        logger.info(f"[ColorCompare] Model terkonfirmasi: {best_model} (score {best_score:.2f})")
                        if self.on_change:
                            try:
                                self.on_change(best_model)
                            except Exception as e:
                                logger.error(f"[ColorCompare] on_change error: {e}", exc_info=True)
            else:
                self._reset_candidate()
        else:
            self._reset_candidate()
    
    def _reset_candidate(self):
        self.candidate = None
        self._since = None
    
    def progress(self) -> float:
        """Progress dwell untuk kandidat saat ini."""
        if self._since is None:
            return 0.0
        return time.monotonic() - self._since
    
    def get_confirmed_xml_path(self) -> Path:
        """Dapatkan path XML model yang terkonfirmasi."""
        if self.current and self.current in self.model_profiles:
            return self.model_profiles[self.current].xml_path
        return None