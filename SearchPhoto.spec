# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_dynamic_libs

_pyexpat_binaries = []
try:
    import pyexpat
    _pyexpat_binaries.append((pyexpat.__file__, "."))
except Exception:
    pass

for item in collect_dynamic_libs('pyexpat'):
    if item not in _pyexpat_binaries:
        _pyexpat_binaries.append(item)

a = Analysis(
    ['SearchPhoto.py'],
    pathex=[],
    binaries=_pyexpat_binaries,
    datas=[],
    hiddenimports=['pyexpat', 'xml.parsers.expat'],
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
    a.binaries,
    a.datas,
    [],
    name='SearchPhoto',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
