"use strict";

const dialog = document.getElementById("code-dialog");

async function showSubmission(id) {
  const response = await fetch("/staff/api/submission/" + encodeURIComponent(id));
  if (!response.ok || response.redirected) { location.reload(); return; }
  const data = await response.json();
  document.getElementById("dialog-title").textContent =
    `${data.full_name} (${data.enrolment}) · Q${data.question_number}. ${data.title}`;
  document.getElementById("dialog-meta").textContent =
    `${data.status_label} · ${data.submitted ? "Submitted " + data.submitted_at : "Not submitted"}` +
    ` · Run ${data.run_at} · Marks ${data.marks_awarded}/${data.marks}` +
    ` · ${data.kept_percent}% of the original program kept`;
  for (const element of dialog.querySelectorAll("[data-field]")) {
    element.textContent = data[element.dataset.field] || "(none)";
  }
  dialog.showModal();
}

document.addEventListener("click", (event) => {
  const button = event.target.closest(".view-code");
  if (button) showSubmission(button.dataset.id);
});

document.getElementById("dialog-close").addEventListener("click", () => dialog.close());

document.addEventListener("submit", (event) => {
  const message = event.target.dataset.confirm;
  if (message && !confirm(message)) event.preventDefault();
});
