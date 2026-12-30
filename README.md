# Easy Downloader

Site sem anúncios para baixar vídeos do YouTube, Shorts, TikTok e Instagram Reels em MP4 ou MP3.
Use só com vídeos seus ou que você tem permissão para baixar.

## Usar

Baixe em https://devgabe1.github.io/Easy-downloader/ e abra `EasyDownloader.exe`. Não precisa instalar nada; funciona no Windows 10 e 11 (64 bits).
Os arquivos vão para a pasta Downloads; em "Trocar pasta", dá para escolher outra, e o programa lembra dela. Ao abrir, o programa procura uma versão nova do yt-dlp,
que é o que resolve a maioria das falhas. O registro de erros fica em `%LOCALAPPDATA%\EasyDownloader\log.txt`.

Para baixar só uma parte do vídeo ou do áudio, marque "Baixar só um trecho". A prévia toca o vídeo (ou só o som, no MP3)
direto do site, em qualidade baixa: arraste as alças ou escreva os tempos (`1:30`, `1:30,5`, `1:02:03`).
O volume da prévia não muda o do arquivo.
Se a prévia não carregar, os tempos escritos funcionam do mesmo jeito. Só o trecho é baixado, não o vídeo inteiro. No MP4, ele é recodificado para o corte cair no segundo exato.

Para rodar pelo código, com Python 3.11+, abra `iniciar.bat` e acesse http://localhost:8000.

## Gerar o .exe

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-build.txt
```

```powershell
.venv\Scripts\python.exe build.py
```

O programa sai em `dist/EasyDownloader.exe`.

## Estrutura

- `ui/`: a tela do programa (HTML/CSS/JS puro)
- `docs/`: a página de download, publicada no GitHub Pages
- `api/main.py`: a API (FastAPI + yt-dlp + ffmpeg)
- `desktop/`: a janela do programa e a atualização do yt-dlp
- `tests/`: testes, sem acesso à internet

Não funciona com vídeos privados, stories, fotos ou o que exige login. O Instagram é o mais instável.
De um post do Instagram com vários vídeos, baixa só o primeiro.

Limites: vídeos ou trechos de até 2 horas (o vídeo de onde sai o trecho pode ser maior), 2 downloads simultâneos, arquivos apagados após 30 minutos.
O MP4 prioriza H.264, que toca em qualquer aparelho e no YouTube vai até 1080p.

## Testar

```powershell
.venv\Scripts\python.exe -m pytest
```

## Publicar uma versão

Enviar uma tag `v*` (por exemplo, `v1.0.1`) faz o GitHub testar, gerar o `.exe` e publicá-lo em Releases.
A página de download aponta sempre para a versão mais recente.

## Componentes de terceiros

O `.exe` inclui [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense), [FFmpeg](https://ffmpeg.org) (GPL),
[Mutagen](https://github.com/quodlibet/mutagen) (GPL), [Deno](https://github.com/denoland/deno) (MIT) e
outras bibliotecas de código aberto listadas em `requirements.txt`, cada uma com sua licença.
