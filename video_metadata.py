# video_metadata.py
"""Metadata MP4 untuk video rekaman: model yang terdeteksi/dipakai, stasiun, waktu mulai. Modul murni (tanpa Tk).

Ditulis ke container MP4 lewat opsi ffmpeg `-metadata` (tanpa encode ulang, tanpa file tambahan):
  title        : "<line> | ST<station> | <model>"            (terlihat di banyak pemutar)
  comment      : JSON ringkas semua field                    (terlihat di properti file / pemutar umum)
  ct_model, ct_model_detected, ct_model_source, ct_model_xml, ct_station, ct_line, ct_name,
  ct_start, ct_kind                                          (kunci khusus, dibaca lewat ffprobe / read_tags)
Kunci khusus butuh `-movflags +use_metadata_tags` (MOVFLAGS di bawah, sudah mencakup +faststart).
Model tidak diketahui -> kunci ct_model* dihilangkan dan title memakai "model tidak diketahui".
"""
import json
import re
import subprocess
from datetime import datetime
from typing import Optional

MOVFLAGS = "+faststart+use_metadata_tags"
UNKNOWN = "model tidak diketahui"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
MAX_LEN = 200


def _clean(v) -> str:
    return _CTRL.sub(" ", "" if v is None else str(v)).strip()[:MAX_LEN]


def build_tags(model="", model_detected="", model_source="", model_xml="",
               station="", line="", name="", start_ts: Optional[float] = None, kind="") -> dict:
    """Return dict tag -> teks (hanya yang terisi, kecuali title dan comment yang selalu ada)."""
    f = {
        "ct_model": _clean(model),
        "ct_model_detected": _clean(model_detected),
        "ct_model_source": _clean(model_source),
        "ct_model_xml": _clean(model_xml),
        "ct_station": _clean(station),
        "ct_line": _clean(line),
        "ct_name": _clean(name),
        "ct_start": datetime.fromtimestamp(start_ts).strftime("%Y-%m-%d %H:%M:%S") if start_ts else "",
        "ct_kind": _clean(kind),
    }
    f = {k: v for k, v in f.items() if v}
    who = " | ".join(p for p in (f.get("ct_line", ""), f"ST{f['ct_station']}" if "ct_station" in f else "") if p)
    title = " | ".join(p for p in (who, f.get("ct_model", UNKNOWN)) if p)
    tags = {"title": title, "comment": json.dumps(f, ensure_ascii=False, separators=(",", ":"))}
    tags.update(f)
    return tags


def ffmpeg_args(tags: dict) -> list:
    """['-metadata', 'k=v', ...] untuk disisipkan SEBELUM nama file output."""
    out = []
    for k, v in tags.items():
        if "=" in k or not v:
            continue
        out += ["-metadata", f"{k}={v}"]
    return out


def read_tags(path, ffprobe: str = "ffprobe") -> dict:
    """Baca tag format sebuah file video lewat ffprobe ({} bila gagal)."""
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=15)
        return json.loads(r.stdout or "{}").get("format", {}).get("tags", {}) or {}
    except Exception:
        return {}
