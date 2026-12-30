// Prévia do vídeo para escolher o trecho. Os campos "De" e "até" guardam a escolha;
// a linha do tempo e os botões só escrevem neles.
const panel = $("clip-panel"), player = $("player"), video = $("preview-video"), audio = $("preview-audio");
const startField = $("clip-start"), endField = $("clip-end");
const startRange = $("range-start"), endRange = $("range-end"), track = $("track");
const TYPING_MS = 600;
const MAX_DRIFT_S = 0.25;

let media = null; // o elemento que manda no tempo: o vídeo ou, sem ele, o áudio
let companion = null; // o áudio, quando o site o entrega separado do vídeo
let length = 0;
let loadedLink = "";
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

const lastSecond = () => Math.max(Math.ceil(length), 1);

function chosen() {
  const start = parseTime(startField.value) || 0, end = parseTime(endField.value) || lastSecond();
  return { start: Math.min(start, lastSecond() - 1), end: Math.min(end, lastSecond()) };
}

function choose(start, end) {
  startField.value = start > 0 ? clock(start) : "";
  endField.value = end < lastSecond() ? clock(end) : "";
  for (const field of [startField, endField]) field.removeAttribute("aria-invalid");
  render();
}

function render() {
  if (!media) return;
  const { start, end } = chosen();
  startRange.value = start;
  endRange.value = end;
  startRange.setAttribute("aria-valuetext", clock(start));
  endRange.setAttribute("aria-valuetext", clock(end));
  // Com as duas alças juntas no fim, a do início precisa ficar por cima para poder voltar.
  startRange.style.zIndex = start > lastSecond() / 2 ? 1 : 0;
  track.style.setProperty("--from", start / lastSecond());
  track.style.setProperty("--to", end / lastSecond());
  renderTime();
}

function renderTime() {
  track.style.setProperty("--now", Math.min(media.currentTime / lastSecond(), 1));
  $("clock").textContent = `${clock(media.currentTime)} de ${clock(length)}`;
}

// Ao arrastar, só o último ponto interessa: não enfileira uma busca no site por pixel.
function seek(seconds) {
  const target = Math.min(Math.max(seconds, 0), Math.max(length - 0.05, 0));
  if (media.seeking) nextSeek = target;
  else media.currentTime = target;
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
  renderTime();
  requestAnimationFrame(tick);
}

function showFormat() {
  const wantsVideo = new FormData(form).get("format") === "mp4";
  video.hidden = !wantsVideo || media !== video;
  $("play-clip").textContent = wantsVideo ? "Ver só o trecho" : "Ouvir só o trecho";
}

function unload() {
  request++;
  pause();
  media = companion = nextSeek = null;
  loadedLink = "";
  player.hidden = true;
  for (const element of [video, audio]) {
    element.removeAttribute("src");
    element.load();
  }
}

function failed(reason = "O site não deixou carregar a prévia.") {
  unload();
  tell(`${reason} Você ainda pode escrever os tempos abaixo.`);
}

function metadata(element) {
  return new Promise((resolve, reject) => {
    element.addEventListener("loadedmetadata", resolve, { once: true });
    element.addEventListener("error", () => reject(new Error("O site não deixou carregar a prévia.")), { once: true });
  });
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
  try {
    const preview = await api("/api/previews", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: link }),
    });
    if (mine !== request) return;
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
    startRange.max = endRange.max = lastSecond();
    tell("");
    showFormat();
    player.hidden = false;
    render();
  } catch (error) {
    if (mine === request) failed(error.message);
  }
}

for (const element of [video, audio]) {
  element.addEventListener("play", () => {
    if (element !== media) return;
    $("play").textContent = "Pausar";
    if (companion) {
      companion.currentTime = media.currentTime;
      companion.play().catch(() => {});
    }
    tick();
  });
  element.addEventListener("pause", () => {
    if (element === companion) return;
    $("play").textContent = "Tocar";
    companion?.pause();
  });
  element.addEventListener("waiting", () => { if (element === media) companion?.pause(); });
  element.addEventListener("playing", () => { if (element === media) companion?.play().catch(() => {}); });
  element.addEventListener("seeked", () => {
    if (element !== media) return;
    if (nextSeek !== null) {
      const target = nextSeek;
      nextSeek = null;
      media.currentTime = target;
    }
    renderTime();
  });
  element.addEventListener("error", () => { if (element === media) failed(); });
}

const toggle = () => (media.paused ? play() : pause());
$("play").addEventListener("click", toggle);
video.addEventListener("click", toggle);
$("play-clip").addEventListener("click", () => {
  const { start, end } = chosen();
  seek(start);
  play(end);
});

startRange.addEventListener("input", () => {
  const { end } = chosen(), start = Math.min(Number(startRange.value), end - 1);
  pause();
  choose(start, end);
  seek(start);
});
endRange.addEventListener("input", () => {
  const { start } = chosen(), end = Math.max(Number(endRange.value), start + 1);
  pause();
  choose(start, end);
  seek(end);
});
$("start-here").addEventListener("click", () => {
  const start = Math.min(Math.floor(media.currentTime), lastSecond() - 1), { end } = chosen();
  choose(start, end > start ? end : lastSecond());
});
$("end-here").addEventListener("click", () => {
  const end = Math.max(Math.ceil(media.currentTime), 1), { start } = chosen();
  choose(start < end ? start : 0, end);
});

$("timeline").addEventListener("pointerdown", (event) => {
  if (event.target !== $("timeline")) return;
  const move = ({ clientX }) => {
    const box = track.getBoundingClientRect();
    stopAt = null;
    seek(((clientX - box.left) / box.width) * lastSecond());
  };
  move(event);
  $("timeline").setPointerCapture(event.pointerId);
  $("timeline").addEventListener("pointermove", move);
  $("timeline").addEventListener("lostpointercapture", () => {
    $("timeline").removeEventListener("pointermove", move);
  }, { once: true });
});

for (const field of [startField, endField]) field.addEventListener("input", render);
for (const option of form.elements.format) option.addEventListener("change", showFormat);
input.addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(loadPreview, TYPING_MS);
});
form.addEventListener("submit", pause);
$("clip").addEventListener("change", () => {
  panel.hidden = !$("clip").checked;
  if (panel.hidden) pause();
  else loadPreview();
});
