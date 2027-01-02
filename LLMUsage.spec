# -*- mode: python ; coding: utf-8 -*-
"""Windows 단일 실행 파일(dist/LLMUsage.exe) PyInstaller 빌드 스펙.

주의: Windows 버전은 Pillow TrueType 폰트 렌더링에 PIL._imagingft가 필수이고
플라이아웃/설정 창에 tkinter가 필수이므로 이 두 모듈을 절대 excludes에 넣지 않는다.
"""

a = Analysis(
    ['taskbar.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('sparkle_source.png', '.'),
        ('gemini_source.png', '.'),
        ('openai_source.png', '.'),
        ('combined_icon.ico', '.'),
    ],
    hiddenimports=[
        'PIL._imagingft',
        'tkinter',
        'tkinter.ttk',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PIL._webp',
        'PIL._avif',
        'PIL._imagingcms',
        'PIL._imagingmath',
        'PIL._imagingmorph',
        'PIL.ImageQt',
        'pystray',
        'unittest',
        'pydoc',
    ],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='LLMUsage',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='combined_icon.ico',
)
