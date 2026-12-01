# model_autoload.py
"""Keputusan auto-load XML model saat deteksi warna terkonfirmasi (mode otomatis = Production).
Modul murni (tanpa Tk): semua bergantung pada fungsi yang disuntikkan, jadi bisa diuji tanpa GUI.

FALLBACK: bila model tidak terbaca (None), XML-nya tidak ada / rusak / tidak valid, atau file model YOLO
yang dirujuk hilang -> path=None, artinya TIDAK memuat apa pun (config aktif dibiarkan apa adanya).
"""
from collections import namedtuple
from pathlib import Path

Decision = namedtuple("Decision", "path reason detail")
# reason: ok | none | same | missing | unreadable | invalid | yolo_missing


def resolve_autoload(model, preset_dir, active_path, load_xml, validate) -> Decision:
    if not model:
        return Decision(None, "none", "tidak ada model terbaca")
    p = Path(preset_dir) / f"{model}.xml"
    if not p.exists():
        return Decision(None, "missing", f"{p.name} tidak ada di {Path(preset_dir).name}")
    try:
        same = active_path is not None and Path(active_path).resolve() == p.resolve()
    except OSError:
        same = False
    if same:
        return Decision(None, "same", f"{p.name} sudah aktif")
    try:
        cfg = load_xml(p)
    except Exception as e:  # noqa: BLE001 - XML rusak tidak boleh menjatuhkan loop UI
        return Decision(None, "unreadable", f"{p.name} gagal dibaca ({e})")
    errors, _ = validate(cfg)
    if errors:
        return Decision(None, "invalid", f"{p.name} tidak valid: {errors[0]}")
    miss = [s.model for s in cfg.sources.values() if (s.model or "").strip() and not Path(s.model).exists()]
    if miss:
        return Decision(None, "yolo_missing", f"file model YOLO tidak ditemukan: {miss[0]}")
    return Decision(p, "ok", p.name)