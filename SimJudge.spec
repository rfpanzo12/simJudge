# Especificação do PyInstaller. Use gerar_exe.bat (Windows) para montar dist\SimJudge\SimJudge.exe
# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules, copy_metadata

datas = [
    ("simjudge/recursos", "simjudge/recursos"),
    ("simjudge/web", "simjudge/web"),
]
for pacote in ("langgraph", "langchain-core", "langgraph-checkpoint", "pydantic", "duckdb", "sqlglot"):
    try:
        datas += copy_metadata(pacote)
    except Exception:
        pass

hiddenimports = (
    collect_submodules("simjudge")
    + collect_submodules("langgraph")
    + collect_submodules("sqlglot.dialects")
    + ["pyreaddbc", "dbfread"]
)

a = Analysis(
    ["SimJudge.py"],
    pathex=["."],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "matplotlib", "numpy", "pandas", "IPython", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SimJudge",
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SimJudge", upx=False)
