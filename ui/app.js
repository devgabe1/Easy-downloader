const $ = (id) => document.getElementById(id);
const form = $("form"), input = $("url"), submit = $("submit");
const message = $("message"), title = $("title"), save = $("save"), tape = $("tape");
const POLL_MS = 700;
const MAX_POLL_FAILURES = 5;

const STATUS_TEXT = {
  queued: () => "Na fila…",
  downloading: (job) => (job.title ? `Baixando… ${job.progress}%` : "Procurando o vídeo…"),
  converting: () => "Preparando o arquivo…",
};

class ApiError extends Error {}

async function api(path, options) {
  let response;
  try {
    response = await fetch(window.API_BASE + path, options);
  } catch {
    throw new Error("Sem conexão com o servidor. Confira se ele está ligado e tente de novo.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(typeof body.detail === "string" ? body.detail : "O servidor não aceitou o pedido. Confira o link.");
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
    if (job.status === "error") throw new Error(job.error);
    setProgress(job.progress);
    if (job.status === "done") return;
    say(STATUS_TEXT[job.status](job));
  }
}

async function deliver(id) {
  const desktop = window.pywebview?.api;
  if (desktop) {
    const result = await desktop.save(id);
    if (!result.ok) throw new Error("Não foi possível salvar na pasta Downloads. Confira se há espaço no disco.");
    title.textContent = result.name;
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
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = input.value.trim();
  title.textContent = "";
  save.hidden = true;
  input.removeAttribute("aria-invalid");
  if (!url) {
    resetTape();
    input.setAttribute("aria-invalid", "true");
    say("Cole o link de um vídeo para baixar.", true);
    input.focus();
    return;
  }

  submit.disabled = true;
  setProgress(0);
  say("Procurando o vídeo…");
  try {
    const job = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, format: new FormData(form).get("format") }),
    });
    await waitForJob(job.id);
    await deliver(job.id);
    say("Pronto. O arquivo está na sua pasta de downloads.");
  } catch (error) {
    resetTape();
    input.setAttribute("aria-invalid", "true");
    say(error.message, true);
  } finally {
    submit.disabled = false;
  }
});

resetTape();
