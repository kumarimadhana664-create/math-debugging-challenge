"use strict";

// Registration page: show a message next to any empty field before sending.
const registerForm = document.getElementById("register-form");
if (registerForm) {
  registerForm.addEventListener("submit", (event) => {
    let firstEmpty = null;
    for (const input of registerForm.querySelectorAll("input[required], select[required]")) {
      const empty = !input.value.trim();
      input.closest(".input").classList.toggle("invalid", empty);
      input.closest(".field").querySelector(".field-error").textContent =
        empty ? "This field is required." : "";
      if (empty && !firstEmpty) firstEmpty = input;
    }
    if (firstEmpty) {
      event.preventDefault();
      firstEmpty.focus();
    }
  });
}

// Question page.
const workspace = document.getElementById("workspace");
if (workspace) {
  const question = Number(workspace.dataset.question);
  const token = document.querySelector('meta[name="csrf-token"]').content;
  const editor = document.getElementById("editor");
  const gutter = document.getElementById("gutter");
  const original = document.getElementById("original");
  const originalCode = original.textContent;
  const runButton = document.getElementById("run");
  const submitButton = document.getElementById("submit");
  const banner = document.getElementById("banner");
  const consoleBox = document.getElementById("console");
  const consoleTitle = document.getElementById("console-title");
  const consoleOutput = document.getElementById("console-output");
  const saveState = document.getElementById("save-state");

  let runId = workspace.dataset.runId ? Number(workspace.dataset.runId) : null;
  let passedCode = runId ? editor.value : null;
  let saveTimer = null;
  let busy = false;

  // Colour the read-only program. Text nodes only, so code is never read as HTML.
  const pattern = /(#.*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(def|return|for|in|if|else|elif|while|import|from|as|and|or|not|True|False|None|print|range|len|sum|round)\b|\b(\d+(?:\.\d+)?(?:e-?\d+)?)\b/g;
  function highlight(element, source) {
    element.textContent = "";
    for (const line of source.split("\n")) {
      const row = document.createElement("span");
      row.className = "line";
      let last = 0;
      for (const match of line.matchAll(pattern)) {
        row.append(line.slice(last, match.index));
        const part = document.createElement("span");
        part.className = match[1] ? "tok-comment" : match[2] ? "tok-string"
          : match[3] ? "tok-keyword" : "tok-number";
        part.textContent = match[0];
        row.append(part);
        last = match.index + match[0].length;
      }
      row.append(line.slice(last));
      element.append(row);
    }
  }
  highlight(original, originalCode);

  function drawGutter() {
    const count = editor.value.split("\n").length;
    gutter.textContent = Array.from({ length: count }, (_, i) => i + 1).join("\n");
    editor.rows = Math.min(Math.max(count + 1, 8), 22);
    gutter.scrollTop = editor.scrollTop;
  }

  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
      body: JSON.stringify(body),
    });
    if (response.status === 401) location.href = "/";
    let data = {};
    try { data = await response.json(); } catch { /* not JSON */ }
    if (!response.ok) {
      const error = new Error(data.message || "Something went wrong. Please try again.");
      error.next = data.next;
      throw error;
    }
    return data;
  }

  function refreshSubmit() {
    submitButton.disabled = busy || runId === null || editor.value !== passedCode;
  }

  function show(kind, title, text, message) {
    consoleBox.className = "console-body " + kind;
    consoleTitle.textContent = title;
    consoleOutput.textContent = text;
    banner.className = "banner " + kind;
    banner.textContent = message;
  }

  async function saveDraft() {
    saveTimer = null;
    try {
      await post("/api/draft", { question, code: editor.value });
      saveState.textContent = "Saved";
    } catch {
      saveState.textContent = "Not saved. Check your connection.";
    }
  }

  function changed() {
    drawGutter();
    refreshSubmit();
    if (runId !== null && editor.value !== passedCode) {
      banner.className = "banner neutral";
      banner.textContent = "You changed the code. Run it again before submitting.";
    }
    saveState.textContent = "Saving…";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDraft, 800);
  }

  async function run() {
    if (busy) return;
    busy = true;
    clearTimeout(saveTimer);
    runButton.disabled = true;
    refreshSubmit();
    const code = editor.value;
    show("neutral", "Running…", "Please wait.", "Running your program…");
    try {
      const result = await post("/api/run", { question, code });
      saveState.textContent = "Saved";
      if (result.passed) {
        runId = result.run_id;
        passedCode = code;
        show("good", "Correct!", result.output, result.message);
      } else {
        runId = null;
        const title = result.status === "incorrect" ? "Incorrect output" : "Error Found! " + result.label;
        const text = [result.output, result.error].filter(Boolean).join("\n") || "(no output)";
        show("bad", title, text, result.message);
      }
    } catch (error) {
      runId = null;
      show("bad", "Could not run", error.message, error.message);
    } finally {
      busy = false;
      runButton.disabled = false;
      refreshSubmit();
    }
  }

  async function submit() {
    if (submitButton.disabled) return;
    busy = true;
    refreshSubmit();
    runButton.disabled = true;
    try {
      const result = await post("/api/submit", { question, run_id: runId, code: editor.value });
      location.href = result.next;
    } catch (error) {
      if (error.next) { location.href = error.next; return; }
      busy = false;
      runButton.disabled = false;
      refreshSubmit();
      banner.className = "banner bad";
      banner.textContent = error.message;
    }
  }

  let escaped = false;
  editor.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { escaped = true; return; }
    const start = editor.selectionStart;
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      run();
    } else if (event.key === "Tab" && !event.shiftKey && !escaped) {
      event.preventDefault();
      editor.setRangeText("    ", start, editor.selectionEnd, "end");
      changed();
    } else if (event.key === "Enter") {
      // Keep the current indentation, and add one level after a colon.
      event.preventDefault();
      const line = editor.value.slice(0, start).split("\n").pop();
      const indent = line.match(/^ */)[0] + (line.trimEnd().endsWith(":") ? "    " : "");
      editor.setRangeText("\n" + indent, start, editor.selectionEnd, "end");
      changed();
    }
    if (event.key !== "Shift") escaped = false;
  });
  editor.addEventListener("input", changed);
  editor.addEventListener("scroll", () => { gutter.scrollTop = editor.scrollTop; });
  runButton.addEventListener("click", run);
  submitButton.addEventListener("click", submit);
  document.getElementById("reset-code").addEventListener("click", () => {
    if (confirm("Replace your code with the original buggy program?")) {
      editor.value = originalCode;
      changed();
    }
  });
  drawGutter();
  refreshSubmit();

  // Live 60-minute countdown timer
  const timerEl = document.getElementById("exam-timer");
  if (timerEl) {
    let remaining = Number(timerEl.dataset.remaining || 0);
    function renderTimer() {
      const mins = Math.floor(remaining / 60);
      const secs = remaining % 60;
      timerEl.textContent = `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
      timerEl.classList.toggle("warn", remaining <= 600 && remaining > 120);
      timerEl.classList.toggle("danger", remaining <= 120);
    }
    renderTimer();
    const tick = setInterval(() => {
      remaining = Math.max(0, remaining - 1);
      renderTimer();
      if (remaining <= 0) {
        clearInterval(tick);
        location.href = "/complete";
      }
    }, 1000);
  }

  // Tab-switch / window-blur detection and notification
  const tabModal = document.getElementById("tab-warning-modal");
  const tabText = document.getElementById("tab-warning-text");
  const tabClose = document.getElementById("tab-warning-close");
  let lastSwitchAt = 0;

  async function reportTabSwitch() {
    const now = Date.now();
    if (now - lastSwitchAt < 1500) return;
    lastSwitchAt = now;
    try {
      const data = await post("/api/tab-switch", {});
      if (tabText) {
        tabText.textContent =
          `Switching tabs or leaving the exam window is not allowed. ` +
          `This incident has been recorded and reported to staff (Warning #${data.count}).`;
      }
    } catch { /* ignore network errors */ }
    if (tabModal) tabModal.hidden = false;
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) reportTabSwitch();
  });
  window.addEventListener("blur", () => {
    reportTabSwitch();
  });
  if (tabClose && tabModal) {
    tabClose.addEventListener("click", () => { tabModal.hidden = true; });
  }
}

// Google Sign-In callback (used on student_details.html when GOOGLE_CLIENT_ID is set)
window.handleGoogleSignIn = async function (response) {
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const box = document.getElementById("google-box");
  try {
    const res = await fetch("/api/google-auth", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ credential: response.credential }),
    });
    const data = await res.json();
    if (!res.ok) {
      alert(data.message || "Google sign-in failed.");
      return;
    }
    const nameInput = document.querySelector('input[name="full_name"]');
    if (nameInput && !nameInput.value.trim() && data.name) {
      nameInput.value = data.name;
    }
    if (box) {
      box.innerHTML = `<div class="google-verified"><span>Signed in with Google: <strong>${data.email}</strong></span></div>`;
    }
  } catch {
    alert("Could not complete Google sign-in. Please try again.");
  }
};
