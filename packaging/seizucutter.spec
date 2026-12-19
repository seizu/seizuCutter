# PyInstaller spec for SeizuCutter (Windows, onedir, no console).
# Run from the repository root: uv run --extra dev pyinstaller packaging\seizucutter.spec
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

# SPECPATH is the folder of this spec, all paths are based on it.
ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

# The version lives only in seizucutter/__init__.py, read it as text to avoid importing the package.
VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', (SRC / "seizucutter" / "__init__.py").read_text()).group(1)
NUMS = tuple((list(map(int, re.findall(r"\d+", VERSION))) + [0, 0, 0, 0])[:4])

# Windows file properties (Explorer, Properties, Details).
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=NUMS, prodvers=NUMS),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "Seizu"),
            StringStruct("FileDescription", "SeizuCutter"),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", "seizucutter"),
            StringStruct("OriginalFilename", "seizucutter.exe"),
            StringStruct("ProductName", "SeizuCutter"),
            StringStruct("ProductVersion", VERSION),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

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
    # pywebview takes the window icon from the exe, so this also sets the icon of the app window.
    icon=str(Path(SPECPATH) / "seizucutter.ico"),
    version=version_info,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="seizucutter")
