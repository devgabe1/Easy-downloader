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

## Quando o YouTube bloqueia

O YouTube às vezes responde "confirme que você não é um robô" (`Sign in to confirm you're not a bot`), 403 ou 429
para o computador inteiro. Nesses casos o programa não desiste na primeira recusa:

- tenta clientes diferentes do YouTube, um por vez, cada um com sua própria configuração;
- se todos forem recusados, **pergunta na tela** se pode usar a sessão de um navegador instalado (Firefox, Chrome, Edge, Brave, Vivaldi ou Chromium).
  Sem o seu "Permitir", nenhum cookie do navegador é lido. A permissão fica guardada em `%LOCALAPPDATA%\EasyDownloader\permissoes.json`,
  e "Não permitir mais", na tela, a desfaz.
  O yt-dlp lê os cookies do perfil inteiro, só no seu computador, e envia a cada site apenas os dele.
  O Firefox é tentado primeiro. Chrome e Edge podem recusar a leitura dos cookies no Windows; nesse caso use o Firefox ou um `cookies.txt`.
- o mesmo vale para a prévia e para o download.

O programa guarda na memória o último método do YouTube que funcionou (prévia ou download).
Se foi a sessão do navegador, a próxima consulta ainda faz a primeira tentativa normal; se ela falhar,
vai direto para essa sessão, sem perguntar de novo — a permissão já está concedida.
Se o último método foi um cliente anônimo, a sequência normal de tentativas continua valendo.

Às vezes o YouTube responde só com imagens (storyboards), sem nenhum formato de áudio ou vídeo.
Nesse caso o programa tenta outros clientes e, se nenhum liberar o vídeo, avisa que o YouTube não
liberou as versões **agora** (pode ser um bloqueio temporário) — não diz que o vídeo não existe.
A prévia só mostra "Este vídeo não tem uma versão que toque aqui" quando o vídeo tem formatos de
verdade, mas nenhum que o navegador consiga tocar; aí o download pelos tempos escritos ainda funciona.

Para fornecer sua própria sessão, salve um arquivo `cookies.txt` (formato Netscape, exportado por extensão de navegador)
em `%LOCALAPPDATA%\EasyDownloader\cookies.txt` ou aponte o caminho na variável `EASYDL_COOKIES`. Ele é tentado antes dos clientes anônimos.
Para escolher o navegador, use `EASYDL_COOKIES_FROM_BROWSER="firefox"` ou `EASYDL_COOKIES_FROM_BROWSER="chrome:Profile 1"`.
Para não usar sessões de navegador, defina `EASYDL_NO_BROWSER_COOKIES=1`.

Se todas as tentativas falharem, o bloqueio é do IP naquele momento: espere alguns minutos e tente de novo.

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
- `desktop/`: a janela do programa, a atualização do yt-dlp e a do próprio `.exe`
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

O `.exe` publicado guarda o número da tag. Ao abrir, ele consulta a última versão no GitHub e, se houver uma mais nova,
pergunta se pode atualizar. Só com o clique ele baixa o arquivo, confere o SHA-256 publicado, troca o próprio `.exe` e reabre.
O `.exe` gerado à mão não tem número e não procura atualização; para testar, defina `EASYDL_VERSION` antes do `build.py`.

## Componentes de terceiros

O `.exe` inclui [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense), [FFmpeg](https://ffmpeg.org) (GPL),
[Mutagen](https://github.com/quodlibet/mutagen) (GPL), [Deno](https://github.com/denoland/deno) (MIT) e
outras bibliotecas de código aberto listadas em `requirements.txt`, cada uma com sua licença.
