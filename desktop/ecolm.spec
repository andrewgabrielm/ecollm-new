# PyInstaller spec for the ecolm desktop app (one-folder build).
# Build with:  desktop\build.cmd   (needs the root .venv with the "desktop" extra)
# Output:      dist\ecolm\ecolm.exe
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "frontend" / "dist"), "frontend_dist"),
    (str(ROOT / "backend" / "config"), "backend/config"),
]
binaries = []
hiddenimports = ["webview.platforms.edgechromium", "backend.storage.migrations"]

# Packages with data files / dynamic imports that PyInstaller cannot see.
# The spaCy model ships inside the app: the privacy rules forbid fetching
# analyzer assets at request time.
for package in ("spacy", "thinc", "en_core_web_sm", "presidio_analyzer", "lightgbm", "webview"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden
datas += collect_data_files("tldextract")  # bundled public-suffix snapshot

a = Analysis(
    [str(ROOT / "desktop" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "mypy", "ruff", "respx", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ecolm",
    console=False,
    icon=str(ROOT / "desktop" / "ecolm.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, name="ecolm")
