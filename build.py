"""Gera dist/EasyDownloader.exe. Uso: .venv\\Scripts\\python.exe build.py"""

import compileall
import hashlib
import importlib.util
import os
import py_compile
import re
import shutil
import zipfile
from pathlib import Path

import deno
import imageio_ffmpeg
import PyInstaller.__main__
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
STAGE = ROOT / "build" / "stage"


def pack(tools: Path) -> None:
    """Junta as ferramentas num zip, que desktop/bundle.py extrai só no primeiro uso."""
    target = STAGE / "ferramentas.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for path in sorted(p for p in tools.rglob("*") if p.is_file()):
            # Data fixa: com as mesmas ferramentas, o programa novo aproveita as já extraídas.
            item = zipfile.ZipInfo(path.relative_to(tools).as_posix())
            item.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(item, path.read_bytes(), compresslevel=9)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()[:16]
    (STAGE / "ferramentas.txt").write_text(digest, encoding="utf-8")


def write_version() -> None:
    """Só o .exe publicado sabe a própria versão; o gerado à mão não procura atualização."""
    version = os.environ.get("EASYDL_VERSION", "").removeprefix("v")
    if version and not re.fullmatch(r"\d+(\.\d+)*", version):
        raise SystemExit(f"EASYDL_VERSION inválida: {version}")
    (STAGE / "versao.txt").write_text(version, encoding="utf-8")


def main() -> None:
    shutil.rmtree(STAGE, ignore_errors=True)
    tools = STAGE / "ferramentas"

    # O yt-dlp vai como pasta comum, e não dentro do pacote, para poder ser trocado por um mais novo.
    for name in ("yt_dlp", "yt_dlp_ejs"):
        source = Path(importlib.util.find_spec(name).origin).parent
        shutil.copytree(source, tools / "ytdlp" / name, ignore=shutil.ignore_patterns("__pycache__"))
    compileall.compile_dir(
        tools / "ytdlp", quiet=1, workers=0, stripdir=str(tools),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    shutil.copy2(deno.find_deno_bin(), tools / "deno.exe")
    shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), tools / "ffmpeg.exe")
    pack(tools)
    write_version()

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
