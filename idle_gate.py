# idle_gate.py
"""Definisi IDLE untuk deteksi model by warna. Modul murni (tanpa Tk).

Area setpoint HANYA dibaca saat state = IDLE (tanpa siklus aktif dan Logic Editor tertutup).
RUNNING / TRANSIT / COMPLETE / DISCARD / CAMERA_OFFLINE = TIDAK idle, apa pun alasannya.

COMPLETE hanya ditahan beberapa detik (hold). Setelah itu state harus kembali ke IDLE (settle_state);
tanpa itu state menggantung di COMPLETE sampai siklus berikutnya dan pembacaan model tak pernah jalan
di antara siklus.
"""


def is_idle(state: str, cycle_active: bool, editor_open: bool, now: float = 0.0, hold_until: float = 0.0) -> bool:
    """now / hold_until dipertahankan agar tanda tangan lama tetap kompatibel; tidak dipakai."""
    return state == "IDLE" and not cycle_active and not editor_open


def settle_state(state: str, cycle_active: bool, now: float, hold_until: float):
    """State baru setelah masa tahan COMPLETE berakhir: 'IDLE'; None = biarkan apa adanya."""
    if state == "COMPLETE" and not cycle_active and now >= hold_until:
        return "IDLE"
    return None
