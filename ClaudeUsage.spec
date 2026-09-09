# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['tray.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('sparkle_source.png', '.'),
        ('gemini_source.png', '.'),
        ('openai_source.png', '.'),
    ],
    hiddenimports=[],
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
    name='ClaudeUsage',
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
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='ClaudeUsage',
)
app = BUNDLE(
    coll,
    name='ClaudeUsage.app',
    icon='icon_gemini_50_50_black_gemini_bg.icns',
    bundle_identifier='com.hanjaekyeong.claudeusage',
    info_plist={
        'LSUIElement': True,   # Dock 아이콘 숨김 - 메뉴바 트레이 아이콘만 표시
        'NSHighResolutionCapable': True,
        'CFBundleShortVersionString': '1.3.0',
        'CFBundleVersion': '1.3.0',
    },
)
