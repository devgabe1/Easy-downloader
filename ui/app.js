const $ = (id) => document.getElementById(id);
const form = $("form"), input = $("url"), submit = $("submit");
const message = $("message"), title = $("title"), save = $("save"), tape = $("tape");
const POLL_MS = 250;
const MAX_POLL_FAILURES = 5;

const STATUS_TEXT = {
  queued: () => "Na fila…",
  downloading: (job) => (job.title ? `Baixando… ${job.progress}%` : "Procurando o vídeo…"),
  converting: () => "Preparando o arquivo…",
};

class ApiError extends Error {
  constructor(message, status, askBrowsers = []) {
    super(message);
    this.status = status;
    this.askBrowsers = askBrowsers;
  }
}

async function api(path, options) {
  let response;
  try {
    response = await fetch(window.API_BASE + path, options);
  } catch {
    throw new Error("Sem conexão com o servidor. Confira se ele está ligado e tente de novo.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(typeof body.detail === "string" ? body.detail : "O servidor não aceitou o pedido. Confira o link.", response.status, body.ask_browsers);
  }
  return body;
}

function setProgress(percent) {
  tape.classList.remove("idle");
  tape.style.setProperty("--progress", percent / 100);
  tape.setAttribute("aria-valuenow", percent);
}

function resetTape() {
  tape.classList.add("idle");
  tape.style.removeProperty("--progress");
  tape.setAttribute("aria-valuenow", 0);
}

function say(text, isError = false) {
  if (message.textContent !== text) message.textContent = text;
  message.classList.toggle("error", isError);
}

// Os cookies do navegador só são lidos depois de um "Permitir" aqui; quem confere é a API.
let answer = null; // a pergunta em aberto, se houver
let refused = false; // um "não" vale até fechar o programa

function showSession(allowed) {
  $("session").hidden = !allowed;
}

async function permitSession(allowed) {
  const saved = await api("/api/browser-session", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ allowed }),
  });
  showSession(saved.allowed);
  document.dispatchEvent(new CustomEvent("previewsclosed", { detail: saved.closed_previews }));
}

function askSession(browsers) {
  if (refused) return Promise.resolve(false);
  answer ??= new Promise((resolve) => {
    $("ask-browsers").textContent = browsers.join(", ");
    $("ask").returnValue = "";
    $("ask").addEventListener("close", () => {
      answer = null;
      refused = $("ask").returnValue !== "yes";
      resolve(!refused);
    }, { once: true });
    $("ask").showModal();
  });
  return answer;
}

// Faz o pedido; se só faltar a permissão, pergunta e continua de onde parou.
async function withSession(run) {
  try {
    return await run({});
  } catch (error) {
    if (!error.askBrowsers?.length || !(await askSession(error.askBrowsers))) throw error;
    await permitSession(true);
    return run({ only_session: true });
  }
}

$("session-undo").addEventListener("click", () => permitSession(false).catch((error) => say(error.message, true)));
api("/api/browser-session").then(({ allowed }) => showSession(allowed)).catch(() => {});

async function waitForJob(id) {
  let failures = 0;
  while (true) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    let job;
    try {
      job = await api(`/api/jobs/${id}`);
      failures = 0;
    } catch (error) {
      // Uma falha de rede passageira não deve cancelar o download.
      if (error instanceof ApiError || ++failures >= MAX_POLL_FAILURES) throw error;
      continue;
    }
    title.textContent = job.title;
    if (job.status === "error") throw new ApiError(job.error, 502, job.ask_browsers);
    setProgress(job.progress);
    if (job.status === "done") return;
    say(STATUS_TEXT[job.status](job));
  }
}

async function deliver(id) {
  let done = "Pronto. O arquivo está na sua pasta de downloads.";
  const desktop = window.pywebview?.api;
  if (desktop) {
    const result = await desktop.save(id);
    if (!result.ok) throw new Error("Não foi possível salvar o arquivo. Confira se há espaço no disco.");
    title.textContent = result.name;
    done = {
      downloads: "Pronto. O arquivo está na sua pasta Downloads.",
      chosen: `Pronto. O arquivo está na pasta “${result.folder.split(/[\\/]/).filter(Boolean).pop()}”.`,
      fallback: `A pasta ${result.folder} não estava disponível, então salvei em Downloads.`,
    }[result.place];
    save.textContent = "Abrir pasta";
    save.href = "#";
    save.onclick = (event) => {
      event.preventDefault();
      desktop.show(id);
    };
  } else {
    save.href = `${window.API_BASE}/api/jobs/${id}/file`;
    save.click();
  }
  save.hidden = false;
  return done;
}

function showFolder(folder) {
  $("folder-path").textContent = folder.default ? "Downloads" : folder.path;
  $("folder-path").title = folder.path;
  $("folder-reset").hidden = folder.default;
  $("folder").hidden = false;
  if (folder.error) say(folder.error, true);
}

// A escolha da pasta só existe no programa; no navegador, quem decide é o próprio navegador.
async function setupFolder() {
  const desktop = window.pywebview.api;
  $("folder-change").addEventListener("click", async () => showFolder(await desktop.choose_folder()));
  $("folder-reset").addEventListener("click", async () => {
    showFolder(await desktop.reset_folder());
    $("folder-change").focus();
  });
  showFolder(await desktop.folder());
}

// Só o programa se atualiza; nada é baixado antes de clicar em "Atualizar".
async function setupUpdate() {
  const desktop = window.pywebview.api;
  const version = await desktop.new_version();
  if (!version) return;
  const text = $("update-text"), actions = document.querySelector(".update-actions");
  text.textContent = `A versão ${version} do programa está disponível.`;
  $("update").hidden = false;
  $("update-later").addEventListener("click", () => { $("update").hidden = true; });
  $("update-now").addEventListener("click", async () => {
    actions.hidden = true;
    text.textContent = "Baixando a atualização…";
    const timer = setInterval(async () => {
      const { step, progress } = await desktop.update_state();
      if (!actions.hidden) return;
      if (step === "downloading") text.textContent = `Baixando a atualização… ${progress}%`;
      if (step === "waiting") text.textContent = "Atualização pronta. O programa reabre quando os downloads terminarem.";
    }, 400);
    let error;
    try {
      ({ error } = await desktop.install_update());
    } catch {
      error = "Não foi possível atualizar. O programa atual continua funcionando.";
    }
    clearInterval(timer);
    text.textContent = error || "Reabrindo o programa…";
    actions.hidden = !error;
  });
}

function setupDesktop() {
  setupFolder();
  setupUpdate().catch(() => {});
}
if (window.pywebview?.api?.folder) setupDesktop();
else window.addEventListener("pywebviewready", setupDesktop, { once: true });

// "90", "1:30", "1:30,5" ou "1:02:03" em segundos; null se estiver vazio e NaN se não for um tempo.
function parseTime(text) {
  const value = text.trim().replace(",", ".");
  if (!value) return null;
  if (!/^(\d{1,5}|\d{1,3}:[0-5]?\d|\d{1,2}:[0-5]?\d:[0-5]?\d)(\.\d+)?$/.test(value)) return NaN;
  return value.split(":").reduce((total, part) => total * 60 + Number(part), 0);
}

function readClip() {
  if (!$("clip").checked) return {};
  const start = parseTime($("clip-start").value) ?? 0, end = parseTime($("clip-end").value);
  const wrong = Number.isNaN(start) ? $("clip-start") : Number.isNaN(end) ? $("clip-end") : null;
  if (wrong) return { wrong, error: "Escreva o tempo em minutos e segundos, como 1:30." };
  if (end !== null && end <= start) {
    return { wrong: $("clip-end"), error: "O fim do trecho precisa vir depois do início." };
  }
  return { start, end };
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = input.value.trim();
  title.textContent = "";
  save.hidden = true;
  for (const field of [input, $("clip-start"), $("clip-end")]) field.removeAttribute("aria-invalid");
  if (!url) {
    resetTape();
    input.setAttribute("aria-invalid", "true");
    say("Cole o link de um vídeo para baixar.", true);
    input.focus();
    return;
  }

  const { wrong, error: clipError, ...clip } = readClip();
  if (wrong) {
    resetTape();
    wrong.setAttribute("aria-invalid", "true");
    say(clipError, true);
    wrong.focus();
    return;
  }

  submit.disabled = true;
  setProgress(0);
  say("Procurando o vídeo…");
  try {
    const format = new FormData(form).get("format");
    await preparing(url);
    const id = await withSession(async (session) => {
      const job = await api("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, format, ...clip, ...session }),
      });
      await waitForJob(job.id);
      return job.id;
    });
    say(await deliver(id));
  } catch (error) {
    resetTape();
    input.setAttribute("aria-invalid", "true");
    say(error.message, true);
  } finally {
    submit.disabled = false;
  }
});

resetTape();
