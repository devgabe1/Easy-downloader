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
    datas=[("ui", "ui"), ("build/stage/ferramentas.txt", "."), ("build/stage/versao.txt", ".")],
    hiddenimports=["api.main", "yt_dlp", "yt_dlp_ejs", *stdlib],
    excludes=["tkinter", "pytest", "PIL", "numpy"],
)


def is_tool(name):
    return is_ytdlp(name) or name.replace("\\", "/").startswith("imageio_ffmpeg/binaries/ffmpeg")


# Estes vão no zip de ferramentas, extraído só no primeiro uso; ver desktop/bundle.py.
a.pure = [x for x in a.pure if not is_ytdlp(x[0])]
a.binaries = [x for x in a.binaries if not is_tool(x[0])]
a.datas = [x for x in a.datas if not is_tool(x[0])]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, name="EasyDownloader", console=False, upx=False,
          icon="build/stage/icon.ico", resources=["build/stage/ferramentas.zip,FERRAMENTAS,ZIP"])
