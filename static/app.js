// Memora frontend: plain JavaScript, no build step.
// Optional libraries (marked, DOMPurify, highlight.js, diff2html) load from a CDN;
// if any is missing, the UI falls back to plain text.

const $ = (id) => document.getElementById(id);
const chat = $("chat");
const statusEl = $("status");
const textEl = $("text");
const sendBtn = $("send");
let busy = false;

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function scrollDown() {
  chat.scrollTop = chat.scrollHeight;
}

function hideEmptyState() {
  const empty = $("empty");
  if (empty) empty.remove();
}

function renderMarkdown(text) {
  if (window.marked && window.DOMPurify) {
    return DOMPurify.sanitize(marked.parse(text || ""));
  }
  const div = el("div", null, text || "");
  return div.innerHTML.replace(/\n/g, "<br>");
}

function highlightAll(container) {
  if (!window.hljs) return;
  container.querySelectorAll("pre code").forEach((block) => hljs.highlightElement(block));
}

// ---------- Messages ----------

function addUserMessage(text) {
  hideEmptyState();
  const row = el("div", "msg user");
  row.append(el("div", "bubble", text));
  chat.append(row);
  scrollDown();
}

function addThinking() {
  const row = el("div", "msg bot");
  const bubble = el("div", "bubble thinking");
  bubble.innerHTML = '<span class="dot"></span><span class="dot"></span><span class="dot"></span>';
  row.append(bubble);
  chat.append(row);
  scrollDown();
  return row;
}

function addError(text) {
  const row = el("div", "msg bot");
  row.append(el("div", "bubble error", text));
  chat.append(row);
  scrollDown();
}

function addAnswer(data) {
  const row = el("div", "msg bot");
  const bubble = el("div", "bubble");

  const body = el("div", "answer");
  body.innerHTML = renderMarkdown(data.answer);
  highlightAll(body);
  bubble.append(body);

  if (data.sources && data.sources.length) {
    bubble.append(renderEvidence(data.sources));
  }

  bubble.append(el("div", "meta", `${data.elapsed}s`));
  row.append(bubble);
  chat.append(row);

  for (const proposal of data.proposals || []) {
    chat.append(renderProposal(proposal));
  }
  scrollDown();
}

// ---------- Evidence ----------

function renderEvidence(sources) {
  const box = el("details", "evidence");
  const count = sources.length;
  box.append(el("summary", null, `Evidence: ${count} source${count === 1 ? "" : "s"} from the code`));

  for (const source of sources) {
    const item = el("details", "source");
    const what = source.kind === "function" ? source.label : "File excerpt";
    const summary = el("summary");
    summary.append(el("span", "source-name", what), el("span", "source-file", source.file));
    item.append(summary);

    const pre = el("pre");
    const code = el("code", "language-python", source.code);
    pre.append(code);
    item.append(pre);

    item.addEventListener("toggle", () => {
      if (item.open && window.hljs && !code.dataset.highlighted) {
        hljs.highlightElement(code);
      }
    });
    box.append(item);
  }
  return box;
}

// ---------- Proposals ----------

function renderProposal(proposal) {
  const card = el("div", "proposal");

  const head = el("div", "proposal-head");
  head.append(el("strong", null, "Edit proposal"), el("code", null, proposal.user_path));

  const note = el("div", "note", "The file is unchanged until you approve.");

  const diffBox = el("div", "diff");
  if (window.Diff2Html) {
    diffBox.innerHTML = Diff2Html.html(proposal.diff, {
      drawFileList: false,
      outputFormat: "line-by-line",
      matching: "lines",
    });
  } else {
    diffBox.append(el("pre", null, proposal.diff));
  }

  const actions = el("div", "actions");
  const approveBtn = el("button", "approve", "Approve");
  const rejectBtn = el("button", "reject", "Reject");
  actions.append(approveBtn, rejectBtn);

  const status = el("div", "proposal-status", "Waiting for your decision");

  async function decide(action) {
    approveBtn.disabled = true;
    rejectBtn.disabled = true;
    status.textContent = action === "approve" ? "Applying…" : "Rejecting…";

    try {
      const res = await fetch(`/proposals/${proposal.id}/${action}`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);

      if (data.status === "applied") {
        card.classList.add("applied");
        note.textContent = "Approved by you.";
        status.textContent = "Applied: the file has been changed.";
      } else {
        card.classList.add("rejected");
        note.textContent = "Rejected by you.";
        status.textContent = "Rejected: the file was not changed.";
      }
    } catch (err) {
      card.classList.add("failed");
      status.textContent = `Could not ${action}: ${err.message}`;
      approveBtn.disabled = false;
      rejectBtn.disabled = false;
    }
  }

  approveBtn.addEventListener("click", () => decide("approve"));
  rejectBtn.addEventListener("click", () => decide("reject"));

  if (proposal.status !== "pending") {
    approveBtn.disabled = true;
    rejectBtn.disabled = true;
    status.textContent = `Status: ${proposal.status}`;
  }

  card.append(head, note, diffBox, actions, status);
  return card;
}

// ---------- Sending ----------

function setBusy(value) {
  busy = value;
  sendBtn.disabled = value;
  textEl.disabled = value;
  document.querySelectorAll(".chip").forEach((chip) => (chip.disabled = value));
  if (value) statusEl.textContent = "Thinking…";
}

function autosize() {
  textEl.style.height = "auto";
  textEl.style.height = Math.min(textEl.scrollHeight, 160) + "px";
}

async function send(text) {
  const message = (text ?? textEl.value).trim();
  if (!message || busy) return;

  setBusy(true);
  addUserMessage(message);
  textEl.value = "";
  autosize();
  const thinking = addThinking();

  try {
    const res = await fetch("/agent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message,
        mode: $("mode").value,
        project_id: $("project").value || null,
      }),
    });
    const data = await res.json().catch(() => ({}));
    thinking.remove();

    if (!res.ok) {
      const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
      addError(detail || `Request failed (${res.status})`);
      statusEl.textContent = "Error";
      return;
    }

    addAnswer(data);
    statusEl.textContent = `Answered in ${data.elapsed}s`;
  } catch (err) {
    thinking.remove();
    addError(`Could not reach Memora: ${err.message}`);
    statusEl.textContent = "Offline?";
  } finally {
    setBusy(false);
    textEl.focus();
  }
}

// ---------- Startup ----------

async function loadProjects() {
  const select = $("project");
  try {
    const res = await fetch("/projects");
    const projects = await res.json();
    select.innerHTML = "";
    if (!projects.length) {
      select.append(el("option", null, "No projects indexed"));
      return;
    }
    for (const project of projects) {
      const option = el("option", null, project.name);
      option.value = project.id;
      select.append(option);
    }
  } catch {
    select.append(el("option", null, "Could not load projects"));
  }
}

async function loadModelBadge() {
  try {
    const res = await fetch("/health");
    const data = await res.json();
    if (data.model) {
      const badge = $("model-badge");
      badge.textContent = `${data.provider} · ${data.model}`;
      badge.hidden = false;
    }
  } catch {
    /* badge is optional */
  }
}

$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  send();
});

textEl.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    send();
  }
});
textEl.addEventListener("input", autosize);

document.querySelectorAll(".chip").forEach((chip) =>
  chip.addEventListener("click", () => {
    $("mode").value = "code";
    send(chip.dataset.prompt);
  })
);

loadProjects();
loadModelBadge();
