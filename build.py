"""Gera dist/EasyDownloader.exe. Uso: .venv\\Scripts\\python.exe build.py"""

import compileall
import importlib.util
import py_compile
import shutil
from pathlib import Path

import deno
import PyInstaller.__main__
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
STAGE = ROOT / "build" / "stage"


def main() -> None:
    shutil.rmtree(STAGE, ignore_errors=True)
    (STAGE / "bin").mkdir(parents=True)

    # O yt-dlp vai como pasta comum, e não dentro do pacote, para poder ser trocado por um mais novo.
    for name in ("yt_dlp", "yt_dlp_ejs"):
        source = Path(importlib.util.find_spec(name).origin).parent
        shutil.copytree(source, STAGE / "ytdlp" / name, ignore=shutil.ignore_patterns("__pycache__"))
    compileall.compile_dir(
        STAGE / "ytdlp", quiet=1, workers=0, stripdir=str(STAGE),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    shutil.copy2(deno.find_deno_bin(), STAGE / "bin" / "deno.exe")

    icon = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(icon)
    for i, color in enumerate(("#2743d2", "#f2557e", "#ff7a1a", "#ffc52e")):
        draw.rectangle((0, i * 64, 255, i * 64 + 63), fill=color)
    icon.save(STAGE / "icon.ico", sizes=[(s, s) for s in (16, 32, 48, 256)])

    PyInstaller.__main__.run(["--noconfirm", "--log-level=WARN", "--distpath", str(ROOT / "dist"),
                              "--workpath", str(ROOT / "build" / "work"), str(ROOT / "EasyDownloader.spec")])
    exe = ROOT / "dist" / "EasyDownloader.exe"
    print(f"{exe}  {exe.stat().st_size / 2**20:.0f} MB")


# A compilação usa vários processos, que importam este arquivo de novo.
if __name__ == "__main__":
    main()
