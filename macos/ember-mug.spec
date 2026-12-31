# -*- mode: python ; coding: utf-8 -*-

import plistlib
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

project_root = Path(SPECPATH).parent.parent
sys.path.insert(0, str(project_root))

from ember_mug import __version__

with (project_root / "macos" / "Info.plist").open("rb") as plist_file:
    info_plist = plistlib.load(plist_file)

info_plist.update(
    {
        "CFBundleName": "Ember Mug",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
    }
)

a = Analysis(
    [str(project_root / "macos" / "ember_mug_cli.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=[],
    hiddenimports=collect_submodules("bleak.backends.corebluetooth"),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ember-mug",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="ember-mug",
)
app = BUNDLE(
    coll,
    name="Ember Mug.app",
    icon=None,
    bundle_identifier="ca.sopelj.embermug",
    info_plist=info_plist,
)
