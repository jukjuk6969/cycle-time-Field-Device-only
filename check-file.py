import ast
import shutil
from pathlib import Path

ROOT = Path(__file__).parent
seen = set()


def local_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):          # termasuk import di dalam fungsi
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return {n for n in names if (ROOT / f"{n}.py").exists()}


def walk(name):
    if name in seen:
        return
    seen.add(name)
    for n in local_imports(ROOT / f"{name}.py"):
        walk(n)


walk("main")
for n in sorted(seen):
    print(f"{n}.py")

# ── Pindahkan .py yang TIDAK ada di rantai main.py ke folder "patch" ──
DRY_RUN = False                     # ganti ke False untuk benar-benar memindahkan
PATCH_DIR = ROOT / "patch"

keep = {f"{n}.py" for n in seen}    # output rantai main.py
keep.add(Path(__file__).name)       # program ini sendiri jangan dipindah

to_move = [p for p in sorted(ROOT.glob("*.py")) if p.name not in keep]

print()
print(f"Akan dipindah ke 'patch': {len(to_move)} file")
for p in to_move:
    print(f"  {p.name}")

if not DRY_RUN and to_move:
    PATCH_DIR.mkdir(exist_ok=True)
    for p in to_move:
        dst = PATCH_DIR / p.name
        i = 1
        while dst.exists():         # hindari menimpa file yang sudah ada
            dst = PATCH_DIR / f"{p.stem}_{i}{p.suffix}"
            i += 1
        shutil.move(str(p), str(dst))
    print("Selesai dipindahkan.")
elif DRY_RUN:
    print("DRY_RUN aktif: belum ada file yang dipindah.")