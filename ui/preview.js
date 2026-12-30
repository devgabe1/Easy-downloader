// Prévia do vídeo para escolher o trecho. Os campos "De" e "até" guardam a escolha;
// a linha do tempo e os botões só escrevem neles.
const panel = $("clip-panel"), player = $("player"), video = $("preview-video"), audio = $("preview-audio");
const startField = $("clip-start"), endField = $("clip-end");
const startRange = $("range-start"), endRange = $("range-end"), track = $("track");
const TYPING_MS = 600;
const MAX_DRIFT_S = 0.25;
const MIN_CLIP_S = 0.5;
const DRAG_SEEK_MS = 150;

let media = null; // o elemento que manda no tempo: o vídeo ou, sem ele, o áudio
let companion = null; // o áudio, quando o site o entrega separado do vídeo
let length = 0;
let from = 0, to = 0; // trecho com a precisão da alça; os campos mostram décimos
let slide = null, slideStart = 0; // animação do risco e o tempo do vídeo em que ela começou
let seekTimer = null;
let loadedLink = "";
let previewId = "";
let prepared = { link: "", answer: null };
let request = 0;
let stopAt = null; // onde parar ao tocar só o trecho
let nextSeek = null;
let typing;

const tell = (text) => { $("preview-status").textContent = text; };

function clock(seconds) {
  const total = Math.floor(seconds), pad = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(total / 3600), minutes = Math.floor(total / 60) % 60;
  return hours ? `${hours}:${pad(minutes)}:${pad(total % 60)}` : `${minutes}:${pad(total % 60)}`;
}

// Como clock(), mas com o décimo de segundo quando ele não é zero: "1:30,5".
function preciseClock(seconds) {
  const tenths = Math.round(seconds * 10);
  return clock(Math.floor(tenths / 10)) + (tenths % 10 ? `,${tenths % 10}` : "");
}

function readFields() {
  from = Math.min(parseTime(startField.value) || 0, Math.max(length - MIN_CLIP_S, 0));
  to = Math.min(parseTime(endField.value) || length, length);
  render();
}

function choose(start, end) {
  from = start;
  to = end;
  startField.value = start >= 0.05 ? preciseClock(start) : "";
  endField.value = end < length - 0.05 ? preciseClock(end) : "";
  for (const field of [startField, endField]) field.removeAttribute("aria-invalid");
  render();
}

function render() {
  if (!media) return;
  startRange.value = from;
  endRange.value = to;
  startRange.setAttribute("aria-valuetext", preciseClock(from));
  endRange.setAttribute("aria-valuetext", preciseClock(to));
  // Com as duas alças juntas no fim, a do início precisa ficar por cima para poder voltar.
  startRange.style.zIndex = from > length / 2 ? 1 : 0;
  $("handle-start").style.transform = `translateX(${(from / length) * 100}%)`;
  $("handle-end").style.transform = `translateX(${(to / length) * 100}%)`;
  $("chosen").style.transform = `translateX(${(from / length) * 100}%) scaleX(${(to - from) / length})`;
  renderTime();
}

const position = () => nextSeek ?? media.currentTime;

function renderClock() {
  const text = `${clock(position())} de ${clock(length)}`;
  if ($("clock").textContent !== text) $("clock").textContent = text;
}

// Parado, o risco fica onde o vídeo está.
function renderTime() {
  slide?.cancel();
  slide = null;
  $("playhead").style.transform = `translateX(${Math.min(position() / length, 1) * 100}%)`;
  renderClock();
}

// Tocando, o risco é uma animação que a placa de vídeo leva sozinha, sem depender do ritmo do vídeo.
function startSlide() {
  renderTime();
  slideStart = media.currentTime;
  const width = track.clientWidth, left = Math.max(length - slideStart, 0.01);
  slide = $("playhead").animate(
    [{ transform: `translateX(${(slideStart / length) * width}px)` }, { transform: `translateX(${width}px)` }],
    { duration: left * 1000, fill: "forwards" },
  );
}

const flowing = () => !media.paused && !media.seeking && nextSeek === null
  && media.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA;

// Pequenas diferenças são corrigidas mudando a velocidade do risco, e não com um salto.
function syncSlide() {
  if (!media) return;
  if (!flowing()) return renderTime();
  if (!slide) return startSlide();
  const drift = media.currentTime - slideStart - slide.currentTime / 1000;
  if (Math.abs(drift) > MAX_DRIFT_S) startSlide();
  else slide.updatePlaybackRate(Math.abs(drift) > 0.02 ? 1 + drift : 1);
}

function flushSeek() {
  clearTimeout(seekTimer);
  seekTimer = null;
  if (!media || nextSeek === null || media.seeking) return;
  media.currentTime = nextSeek;
  nextSeek = null;
}

// Mudar o vídeo de posição é caro: ao arrastar, ele acompanha de tempos em tempos, e as alças não esperam.
function seek(seconds, wait = 0) {
  nextSeek = Math.min(Math.max(seconds, 0), Math.max(length - 0.05, 0));
  renderTime();
  if (wait) seekTimer ??= setTimeout(flushSeek, wait);
  else flushSeek();
}

function pause() {
  stopAt = null;
  media?.pause();
}

async function play(until = null) {
  stopAt = until;
  try {
    await media.play();
  } catch (error) {
    if (error.name !== "AbortError") failed();
  }
}

function tick() {
  if (!media || media.paused) return;
  if (stopAt !== null && !media.seeking && nextSeek === null && media.currentTime >= stopAt) {
    const end = stopAt;
    pause();
    seek(end);
  }
  if (companion && !media.seeking && Math.abs(companion.currentTime - media.currentTime) > MAX_DRIFT_S) {
    companion.currentTime = media.currentTime;
  }
  renderClock();
  requestAnimationFrame(tick);
}

function showPlaying(playing) {
  $("play").classList.toggle("playing", playing);
  $("play").setAttribute("aria-label", playing ? "Pausar" : "Tocar");
}

function showFormat() {
  const wantsVideo = new FormData(form).get("format") === "mp4";
  video.hidden = !wantsVideo || media !== video;
  $("play-clip").textContent = wantsVideo ? "Ver só o trecho" : "Ouvir só o trecho";
}

function unload() {
  request++;
  pause();
  slide?.cancel();
  clearTimeout(seekTimer);
  media = companion = nextSeek = slide = seekTimer = null;
  loadedLink = previewId = "";
  player.hidden = true;
  for (const element of [video, audio]) {
    element.removeAttribute("src");
    element.load();
  }
}

function failed(reason = "O site não deixou carregar a prévia.") {
  unload();
  forget();
  tell(`${reason} Você ainda pode escrever os tempos abaixo.`);
}

// Se nem a consulta deu certo, escrever os tempos não adianta: o download faria a mesma consulta.
function unavailable(error) {
  unload();
  const refused = error instanceof ApiError && error.status === 502;
  tell(refused ? `${error.message} Por enquanto, o download deste vídeo também não funciona.` : error.message);
}

function metadata(element) {
  return new Promise((resolve, reject) => {
    element.addEventListener("loadedmetadata", resolve, { once: true });
    element.addEventListener("error", () => reject(new Error("O site não deixou carregar a prévia.")), { once: true });
  });
}

function askPreview(link, session) {
  return api("/api/previews", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: link, ...session }),
  });
}

// A consulta começa ao colar o link, mesmo sem recorte: a prévia ou o download a reaproveitam.
function prepare(link) {
  if (prepared.link !== link) {
    const mine = prepared = { link, answer: askPreview(link, {}) };
    mine.answer.catch(() => { if (prepared === mine) forget(); });
  }
  return prepared.answer;
}

function forget() {
  prepared = { link: "", answer: null };
}

// Baixar logo depois de colar espera a consulta em andamento, em vez de fazer outra igual.
async function preparing(link) {
  if (prepared.link === link) await prepared.answer.catch(() => {});
}

async function loadPreview() {
  if (!$("clip").checked) return;
  const link = input.value.trim();
  if (link && link === loadedLink) return;
  // Os tempos escolhidos na prévia de um vídeo não servem para outro.
  if (media) startField.value = endField.value = "";
  unload();
  if (!link) return tell("Cole o link para ver a prévia.");
  loadedLink = link;
  const mine = request;
  tell("Carregando a prévia…");
  let preview;
  try {
    preview = await withSession((session) => session.only_session ? askPreview(link, session) : prepare(link));
  } catch (error) {
    if (mine === request) unavailable(error);
    return;
  }
  if (mine !== request) return;
  previewId = preview.id;
  if (!preview.tracks.length) return failed("Este vídeo não tem uma versão que toque aqui.");
  try {
    const hasVideo = preview.tracks.includes("video"), hasAudio = preview.tracks.includes("audio");
    const main = hasVideo ? video : audio;
    const ready = metadata(main);
    if (hasVideo) video.src = `${window.API_BASE}/api/previews/${preview.id}/video`;
    if (hasAudio) audio.src = `${window.API_BASE}/api/previews/${preview.id}/audio`;
    await ready;
    if (mine !== request) return;
    media = main;
    companion = hasVideo && hasAudio ? audio : null;
    length = Number.isFinite(media.duration) ? media.duration : preview.duration || 0;
    startRange.max = endRange.max = length;
    tell("");
    showFormat();
    player.hidden = false;
    readFields();
    renderTime();
  } catch (error) {
    if (mine === request) failed(error.message);
  }
}

for (const element of [video, audio]) {
  element.addEventListener("play", () => {
    if (element !== media) return;
    showPlaying(true);
    if (companion) {
      companion.currentTime = media.currentTime;
      companion.play().catch(() => {});
    }
    requestAnimationFrame(tick);
  });
  element.addEventListener("pause", () => {
    if (element === companion) return;
    showPlaying(false);
    if (media) renderTime();
    companion?.pause();
  });
  for (const change of ["playing", "waiting", "timeupdate"]) {
    element.addEventListener(change, () => { if (element === media) syncSlide(); });
  }
  element.addEventListener("waiting", () => { if (element === media) companion?.pause(); });
  element.addEventListener("playing", () => { if (element === media) companion?.play().catch(() => {}); });
  element.addEventListener("seeked", () => {
    if (element !== media) return;
    if (nextSeek !== null) seekTimer ??= setTimeout(flushSeek, DRAG_SEEK_MS);
    syncSlide();
  });
  element.addEventListener("error", () => { if (element === media) failed(); });
}

const toggle = () => (media.paused ? play() : pause());
$("play").addEventListener("click", toggle);
video.addEventListener("click", toggle);
$("play-clip").addEventListener("click", () => {
  seek(from);
  play(to);
});

function moveStart(seconds) {
  pause();
  choose(Math.max(Math.min(seconds, to - MIN_CLIP_S), 0), to);
  seek(from, DRAG_SEEK_MS);
}
function moveEnd(seconds) {
  pause();
  choose(from, Math.min(Math.max(seconds, from + MIN_CLIP_S), length));
  seek(to, DRAG_SEEK_MS);
}
startRange.addEventListener("input", () => moveStart(Number(startRange.value)));
endRange.addEventListener("input", () => moveEnd(Number(endRange.value)));

// Sem isto, cada seta andaria 1% do vídeo.
const ARROWS = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 };
for (const range of [startRange, endRange]) {
  range.addEventListener("change", flushSeek);
  range.addEventListener("keydown", (event) => {
    const step = ARROWS[event.key];
    if (!step) return;
    event.preventDefault();
    if (range === startRange) moveStart(from + step);
    else moveEnd(to + step);
  });
}

// Só o som da prévia: o arquivo baixado não passa por aqui.
function setVolume(volume, muted) {
  for (const element of [video, audio]) {
    element.volume = volume;
    element.muted = muted;
  }
  const heard = muted ? 0 : volume;
  $("volume").value = heard;
  $("mute").classList.toggle("muted", heard === 0);
  $("mute").classList.toggle("low", heard > 0 && heard < 0.5);
  $("mute").setAttribute("aria-label", heard === 0 ? "Ligar o som da prévia" : "Silenciar a prévia");
}
$("volume").addEventListener("input", () => {
  const volume = Number($("volume").value);
  // No zero, guarda o volume anterior para o ícone poder voltar a ele.
  if (volume === 0) setVolume(video.volume, true);
  else setVolume(volume, false);
});
$("mute").addEventListener("click", () => setVolume(Math.max(video.volume, 0.1), !video.muted));

$("timeline").addEventListener("pointerdown", (event) => {
  if (event.target !== $("timeline")) return;
  const move = ({ clientX }) => {
    const box = track.getBoundingClientRect();
    stopAt = null;
    seek(((clientX - box.left) / box.width) * length, DRAG_SEEK_MS);
  };
  move(event);
  $("timeline").setPointerCapture(event.pointerId);
  $("timeline").addEventListener("pointermove", move);
  $("timeline").addEventListener("lostpointercapture", () => {
    $("timeline").removeEventListener("pointermove", move);
  }, { once: true });
});

for (const field of [startField, endField]) field.addEventListener("input", () => { if (media) readFields(); });
for (const option of form.elements.format) option.addEventListener("change", showFormat);
input.addEventListener("input", ({ inputType }) => {
  clearTimeout(typing);
  const link = input.value.trim();
  if (link !== prepared.link) forget();
  // Um link colado já está inteiro: não há o que esperar.
  const pasted = inputType === "insertFromPaste";
  if (pasted && !$("clip").checked && /^https?:\/\/\S+$/.test(link)) prepare(link).catch(() => {});
  typing = setTimeout(loadPreview, pasted ? 0 : TYPING_MS);
});
form.addEventListener("submit", pause);
document.addEventListener("previewsclosed", ({ detail }) => {
  if (detail.length) forget();
  if (previewId && detail.includes(previewId)) failed("A prévia foi encerrada porque usava os cookies do navegador.");
});
$("clip").addEventListener("change", () => {
  panel.hidden = !$("clip").checked;
  if (panel.hidden) pause();
  else loadPreview();
});

// A animação do risco usa a largura da linha em pixels.
new ResizeObserver(() => { if (media && slide) startSlide(); }).observe(track);
