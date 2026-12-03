# color_profile.py
"""Profil warna per model (part) untuk deteksi model by warna. Modul murni: tanpa Tk, tanpa akses file.

Alur:
  1. Definisi : RefCapture.add(frame, poly) berkali-kali -> finish() -> ColorRef (per ROI, per model)
                lalu (opsional) tambah warna DETEKSI lain / warna ABAIKAN lewat ColorRef.more / ColorRef.ignore
  2. Simpan   : profile_to_element(ModelProfile) -> <color_properties> (ditaruh di XML model)
  3. Deteksi  : sample_rois(frame, rois) -> score_models(samples, profiles, weights) -> decide(scores)

Penilaian satu area (roi_match):
  a. piksel yang cocok dengan salah satu warna ABAIKAN dikeluarkan lebih dulu
  b. skor = porsi piksel SISA yang cocok dengan salah satu warna DETEKSI
  c. bila yang tersisa < MIN_KEEP dari seluruh piksel area -> skor 0 (hampir semuanya diabaikan = tak ada bukti)
  Piksel yang cocok dengan warna Abaikan DAN Deteksi sekaligus -> Abaikan menang.

Warna dibandingkan di ruang CIELAB (float, L 0..100, a/b ~ -127..127) memakai jarak dE
dengan bobot L diperkecil (L_WEIGHT) supaya tahan terhadap perubahan terang-gelap.
"""
import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from itertools import combinations
from typing import Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)

# ── Parameter bawaan ────────────────────────────────────────────────────────
L_WEIGHT = 0.5        # bobot selisih L (kecerahan) terhadap a/b (rona)
TOL_K = 2.5           # toleransi otomatis = TOL_K x sebaran (dE) piksel referensi
TOL_MIN = 6.0         # batas bawah toleransi (dE)
TOL_MAX = 30.0        # batas atas toleransi (dE)
NOISY_SIGMA = 8.0     # sebaran dE di atas ini = ROI tidak seragam (peringatan)
W_FULL = 15.0         # jarak dE antar-model yang dianggap "sepenuhnya informatif" (bobot 1.0)
MAX_PX = 2000         # maksimum piksel yang dipakai per ROI per frame (hemat CPU)
MIN_SCORE = 0.6
MARGIN = 0.15
MIN_KEEP = 0.15       # porsi minimum piksel area yang TIDAK diabaikan agar area dinilai (selain itu skor 0)


# ═══════════════════════════════════════════════════════════════════════════
#  Dasar: piksel ROI & konversi Lab
# ═══════════════════════════════════════════════════════════════════════════

def roi_pixels(frame, poly, max_px: Optional[int] = MAX_PX, rng=None):
    """Piksel BGR (N,3 uint8) di dalam polygon. None bila di luar frame / kosong."""
    h, w = frame.shape[:2]
    pts = np.array(poly, np.int32).reshape(-1, 2)
    x0, y0 = np.maximum(pts.min(axis=0), 0)
    x1, y1 = np.minimum(pts.max(axis=0) + 1, [w, h])
    if x1 <= x0 or y1 <= y0:
        return None
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    local = (pts - np.array([x0, y0])).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillPoly(mask, [local], 255)
    px = frame[y0:y1, x0:x1][mask > 0]
    if len(px) == 0:
        return None
    if max_px and len(px) > max_px:
        rng = rng or np.random.default_rng(0)
        px = px[rng.choice(len(px), max_px, replace=False)]
    return px


def bgr_to_lab(px) -> np.ndarray:
    """(N,3) BGR uint8 -> (N,3) float32 Lab (L 0..100)."""
    a = np.asarray(px, np.uint8).reshape(-1, 1, 3).astype(np.float32) / 255.0
    return cv2.cvtColor(a, cv2.COLOR_BGR2Lab).reshape(-1, 3)


def delta_e(lab, ref_lab) -> np.ndarray:
    """Jarak warna tiap baris `lab` (N,3) ke satu `ref_lab` (3,), L diberi bobot L_WEIGHT."""
    d = np.asarray(lab, np.float32) - np.asarray(ref_lab, np.float32)
    d = d.reshape(-1, 3).copy()
    d[:, 0] *= L_WEIGHT
    return np.sqrt((d * d).sum(axis=1))


def lab_to_bgr(lab) -> tuple:
    """Lab (3,) -> (B, G, R) int untuk swatch di UI."""
    a = np.array(lab, np.float32).reshape(1, 1, 3)
    bgr = cv2.cvtColor(a, cv2.COLOR_Lab2BGR).reshape(3)
    return tuple(int(round(float(np.clip(v, 0, 1)) * 255)) for v in bgr)


# ═══════════════════════════════════════════════════════════════════════════
#  Referensi warna (per model, per ROI)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class ColorRef:
    roi_id: str
    lab: tuple            # (L, a, b) warna DETEKSI utama (median piksel referensi)
    sigma: tuple          # (sL, sa, sb) sebaran robust (MAD) per kanal warna utama
    tol: float            # toleransi dE warna utama
    more: list = field(default_factory=list)      # warna DETEKSI tambahan: [(lab, tol), ...]
    ignore: list = field(default_factory=list)    # warna ABAIKAN: [(lab, tol), ...]

    @property
    def spread(self) -> float:
        """Sebaran gabungan dalam satuan dE."""
        sl, sa, sb = self.sigma
        return float(np.sqrt((L_WEIGHT * sl) ** 2 + sa ** 2 + sb ** 2))

    @property
    def noisy(self) -> bool:
        return self.spread > NOISY_SIGMA

    def detect_colors(self) -> list:
        """Semua warna deteksi [(lab, tol), ...], warna utama di depan."""
        return [(tuple(self.lab), float(self.tol))] + [(tuple(l), float(t)) for l, t in self.more]

    def ignore_colors(self) -> list:
        return [(tuple(l), float(t)) for l, t in self.ignore]

    def remove_detect(self, index: int) -> bool:
        """Hapus warna DETEKSI ke-`index` (0 = warna utama, 1.. = isi `more`).
        Warna utama hanya bisa dihapus bila masih ada warna tambahan (yang pertama naik jadi utama).
        Return False bila tidak bisa dihapus -> hapus seluruh setpoint lewat ModelProfile.remove_ref()."""
        if index < 0 or index > len(self.more):
            return False
        if index == 0:
            if not self.more:
                return False
            lab, tol = self.more.pop(0)
            self.lab, self.tol = tuple(lab), float(tol)
            self.sigma = (0.0, 0.0, 0.0)
            return True
        del self.more[index - 1]
        return True

    def remove_ignore(self, index: int) -> bool:
        """Hapus warna ABAIKAN ke-`index`."""
        if 0 <= index < len(self.ignore):
            del self.ignore[index]
            return True
        return False
    
@dataclass
class ModelProfile:
    model_name: str
    refs: dict = field(default_factory=dict)      # roi_id -> ColorRef

    def has_all(self, roi_ids) -> bool:
        return set(roi_ids).issubset(self.refs)

    def missing(self, roi_ids) -> list:
        return [i for i in roi_ids if i not in self.refs]

    def remove_ref(self, roi_id: str) -> bool:
        """Hapus seluruh setpoint warna untuk satu ROI. True bila ada yang dihapus."""
        return self.refs.pop(roi_id, None) is not None

def auto_tol(sigma, k: float = TOL_K, t_min: float = TOL_MIN, t_max: float = TOL_MAX) -> float:
    sl, sa, sb = sigma
    s = float(np.sqrt((L_WEIGHT * sl) ** 2 + sa ** 2 + sb ** 2))
    return float(np.clip(k * s, t_min, t_max))


class RefCapture:
    """Kumpulkan piksel sebuah ROI dari banyak frame, lalu hasilkan ColorRef."""

    def __init__(self, roi_id: str, max_px: int = MAX_PX, seed: int = 0):
        self.roi_id = roi_id
        self._max_px = max_px
        self._rng = np.random.default_rng(seed)
        self._chunks = []
        self.n_frames = 0

    def add(self, frame, poly) -> bool:
        px = roi_pixels(frame, poly, self._max_px, self._rng)
        if px is None:
            return False
        self._chunks.append(bgr_to_lab(px))
        self.n_frames += 1
        return True

    def finish(self, k: float = TOL_K, t_min: float = TOL_MIN, t_max: float = TOL_MAX) -> Optional[ColorRef]:
        if not self._chunks:
            return None
        lab = np.concatenate(self._chunks, axis=0)
        med = np.median(lab, axis=0)
        sigma = 1.4826 * np.median(np.abs(lab - med), axis=0)       # MAD -> setara std
        return ColorRef(
            roi_id=self.roi_id,
            lab=tuple(float(v) for v in med),
            sigma=tuple(float(v) for v in sigma),
            tol=auto_tol(sigma, k, t_min, t_max),
        )


# ═══════════════════════════════════════════════════════════════════════════
#  Sampling live & skor
# ═══════════════════════════════════════════════════════════════════════════

def sample_rois(frame, rois: dict, max_px: int = MAX_PX) -> dict:
    """rois: {roi_id: poly}. Return {roi_id: Lab (N,3)}; ROI di luar frame dilewati."""
    rng = np.random.default_rng(0)
    out = {}
    for rid, poly in rois.items():
        px = roi_pixels(frame, poly, max_px, rng)
        if px is not None:
            out[rid] = bgr_to_lab(px)
    return out


def roi_match(lab_px, ref: ColorRef) -> float:
    """Skor 0..1 satu area: (1) buang piksel berwarna ABAIKAN, (2) porsi sisanya yang cocok
    dengan salah satu warna DETEKSI. Sisa < MIN_KEEP dari seluruh piksel -> 0."""
    if lab_px is None or len(lab_px) == 0:
        return 0.0
    n = len(lab_px)
    keep = np.ones(n, bool)
    for lab, tol in ref.ignore_colors():
        keep &= delta_e(lab_px, lab) > tol
    kept = int(keep.sum())
    if kept == 0 or kept < MIN_KEEP * n:
        return 0.0
    hit = np.zeros(n, bool)
    for lab, tol in ref.detect_colors():
        hit |= delta_e(lab_px, lab) <= tol
    return float((hit & keep).sum() / kept)


def ref_distance(a: ColorRef, b: ColorRef) -> float:
    """Jarak dE terkecil antara warna deteksi mana pun milik a dan milik b."""
    return min(float(delta_e([la], lb)[0]) for la, _ in a.detect_colors() for lb, _ in b.detect_colors())


def discriminative_weights(profiles: dict, roi_ids, full: float = W_FULL) -> dict:
    """Bobot tiap ROI 0..1 menurut seberapa berbeda warna antar-model di ROI itu.
    ROI yang warnanya sama di semua model -> 0. ROI yang hanya dimiliki <2 model -> 1."""
    w = {}
    for rid in roi_ids:
        refs = [p.refs[rid] for p in profiles.values() if rid in p.refs]
        if len(refs) < 2:
            w[rid] = 1.0
            continue
        ds = [ref_distance(a, b) for a, b in combinations(refs, 2)]
        w[rid] = float(np.clip(np.mean(ds) / full, 0.0, 1.0))
    if not any(v > 0 for v in w.values()):          # semua model identik: jangan bagi nol
        w = {rid: 1.0 for rid in roi_ids}
    return w


@dataclass
class ModelScore:
    score: float                                   # 0..1 (rata-rata berbobot)
    per_roi: dict = field(default_factory=dict)    # roi_id -> porsi cocok 0..1
    missing: list = field(default_factory=list)    # ROI live yang tidak didefinisikan model ini


def score_models(samples: dict, profiles: dict, weights: Optional[dict] = None) -> dict:
    """samples: {roi_id: Lab px}; profiles: {model_name: ModelProfile}.
    ROI yang tidak didefinisikan sebuah model dihitung 0 (model tanpa definisi lengkap sulit menang)."""
    if not samples:
        return {}
    if weights is None:
        weights = discriminative_weights(profiles, list(samples))
    wsum = sum(weights.get(r, 1.0) for r in samples) or 1.0
    out = {}
    for name, prof in profiles.items():
        per, miss, acc = {}, [], 0.0
        for rid, lab in samples.items():
            ref = prof.refs.get(rid)
            if ref is None:
                miss.append(rid)
                f = 0.0
            else:
                f = roi_match(lab, ref)
            per[rid] = f
            acc += weights.get(rid, 1.0) * f
        out[name] = ModelScore(score=acc / wsum, per_roi=per, missing=miss)
    return out


@dataclass
class Decision:
    best: Optional[str]          # None bila belum yakin
    score: float                 # skor terbaik (confidence)
    runner_up: float             # skor peringkat 2 (0 bila hanya 1 model)
    reason: str                  # ok | low | ambiguous | none


def decide(scores: dict, min_score: float = MIN_SCORE, margin: float = MARGIN) -> Decision:
    """Pilih model dengan confidence tertinggi bila cukup tinggi dan unggul dari peringkat 2."""
    if not scores:
        return Decision(None, 0.0, 0.0, "none")
    ranked = sorted(((s.score, n) for n, s in scores.items()), reverse=True)
    top, name = ranked[0]
    second = ranked[1][0] if len(ranked) > 1 else 0.0
    if top < min_score:
        return Decision(None, top, second, "low")
    if len(ranked) > 1 and top - second < margin:
        return Decision(None, top, second, "ambiguous")
    return Decision(name, top, second, "ok")


# ═══════════════════════════════════════════════════════════════════════════
#  Pemeriksaan keterpisahan antar-model (dipakai saat definisi)
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class SepPair:
    a: str
    b: str
    roi_id: str          # ROI yang paling membedakan keduanya ("" bila tidak ada ROI bersama)
    de: float            # jarak dE di ROI tersebut
    needed: float        # tol_a + tol_b di ROI tersebut
    ok: bool             # True bila lingkup toleransi keduanya tidak saling tumpang


def _worst_pair(ra: ColorRef, rb: ColorRef):
    """Pasangan warna deteksi (satu dari a, satu dari b) yang paling sulit dibedakan: (gap, de, needed)."""
    worst = None
    for la, ta in ra.detect_colors():
        for lb, tb in rb.detect_colors():
            de = float(delta_e([la], lb)[0])
            gap = de - (ta + tb)
            if worst is None or gap < worst[0]:
                worst = (gap, de, ta + tb)
    return worst


def separability(profiles: dict, roi_ids=None) -> list:
    """Untuk tiap pasangan model, cari ROI yang paling membedakan. ok=False = sulit dibedakan."""
    out = []
    for (na, pa), (nb, pb) in combinations(sorted(profiles.items()), 2):
        ids = roi_ids if roi_ids is not None else sorted(set(pa.refs) & set(pb.refs))
        best = None
        for rid in ids:
            ra, rb = pa.refs.get(rid), pb.refs.get(rid)
            if ra is None or rb is None:
                continue
            gap, de, need = _worst_pair(ra, rb)
            if best is None or gap > best[0]:
                best = (gap, rid, de, need)
        if best is None:
            out.append(SepPair(na, nb, "", 0.0, 0.0, False))
        else:
            out.append(SepPair(na, nb, best[1], best[2], best[3], best[0] >= 0))
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  XML: <color_properties> (bagian dari XML model)
# ═══════════════════════════════════════════════════════════════════════════
#  <color roi_id= lab= sigma= tol=>            <- warna deteksi utama
#      <detect lab= tol=/>                      <- warna deteksi tambahan (0..n)
#      <ignore lab= tol=/>                      <- warna diabaikan (0..n)
#  </color>
#  XML lama (tanpa anak) tetap terbaca: satu warna deteksi, tanpa abaikan.

XML_TAG = "color_properties"
XML_VERSION = "1"


def _fmt(vals) -> str:
    return ",".join(f"{float(v):.2f}" for v in vals)


def _parse3(s: str) -> tuple:
    v = tuple(float(x) for x in s.split(","))
    if len(v) != 3:
        raise ValueError(f"Butuh 3 nilai, dapat: {s!r}")
    return v


def profile_to_element(profile: ModelProfile) -> ET.Element:
    el = ET.Element(XML_TAG)
    el.set("version", XML_VERSION)
    el.set("space", "lab")
    for rid in sorted(profile.refs):
        r = profile.refs[rid]
        c = ET.SubElement(el, "color")
        c.set("roi_id", r.roi_id)
        c.set("lab", _fmt(r.lab))
        c.set("sigma", _fmt(r.sigma))
        c.set("tol", f"{r.tol:.2f}")
        for tag, items in (("detect", r.more), ("ignore", r.ignore)):
            for lab, tol in items:
                x = ET.SubElement(c, tag)
                x.set("lab", _fmt(lab))
                x.set("tol", f"{float(tol):.2f}")
    return el


def _read_extra(c: ET.Element, tag: str, model_name: str, rid: str) -> list:
    out = []
    for x in c.findall(tag):
        try:
            out.append((_parse3(x.get("lab", "")), float(x.get("tol", TOL_MIN))))
        except (ValueError, TypeError) as e:
            logger.warning(f"[ColorProfile] {model_name}: <{tag}> pada '{rid}' dilewati ({e})")
    return out


def profile_from_element(el: Optional[ET.Element], model_name: str) -> ModelProfile:
    """Baca <color_properties>. Entri rusak dilewati (dicatat di log), bukan menggagalkan semuanya.
    Format lama (atribut bgr=, tanpa lab=) tidak dibaca: model itu harus didefinisikan ulang."""
    prof = ModelProfile(model_name=model_name)
    if el is None or el.tag != XML_TAG:
        return prof
    for c in el.findall("color"):
        rid = c.get("roi_id", "")
        try:
            if not rid or c.get("lab") is None:
                raise ValueError("roi_id/lab tidak ada")
            lab = _parse3(c.get("lab"))
            sigma = _parse3(c.get("sigma", "0,0,0"))
            tol = float(c.get("tol", TOL_MIN))
            prof.refs[rid] = ColorRef(rid, lab, sigma, tol,
                                      more=_read_extra(c, "detect", model_name, rid),
                                      ignore=_read_extra(c, "ignore", model_name, rid))
        except (ValueError, TypeError) as e:
            logger.warning(f"[ColorProfile] {model_name}: entri warna '{rid}' dilewati ({e})")
    return prof