# PyInstaller spec for SeizuCutter (Windows, onedir, no console).
# Run from the repository root: uv run --extra dev pyinstaller packaging\seizucutter.spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

# SPECPATH is the folder of this spec, all paths are based on it.
ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

# The user interface (HTML, CSS, JS, language files) lives in the package under seizucutter/ui/web.
datas = [(str(SRC / "seizucutter" / "ui" / "web"), "seizucutter/ui/web")]
datas += collect_data_files("webview")

a = Analysis(
    [str(Path(SPECPATH) / "launch.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="seizucutter",
    debug=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="seizucutter")
