# -*- mode: python ; coding: utf-8 -*-

import sys
from pathlib import Path


REPO_ROOT = Path(SPECPATH).resolve().parents[2]
sys.path.insert(0, str(Path(SPECPATH).resolve().parent))
from runtime_resources import RUNTIME_EXCLUDES, runtime_datas  # noqa: E402  共用的打包清单

a = Analysis(
    [str(REPO_ROOT / 'src' / 'core' / 'run.py')],
    pathex=[str(REPO_ROOT)],
    binaries=[],
    datas=runtime_datas(REPO_ROOT),
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=RUNTIME_EXCLUDES,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='DigitMaid',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(REPO_ROOT / 'build' / 'macos' / 'DigitMaid.icns')],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='DigitMaid',
)
app = BUNDLE(
    coll,
    name='DigitMaid.app',
    icon=str(REPO_ROOT / 'build' / 'macos' / 'DigitMaid.icns'),
    bundle_identifier=None,
)
