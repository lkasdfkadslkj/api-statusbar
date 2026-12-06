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
    # macOS 앱에서 쓰지 않는 Pillow 확장(글꼴 렌더링·webp·avif·색 관리 등)과 그 dylib 를 뺀다.
    # Pillow 는 이 모듈들이 없으면 해당 기능만 끈 채 정상 동작한다(ImportError 를 스스로 처리).
    excludes=[
        'PIL._imagingft', 'PIL._webp', 'PIL._avif', 'PIL._imagingcms',
        'PIL._imagingmath', 'PIL._imagingmorph', 'PIL._imagingtk',
        'PIL.ImageTk', 'PIL.ImageQt', 'tkinter',
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LLMUsage',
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
    name='LLMUsage',
)
app = BUNDLE(
    coll,
    name='LLMUsage.app',
    icon='combined_icon.icns',
    bundle_identifier='com.hanjaekyeong.claudeusage',
    info_plist={
        'LSUIElement': True,   # Dock 아이콘 숨김 - 메뉴바 트레이 아이콘만 표시
        'NSHighResolutionCapable': True,
        'CFBundleShortVersionString': '1.3.10',
        'CFBundleVersion': '1.3.10',
    },
)
