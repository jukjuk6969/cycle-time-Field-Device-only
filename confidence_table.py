# confidence_table.py
"""Tabel confidence untuk debug deteksi model by warna. Modul murni (tanpa Tk): hanya menyusun data tabel.

Baris  : satu per model (urut skor tertinggi), + baris "bobot" (bobot tiap setpoint).
Kolom  : model | skor | satu kolom per setpoint (porsi piksel cocok, 0-100%) | status
Skor   : rata-rata berbobot dari kolom setpoint. Menang bila skor >= ambang DAN unggul >= margin dari peringkat 2.
"""

REASON = {
    "ok": "OK -> menjadi kandidat",
    "low": "skor di bawah ambang -> N/A",
    "ambiguous": "selisih dengan peringkat 2 terlalu kecil -> N/A",
    "none": "tidak ada data",
}


def short_id(i: str) -> str:
    return i.replace("setpoint_", "sp")


def build_table(ids, live, decision, weights, current, candidate, min_score, margin,
                progress, dwell, idle, has_profiles):
    """Return (cols, rows, head).
    rows = [(values_tuple, tag)], tag in {"", "win", "low", "w"}; head = teks ringkasan (3 baris)."""
    ids = list(ids)
    cols = ["model", "skor"] + [short_id(i) for i in ids] + ["status"]
    if not has_profiles:
        return cols, [], "Belum ada profil warna: ambil warna part di tiap model, atau cek peringatan di log."
    if not live:
        return cols, [], "Belum ada data: menunggu mode IDLE dan frame."

    rows = []
    if weights:
        rows.append((("bobot", "") + tuple(f"{weights.get(i, 1.0):.2f}" for i in ids) + ("",), "w"))
    ranked = sorted(live.items(), key=lambda kv: (-kv[1].score, kv[0]))
    best = decision.best if decision else None
    for m, s in ranked:
        cells = tuple("—" if i in s.missing else f"{s.per_roi.get(i, 0.0) * 100:.0f}%" for i in ids)
        if m == current:
            st = "✓ aktif"
        elif m == candidate:
            st = "… kandidat"
        elif m == best:
            st = "menang"
        elif s.score < min_score:
            st = "< ambang"
        else:
            st = "—"
        tag = "win" if m == best else ("low" if s.score < min_score else "")
        rows.append(((m, f"{s.score * 100:.0f}%") + cells + (st,), tag))

    top_name, top = ranked[0][0], ranked[0][1].score
    if decision is not None:
        second = decision.runner_up
        reason = REASON.get(decision.reason, decision.reason)
    else:
        second = ranked[1][1].score if len(ranked) > 1 else 0.0
        reason = REASON["none"]
    lines = []
    if not idle:
        lines.append("⏸ Dijeda (siklus berjalan / editor terbuka) - nilai terakhir")
    lines.append(f"Terbaik: {top_name} {top * 100:.0f}% | peringkat 2: {second * 100:.0f}% | "
                 f"selisih {(top - second) * 100:.0f}% (min {margin * 100:.0f}%)")
    lines.append(f"Ambang {min_score * 100:.0f}% | hasil: {reason}")
    lines.append(f"Dwell {progress:.0f}/{dwell:.0f}s | aktif: {current or '-'} | kandidat: {candidate or '-'}")
    return cols, rows, "\n".join(lines)
