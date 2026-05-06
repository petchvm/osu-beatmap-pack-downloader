# PyInstaller spec — produces dist/osu-downloader.exe (Windows, one-file, GUI).
#
# Build: uv run pyinstaller osu-downloader.spec
# Output: dist/osu-downloader.exe (single file, double-click to launch).

# noinspection PyUnresolvedReferences
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

a = Analysis(
    ['pyinstaller_entry.py'],
    pathex=['src'],
    binaries=[],
    datas=[('assets/icon.ico', 'assets')],
    hiddenimports=(
        collect_submodules('pystray')
        + collect_submodules('PIL')
    ),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter.test', 'unittest', 'pydoc', 'doctest', 'pytest'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='osu-downloader',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,           # UPX trips Windows Defender SmartScreen for unsigned apps.
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,       # GUI app — no flashing console window.
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
)
