import sys
from importlib.util import find_spec

SKIP = {"antigravity", "this", "idlelib", "turtle", "turtledemo", "tkinter", "ensurepip", "venv", "pydoc_data"}
# Um yt-dlp mais novo pode usar módulos do Python que o atual não usa.
stdlib = [m for m in sys.stdlib_module_names if not m.startswith("_") and m not in SKIP and find_spec(m)]


def is_ytdlp(name):
    return name.replace("\\", "/").split("/")[0].split(".")[0] in {"yt_dlp", "yt_dlp_ejs"}


a = Analysis(
    ["desktop/app.py"],
    pathex=["."],
    datas=[("ui", "ui"), ("build/stage/ytdlp", "ytdlp")],
    binaries=[("build/stage/bin/deno.exe", "bin")],
    hiddenimports=["api.main", "yt_dlp", "yt_dlp_ejs", *stdlib],
    excludes=["tkinter", "pytest", "PIL", "numpy"],
)
# Estes ficam só na pasta "ytdlp"; ver desktop/updater.py.
a.pure = [x for x in a.pure if not is_ytdlp(x[0])]
a.datas = [x for x in a.datas if not is_ytdlp(x[0])]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="EasyDownloader", console=False, upx=False,
          icon="build/stage/icon.ico")
