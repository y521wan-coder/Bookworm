# -*- mode: python ; coding: utf-8 -*-


from pathlib import Path
import os
import site
import shutil

from PyInstaller.utils.hooks import collect_data_files, collect_submodules


def component_data(directory, destination):
    """Bundle component payloads without copying local runtime data."""
    excluded = {"logs", "settings", "user-config", ".appdata", "__pycache__"}
    return [
        (str(path), str(Path(destination) / path.relative_to(directory).parent))
        for path in directory.rglob("*")
        if path.is_file()
        and not excluded.intersection(part.lower() for part in path.relative_to(directory).parts)
        and path.suffix.lower() not in {".log", ".sqlite", ".sqlite3", ".db", ".key", ".pem"}
    ]


# Data files
PACKAGES_WITH_DATA = [
    "pyxpdf_data",
    "trafilatura",
    "justext",
    "tld",
    "docx",
    "pptx",
]
BOOKWORM_RESOURCES = collect_data_files(
    "bookworm",
    excludes=[
        "*.po",
        "*.md",
    ],
)
# alembic 
root = Path("../../")
COMPONENT_ROOT = Path(os.environ.get("BOOKWORM_COMPONENT_ROOT", str(root.resolve())))
# pyxpdff_data searches for a file named default.xpdf in the site-packages directory
# We need to also include this as a data file
# TODO: Find a way to move this operation under pyxpdf_data
DATA_FILES = [
    (f"{root / 'alembic/env.py'}", 'alembic'),
    (f"{root / 'alembic/versions/*'}", 'alembic/versions'),
    (f"{root / 'alembic.ini'}", '.'),
]
DATA_FILES += [
    (
        src,
        Path(dst).relative_to("bookworm"),
    )
    for src, dst in BOOKWORM_RESOURCES
]
NODE_BINARY = shutil.which("node")
VLC_DIR = root.resolve().parent / "Build_Tools" / "vlc-3.0.23"
if not (VLC_DIR / "libvlc.dll").is_file() or not (VLC_DIR / "plugins").is_dir():
    raise RuntimeError(f"Missing official libVLC engine: {VLC_DIR}")
DATA_FILES += [
    (str(VLC_DIR / "plugins"), "vlc/plugins"),
    (str(VLC_DIR / "COPYING.txt"), "vlc"),
    (str(VLC_DIR / "README.txt"), "vlc"),
]
VLC_BINARIES = [(str(VLC_DIR / name), "vlc") for name in ("libvlc.dll", "libvlccore.dll")]
WECHAT_PUBLISH = COMPONENT_ROOT / "wechat_reader" / "publish"
if not (WECHAT_PUBLISH / "WeChatMessageReaderAssistant.exe").is_file():
    raise RuntimeError(f"Missing bundled WeChat reader. Run scripts/build_wechat_reader.ps1 first: {WECHAT_PUBLISH}")
DATA_FILES += component_data(WECHAT_PUBLISH, "wechat_reader")
DOWNLOADER_PUBLISH = COMPONENT_ROOT / "download_converter" / "publish"
if not (DOWNLOADER_PUBLISH / "飞船下载转换工具.exe").is_file() or not (DOWNLOADER_PUBLISH / "feichuan-worker.exe").is_file():
    raise RuntimeError(f"Missing bundled downloader. Run scripts/build_download_converter.ps1 first: {DOWNLOADER_PUBLISH}")
DATA_FILES += component_data(DOWNLOADER_PUBLISH, "download_converter")
LANZOU_PUBLISH = COMPONENT_ROOT / "lanzou_cloud" / "publish"
if not (LANZOU_PUBLISH / "飞船蓝奏云.exe").is_file():
    raise RuntimeError(f"Missing bundled Lanzou client. Run scripts/build_lanzou_cloud.ps1 first: {LANZOU_PUBLISH}")
DATA_FILES += component_data(LANZOU_PUBLISH, "lanzou_cloud")
for pkg_name in PACKAGES_WITH_DATA:
    DATA_FILES += collect_data_files(pkg_name)

# Hidden imports
HIDDEN_SUBMODULES = [
    "babel",
    "cssselect",
    "odf",
    "trafilatura",
    "justext",
    "winrt",
]
HIDDEN_IMPORTS = [
    "alembic",
    "bookworm.platforms.win32.speech_engines.zdsr",
    "numpy",
    "cv2",
    "logging.config",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.globalization",
    "winrt.windows.graphics.imaging",
    "winrt.windows.media",
    "winrt.windows.media.ocr",
    "winrt.windows.media.speechsynthesis",
    "winrt.windows.storage.streams",
    "win32cred",
    "win32timezone",
    "bookworm.ai_search_gui",
    "bookworm.feedback_sounds_gui",
    "vlc",
    "soundcard",
]
for package_with_submodules in HIDDEN_SUBMODULES:
    HIDDEN_IMPORTS += collect_submodules(package_with_submodules)


block_cipher = None


a = Analysis(
    ["Bookworm.py"],
    pathex=[str(root.resolve())],
    binaries=([(NODE_BINARY, ".")] if NODE_BINARY else []) + VLC_BINARIES,
    datas=DATA_FILES,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "bookworm._private_zdsr_forum",
        "bookworm.otau",
        "bookworm.updater",
        "bookworm.platforms.linux.updater",
        "bookworm.platforms.win32.update_paths",
        "bookworm.platforms.win32.updater",
        "tkinter",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.dependencies,
    exclude_binaries=True,
    name="Bookworm",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version="assets\\version_info.txt",
    icon="assets\\bookworm.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Bookworm",
)
