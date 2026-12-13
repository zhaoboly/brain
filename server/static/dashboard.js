// The dashboard's script, loaded by templates/dashboard.html as an ES module.
// The server's time zone (time_settings.py): templates/dashboard.html carries it in a meta tag,
// which dashboard_controller.py's dashboard() fills in.
const serverTimeZone = document.querySelector('meta[name="brain-timezone"]').content;

async function apiFetch(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const detail = typeof data.detail === "string" ? data.detail
      : Array.isArray(data.detail) ? data.detail.map(item => item.msg).join("; ")
      : "Request failed: " + response.status;
    throw new Error(detail);
  }
  return response;
}

const userResponse = await apiFetch("/api/user");
const { user_id: userId } = await userResponse.json();
document.getElementById("signed-in-user").textContent = userId;

// The user ID button opens a small menu.
const accountButton = document.getElementById("account-button");
const accountMenu = document.getElementById("account-menu");
function showAccountMenu(show) {
  accountMenu.hidden = !show;
  accountButton.setAttribute("aria-expanded", String(show));
}
accountButton.addEventListener("click", () => {
  showAccountMenu(accountMenu.hidden);
  if (!accountMenu.hidden) document.getElementById("settings").focus();
});
// Settings opens the settings page (templates/settings.html).
document.getElementById("settings").addEventListener("click", () => { window.location.href = "/settings"; });
// Close the menu on a click outside it, or with Escape.
document.addEventListener("click", (event) => {
  if (!event.target.closest(".account")) showAccountMenu(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !accountMenu.hidden) {
    showAccountMenu(false);
    accountButton.focus();
  }
});

const form = document.getElementById("task-form");
const projectSelect = document.getElementById("project_id");
const projectDescription = document.getElementById("project-description");
const descriptionInput = document.getElementById("project-description-input");
const descriptionError = document.getElementById("project-description-error");
const descriptionView = document.getElementById("description-view");
const descriptionEdit = document.getElementById("description-edit");
const editDescriptionButton = document.getElementById("edit-description");
const saveDescriptionButton = document.getElementById("save-description");
const cancelDescriptionButton = document.getElementById("cancel-description");
let editingDescription = false;
const newProjectButton = document.getElementById("new-project");
const newProjectDialog = document.getElementById("new-project-dialog");
const newProjectForm = document.getElementById("new-project-form");
const githubProjectUrlInput = document.getElementById("github-project-url");
const reviewBranchesInput = document.getElementById("github-project-review-branches");
const projectBranch = document.getElementById("project-branch");
const newProjectError = document.getElementById("new-project-error");
const cancelNewProject = document.getElementById("cancel-new-project");
const confirmNewProject = document.getElementById("confirm-new-project");
let projects = null;  // null until the first load
const runServerButton = document.getElementById("run-server");
const openApp = document.getElementById("open-app");
const deploymentStatus = document.getElementById("deployment-status");
let deployment = null;
let deploymentBusy = false;
let deploymentRequest = 0;
const message = document.getElementById("message");
const submitButton = document.getElementById("submit");
const scheduleButton = document.getElementById("submit-schedule");
const scheduleDialog = document.getElementById("schedule-dialog");
const scheduleForm = document.getElementById("schedule-form");
const frequencyInput = document.getElementById("frequency");
const confirmSchedule = document.getElementById("confirm-schedule");
const cancelSchedule = document.getElementById("cancel-schedule");
const scheduleError = document.getElementById("schedule-error");

function selectedProjectId() {
  return projectSelect.value;
}

function projectIsValid() {
  return /^[A-Za-z0-9]+$/.test(selectedProjectId());
}

// The dialog already validates a project ID before it reaches the dropdown.
function reportProject() {
  return projectIsValid();
}

function selectedProject() {
  return projects?.find(item => item.project_id === projectSelect.value);
}

function showProjectDescription() {
  const project = selectedProject();
  descriptionView.hidden = editingDescription;
  descriptionEdit.hidden = !editingDescription;
  editDescriptionButton.hidden = !project;
  projectDescription.textContent = project ? (project.description || "No description") : "";
  projectDescription.classList.toggle("placeholder", Boolean(project) && !project.description);
  showProjectBranch(project);
}

// A project with review branches (review_branches.py): its agents push only to the current one, which
// is named at its first developer task and replaced after it is merged or deleted.
function showProjectBranch(project) {
  projectBranch.hidden = !project?.review_branches;
  projectBranch.replaceChildren();
  if (!project?.review_branches) return;
  if (!project.branch) {
    projectBranch.append("Agents push to review branches; the first one starts with the next task.");
    return;
  }
  const name = document.createElement("code");
  name.textContent = project.branch;
  projectBranch.append("Review branch: ", name);
  if (!project.branch_pushed) {
    projectBranch.append(" (not pushed yet)");
    return;
  }
  const link = document.createElement("a");
  // GitHub's compare page opens a pull request into the default branch.
  link.href = project.url.replace(/\/+$/, "").replace(/\.git$/i, "") + "/compare/" + encodeURI(project.branch) + "?expand=1";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.textContent = "Open pull request ↗";
  projectBranch.append(link);
}

// The agents change the review branch as they work, so it is refreshed with the task list, without
// rebuilding the project list (which would close an open dropdown).
async function refreshProjectBranch() {
  const project = selectedProject();
  if (!project?.review_branches) return;
  const response = await apiFetch("/tasks/projects");
  const loaded = (await response.json()).find(item => item.project_id === project.project_id);
  if (!loaded) return;
  Object.assign(project, { branch: loaded.branch, branch_pushed: loaded.branch_pushed });
  if (selectedProject() === project) showProjectBranch(project);
}

// The Edit button turns the description into a field with Save and Cancel.
function editDescription() {
  const project = selectedProject();
  if (!project) return;
  editingDescription = true;
  descriptionInput.value = project.description || "";
  descriptionError.textContent = "";
  descriptionInput.removeAttribute("aria-invalid");
  showProjectDescription();
  descriptionInput.focus();
  descriptionInput.select();
}

function stopEditingDescription() {
  editingDescription = false;
  setDescriptionBusy(false);
  descriptionError.textContent = "";
  showProjectDescription();
}

function setDescriptionBusy(busy) {
  descriptionInput.disabled = busy;
  saveDescriptionButton.disabled = busy;
  cancelDescriptionButton.disabled = busy;
  saveDescriptionButton.textContent = busy ? "Saving…" : "Save";
}

function cancelDescription() {
  stopEditingDescription();
  editDescriptionButton.focus();
}

async function saveDescription() {
  const project = selectedProject();
  if (!project) return stopEditingDescription();
  setDescriptionBusy(true);
  try {
    const response = await apiFetch("/tasks/projects/" + encodeURIComponent(project.project_id), {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ description: descriptionInput.value }),
    });
    project.description = (await response.json()).description;
    stopEditingDescription();
    editDescriptionButton.focus();
  } catch (error) {
    // Stay in the field, so the text is not lost.
    setDescriptionBusy(false);
    descriptionInput.setAttribute("aria-invalid", "true");
    descriptionError.textContent = "Not saved: " + error.message;
    descriptionInput.focus();
  }
}

editDescriptionButton.addEventListener("click", editDescription);
saveDescriptionButton.addEventListener("click", saveDescription);
cancelDescriptionButton.addEventListener("click", cancelDescription);
descriptionInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    saveDescription();
  } else if (event.key === "Escape") {
    event.preventDefault();
    cancelDescription();
  }
});

async function loadProjects(selectId) {
  try {
    const response = await apiFetch("/tasks/projects");
    const loaded = await response.json();
    const wanted = selectId ?? projectSelect.value;
    // Rebuild the list only if it changed, so an open dropdown is not closed by a reload.
    if (JSON.stringify(loaded) !== JSON.stringify(projects) || selectId) {
      projects = loaded;
      projectSelect.replaceChildren(...projects.map(item => new Option(item.project_id, item.project_id)));
      const keep = projects.some(item => item.project_id === wanted);
      projectSelect.value = keep ? wanted : (projects[0]?.project_id ?? "");
      changeProject();
    }
  } catch (error) {
    editDescriptionButton.hidden = true;
    projectDescription.classList.remove("placeholder");
    projectDescription.textContent = "Could not load projects: " + error.message;
  }
}

function changeProject() {
  if (editingDescription) stopEditingDescription();
  showProjectDescription();
  runServerButton.disabled = true;
  openApp.hidden = true;
  loadDeployment();
}

projectSelect.addEventListener("change", changeProject);

// Projects are GitHub repositories: the dialog asks for the URL, and whether to use review branches.
newProjectButton.addEventListener("click", () => {
  newProjectForm.reset();
  newProjectError.hidden = true;
  newProjectDialog.showModal();
  githubProjectUrlInput.focus();
});

cancelNewProject.addEventListener("click", () => newProjectDialog.close());

// The last path segment of the repo URL, stripped to the characters a project ID allows.
function projectIdFromGithubUrl(url) {
  const path = new URL(url).pathname.replace(/\/+$/, "").replace(/\.git$/i, "");
  return (path.split("/").pop() || "").replace(/[^A-Za-z0-9]/g, "");
}

newProjectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  newProjectError.hidden = true;
  if (!githubProjectUrlInput.reportValidity()) return;
  const url = githubProjectUrlInput.value.trim();
  // "Agents push to": the main branch (the default) or review branches.
  const reviewBranches = reviewBranchesInput.checked;
  let projectId;
  try {
    projectId = projectIdFromGithubUrl(url);
  } catch {
    projectId = "";
  }
  if (!projectId) {
    newProjectError.textContent = "Could not determine a project ID from this URL.";
    newProjectError.hidden = false;
    return;
  }
  if (projects?.some(item => item.project_id === projectId)) {
    newProjectError.textContent = "A project with this ID already exists.";
    newProjectError.hidden = false;
    return;
  }
  confirmNewProject.disabled = true;
  // The server first checks that the agents can push to the repository.
  confirmNewProject.textContent = "Checking GitHub access…";
  try {
    await apiFetch("/tasks/projects", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: projectId, type: "github", url, review_branches: reviewBranches }),
    });
    await loadProjects(projectId);
    newProjectDialog.close();
  } catch (error) {
    newProjectError.textContent = error.message;
    newProjectError.hidden = false;
  } finally {
    confirmNewProject.disabled = false;
    confirmNewProject.textContent = "Create";
  }
});

function showDeployment(value) {
  deployment = value;
  const running = value.status === "running";
  runServerButton.textContent = running ? "Stop server" : "Run server";
  runServerButton.disabled = deploymentBusy || value.status === "starting";
  openApp.hidden = !running || !value.url;
  if (running && value.url) {
    openApp.href = value.url;
  }
  else openApp.removeAttribute("href");
  // Running and stopped need no text: the button says which. The 10-minute note is always shown.
  const statusText = value.status === "stopped" || running ? "" : value.status;
  deploymentStatus.textContent = value.error || statusText;
}

async function loadDeployment() {
  if (deploymentBusy) return;
  const projectId = selectedProjectId();
  const requestId = ++deploymentRequest;
  if (!projectIsValid()) {
    deployment = null;
    runServerButton.disabled = true;
    runServerButton.textContent = "Run server";
    openApp.hidden = true;
    deploymentStatus.textContent = "";
    return;
  }
  try {
    const response = await apiFetch("/deployments/" + encodeURIComponent(projectId));
    const data = await response.json();
    if (requestId === deploymentRequest && selectedProjectId() === projectId) showDeployment(data);
  } catch (error) {
    if (requestId === deploymentRequest && selectedProjectId() === projectId) {
      if (deployment && deployment.project_id === projectId) {
        showDeployment(deployment);
      } else {
        deployment = null;
        runServerButton.disabled = true;
        openApp.hidden = true;
      }
      deploymentStatus.textContent = error.message;
    }
  }
}

runServerButton.addEventListener("click", async () => {
  if (deploymentBusy || !deployment || !reportProject()) return;
  const projectId = selectedProjectId();
  const stopping = deployment.status === "running";
  deploymentBusy = true;
  ++deploymentRequest;
  runServerButton.disabled = true;
  projectSelect.disabled = true;
  newProjectButton.disabled = true;
  deploymentStatus.textContent = stopping ? "Stopping…" : "Building and starting…";
  try {
    const response = await apiFetch("/deployments/" + (stopping ? "stop" : "start"), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_id: projectId }),
    });
    showDeployment(await response.json());
  } catch (error) {
    deploymentStatus.textContent = error.message;
    message.className = "error";
    message.textContent = "Server: " + error.message;
  } finally {
    deploymentBusy = false;
    projectSelect.disabled = false;
    newProjectButton.disabled = false;
    // Release the control immediately; a slow or failed status refresh must
    // not leave a successfully started server impossible to stop.
    if (deployment && deployment.project_id === projectId) showDeployment(deployment);
    await loadDeployment();
  }
});

function updateScheduleFields() {
  const needsTime = ["daily", "weekly"].includes(frequencyInput.value);
  document.getElementById("schedule-time-field").hidden = !needsTime;
  document.getElementById("schedule-time").disabled = !needsTime;
  document.getElementById("schedule-day-field").hidden = frequencyInput.value !== "weekly";
}

frequencyInput.addEventListener("change", updateScheduleFields);
updateScheduleFields();

function buildCron(frequency, time, day) {
  if (["10", "15", "30"].includes(frequency)) return "*/" + frequency + " * * * *";
  if (frequency === "hourly") return "0 * * * *";
  const [hour, minute] = time.split(":").map(Number);
  if (frequency === "daily") return minute + " " + hour + " * * *";
  if (frequency === "weekly") return minute + " " + hour + " * * " + day;
  throw new Error("Choose a frequency.");
}

cancelSchedule.addEventListener("click", () => scheduleDialog.close());
scheduleDialog.addEventListener("cancel", (event) => {
  if (confirmSchedule.disabled) event.preventDefault();
});

// An empty requirement (or only spaces) has nothing to submit: say so instead of sending it.
function reportRequirement() {
  const requirement = document.getElementById("requirement");
  if (requirement.value.trim()) return true;
  message.className = "error";
  message.textContent = "Nothing to submit: write a requirement first.";
  requirement.focus();
  return false;
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!reportProject() || !reportRequirement()) return;
  if (event.submitter === scheduleButton) {
    scheduleError.hidden = true;
    scheduleDialog.showModal();
    return;
  }
  submitTask();
});

scheduleForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const cron = buildCron(frequencyInput.value,
    document.getElementById("schedule-time").value, document.getElementById("schedule-day").value);
  if (await submitTask(cron)) {
    scheduleDialog.close();
    showSchedules(true);
    schedulesView.focus();
  }
});

async function submitTask(cron = null) {
  const isSchedule = cron !== null;
  submitButton.disabled = true;
  scheduleButton.disabled = true;
  confirmSchedule.disabled = true;
  cancelSchedule.disabled = true;
  scheduleError.hidden = true;
  message.className = "";
  message.textContent = "Submitting…";

  const body = {
    project_id: selectedProjectId(),
    requirement: document.getElementById("requirement").value,
  };
  if (isSchedule) body.cron = cron;

  try {
    const response = await apiFetch(isSchedule ? "/tasks/schedules" : "/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(JSON.stringify(data.detail ?? data));
    message.textContent = isSchedule
      ? "Schedule created. Next run: " + nextScheduleRun(data) + " (" + data.timezone + ")"
      : "Successfully Queued task " + data.id;
    document.getElementById("requirement").value = "";
    loadTasks();
    loadProjects(body.project_id);
    return true;
  } catch (error) {
    message.className = "error";
    message.textContent = "Error: " + error.message;
    if (isSchedule) {
      scheduleError.textContent = error.message;
      scheduleError.hidden = false;
    }
    return false;
  } finally {
    submitButton.disabled = false;
    scheduleButton.disabled = false;
    confirmSchedule.disabled = false;
    cancelSchedule.disabled = false;
  }
}

// The task's "tokens", set when each of its runs finishes (task_manager.py update_tokens), such as
// "45.3k", with the exact number on hover. Empty until a run has finished, and for tasks from before.
// Tokens in thousands, always with one decimal: 1100.0K, not 1.1M.
const tokenFormat = new Intl.NumberFormat("en", { minimumFractionDigits: 1, maximumFractionDigits: 1, useGrouping: false });
const exactFormat = new Intl.NumberFormat("en");
function tokensCell(task) {
  if (typeof task.tokens !== "number") return cell("", "tokens");
  const td = cell(tokenFormat.format(task.tokens / 1000) + "K", "tokens");
  td.title = exactFormat.format(task.tokens) + " tokens";
  return td;
}

// Blocked and failed tasks get a Details button next to their status.
function statusCell(task) {
  const td = cell(task.status, "status " + task.status);
  if (task.status === "blocked" || task.status === "failed") {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary details-button";
    button.textContent = "Details";
    button.setAttribute("aria-label", "Details of " + task.status + " task " + task.id.slice(0, 8));
    button.addEventListener("click", () => showTaskDetails(task));
    td.append(" ", button);
  }
  return td;
}

function taskStartTime(task) {
  if (!task.created_at) return "—";
  return new Date(task.created_at).toLocaleString("en-CA", { timeZone: serverTimeZone, hourCycle: "h23" });
}

// A document with lines: the icon at the end of a task's prompt line.
const DOCUMENT_ICON = '<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" ' +
  'stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M3.75 1.75h6l3.5 3.5v9h-9.5z"/><path d="M9.75 1.75v3.5h3.5"/>' +
  '<path d="M6 8.25h4.5M6 11h4.5"/></svg>';

// The icon shows only when the prompt is too long for its line. The check runs again whenever the
// line's width changes: the window is resized, or the Tasks section is expanded.
function markLongLines(entries) {
  for (const { target: text } of entries) {
    const tooLong = text.scrollWidth > text.clientWidth;
    text.closest(".prompt-line").querySelector(".prompt-button").hidden = !tooLong;
  }
}
const promptLines = new ResizeObserver(markLongLines);

// A schedule's requirement as plain text: at most two lines (dashboard.css). A longer one is cut, with
// the document icon right after the text in place of "…"; the icon opens the schedule's details.
function scheduleLine(schedule, text) {
  const line = document.createElement("div");
  line.className = "schedule-line";
  line.dataset.text = text;
  const textSpan = document.createElement("span");
  textSpan.textContent = text;
  const icon = document.createElement("button");
  icon.type = "button";
  icon.className = "icon-button schedule-icon";
  icon.title = "Schedule details";
  icon.setAttribute("aria-label", "Details of schedule " + schedule.name);
  icon.hidden = true;
  icon.innerHTML = DOCUMENT_ICON;
  icon.addEventListener("click", () => reviewSchedule(schedule));
  line.append(textSpan, icon);
  return line;
}

function tallerThanItsBox(line) {
  return line.scrollHeight > line.clientHeight;
}

// Shows the whole requirement, or, if it doesn't fit, the longest start of it that fits with the icon
// after it (a binary search over its length). Runs again only when the line's width changes: the
// window is resized, or the Schedules tab is shown. Changing the text can't change the width, so it
// can't loop.
function fitScheduleLine(line) {
  const width = line.clientWidth;
  if (!width || Number(line.dataset.width) === width) return;
  line.dataset.width = width;
  const [textSpan, icon] = line.children;
  const text = line.dataset.text;
  textSpan.textContent = text;
  icon.hidden = true;
  if (!tallerThanItsBox(line)) return;
  icon.hidden = false;
  let fits = 0;
  let tooLong = text.length;
  while (tooLong - fits > 1) {
    const middle = Math.floor((fits + tooLong) / 2);
    textSpan.textContent = text.slice(0, middle).trimEnd();
    if (tallerThanItsBox(line)) tooLong = middle;
    else fits = middle;
  }
  textSpan.textContent = text.slice(0, fits).trimEnd();
}
const scheduleLines = new ResizeObserver(entries => entries.forEach(entry => fitScheduleLine(entry.target)));

// The document icon at the end of a line that is too long, hidden until markLongLines shows it.
function documentButton(title, label, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "icon-button prompt-button";
  button.hidden = true;
  button.innerHTML = DOCUMENT_ICON;
  button.title = title;
  button.setAttribute("aria-label", label);
  button.addEventListener("click", onClick);
  return button;
}

const taskPrompt = document.getElementById("task-prompt");

function showTaskPrompt(task) {
  document.getElementById("task-prompt-summary").textContent =
    [task.context.project_id, task.agent, taskStartTime(task)].join(" · ");
  document.getElementById("task-prompt-text").textContent = task.prompt || "(empty)";
  taskPrompt.showModal();
}

function cell(text, className) {
  const td = document.createElement("td");
  td.textContent = text;
  if (className) td.className = className;
  return td;
}

const tasksView = document.getElementById("tasks-view");
const schedulesView = document.getElementById("schedules-view");
const tasksPanel = document.getElementById("tasks-panel");
const schedulesPanel = document.getElementById("schedules-panel");
const schedulesStatus = document.getElementById("schedules-status");
const schedulesBody = document.getElementById("schedules");
const scheduleDetails = document.getElementById("schedule-details");
let schedulesRequest = 0;
let renderedSchedules = null;
let deletingSchedule = false;

function showSchedules(show) {
  tasksPanel.hidden = show;
  schedulesPanel.hidden = !show;
  tasksView.setAttribute("aria-selected", String(!show));
  schedulesView.setAttribute("aria-selected", String(show));
  tasksView.tabIndex = show ? -1 : 0;
  schedulesView.tabIndex = show ? 0 : -1;
  if (show) loadSchedules();
}

tasksView.addEventListener("click", () => showSchedules(false));
schedulesView.addEventListener("click", () => showSchedules(true));
tasksView.parentElement.addEventListener("keydown", event => {
  let show;
  switch (event.key) {
    case "ArrowLeft":
    case "ArrowRight":
      show = event.target === tasksView;
      break;
    case "Home":
      show = false;
      break;
    case "End":
      show = true;
      break;
    default:
      return;
  }
  event.preventDefault();
  showSchedules(show);
  (show ? schedulesView : tasksView).focus();
});

function nextScheduleRun(schedule) {
  if (!schedule.enabled) return "Disabled";
  if (!schedule.next_run_at) return "Pending";
  return new Date(schedule.next_run_at).toLocaleString("en-CA", {
    timeZone: schedule.timezone, hourCycle: "h23",
  });
}

function scheduleFrequency(schedule) {
  return (schedule.cron_text || schedule.cron) + " (" + schedule.timezone + ")";
}

function reviewSchedule(schedule) {
  document.getElementById("schedule-details-title").textContent = schedule.name;
  document.getElementById("schedule-details-frequency").textContent = scheduleFrequency(schedule);
  document.getElementById("schedule-details-next").textContent = "Next run: " + nextScheduleRun(schedule);
  document.getElementById("schedule-details-requirement").textContent = schedule.context.requirement;
  scheduleDetails.showModal();
}

async function deleteSchedule(schedule, button) {
  if (deletingSchedule || !window.confirm(
    'Delete "' + schedule.name + '"? This stops future runs. Already queued or running tasks will continue.'
  )) return;
  deletingSchedule = true;
  ++schedulesRequest;
  button.disabled = true;
  schedulesStatus.textContent = "";
  try {
    await apiFetch("/tasks/schedules/" + encodeURIComponent(schedule.id), { method: "DELETE" });
    button.closest("tr").remove();
    renderedSchedules = null;
    schedulesStatus.textContent = "Schedule deleted.";
    if (!schedulesPanel.hidden) schedulesView.focus();
  } catch (error) {
    schedulesStatus.textContent = "Could not delete schedule: " + error.message;
    button.disabled = false;
    return;
  } finally {
    deletingSchedule = false;
  }
  await loadSchedules();
}

async function loadSchedules() {
  if (deletingSchedule) return;
  const requestId = ++schedulesRequest;
  try {
    const response = await apiFetch("/tasks/schedules");
    const schedules = await response.json();
    if (requestId !== schedulesRequest) return;
    if (schedulesStatus.textContent.startsWith("Could not load")) schedulesStatus.textContent = "";
    const snapshot = JSON.stringify(schedules);
    if (snapshot === renderedSchedules) return;
    scheduleLines.disconnect();
    const rows = schedules.slice().reverse().map(schedule => {
      const row = document.createElement("tr");
      const preview = schedule.context.requirement.trim().replace(/\s+/g, " ");
      const taskLine = scheduleLine(schedule, preview);
      scheduleLines.observe(taskLine);
      const taskCell = document.createElement("td");
      taskCell.append(taskLine);
      row.addEventListener("click", event => {
        if (!event.target.closest("button")) reviewSchedule(schedule);
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "secondary";
      remove.textContent = "Delete";
      remove.addEventListener("click", () => deleteSchedule(schedule, remove));
      const actions = document.createElement("td");
      actions.append(remove);
      row.append(cell(schedule.context.project_id), taskCell, cell(schedule.cron_text || schedule.cron), actions);
      return row;
    });
    if (!rows.length) {
      const row = document.createElement("tr");
      const empty = cell("No schedules yet.");
      empty.colSpan = 4;
      row.append(empty);
      rows.push(row);
    }
    schedulesBody.replaceChildren(...rows);
    renderedSchedules = snapshot;
  } catch (error) {
    if (requestId === schedulesRequest) {
      schedulesStatus.textContent = "Could not load schedules: " + error.message;
      if (renderedSchedules === null) schedulesBody.replaceChildren();
    }
  }
}

// A blocked or failed task's details: the agent's report, a server error, and the project's
// blocked and failed items with their log messages (GET /tasks/<id>/details).
const taskDetails = document.getElementById("task-details");
const taskDetailsBody = document.getElementById("task-details-body");
let taskDetailsRequest = 0;

// A failed task's details dialog has a Retry button: it puts the task back into the queue, where it
// runs again as the same task.
const taskDetailsRetry = document.getElementById("task-details-retry");
const taskDetailsRetryError = document.getElementById("task-details-retry-error");
let taskDetailsTask = null;

function resetRetryButton(task) {
  taskDetailsRetry.hidden = task.status !== "failed";
  taskDetailsRetry.disabled = false;
  taskDetailsRetry.textContent = "Retry";
  taskDetailsRetryError.hidden = true;
}

taskDetailsRetry.addEventListener("click", async () => {
  const task = taskDetailsTask;
  taskDetailsRetry.disabled = true;
  taskDetailsRetry.textContent = "Retrying…";
  taskDetailsRetryError.hidden = true;
  try {
    await apiFetch("/tasks/" + encodeURIComponent(task.id) + "/retry", { method: "POST" });
    taskDetails.close();
    loadTasks();
  } catch (error) {
    taskDetailsRetry.disabled = false;
    taskDetailsRetry.textContent = "Retry";
    taskDetailsRetryError.textContent = "Could not retry: " + error.message;
    taskDetailsRetryError.hidden = false;
  }
});

function detailsSection(title, children) {
  const section = document.createElement("section");
  section.className = "details-section";
  section.append(Object.assign(document.createElement("h3"), { textContent: title }), ...children);
  return section;
}

function preformatted(text) {
  return Object.assign(document.createElement("p"), { className: "details-text", textContent: text });
}

function problemSection(problem) {
  const logs = problem.logs.map(log => {
    const item = document.createElement("li");
    const when = log.timestamp ? new Date(log.timestamp).toLocaleString("en-CA", {
      timeZone: serverTimeZone, hourCycle: "h23",
    }) : "";
    const heading = [when, log.agent].filter(Boolean).join(" · ");
    if (heading) item.append(Object.assign(document.createElement("small"), { textContent: heading }));
    item.append(preformatted(log.message));
    return item;
  });
  const title = problem.kind + " " + problem.id + " (" + problem.status + ")";
  const children = [];
  if (problem.title) children.push(preformatted(problem.title.length > 300 ? problem.title.slice(0, 297) + "…" : problem.title));
  children.push(logs.length ? Object.assign(document.createElement("ul"), { className: "details-logs" })
    : preformatted("No log messages."));
  if (logs.length) children[children.length - 1].append(...logs);
  return detailsSection(title, children);
}

async function showTaskDetails(task) {
  const requestId = ++taskDetailsRequest;
  document.getElementById("task-details-title").textContent =
    "Task " + task.id.slice(0, 8) + " is " + task.status;
  document.getElementById("task-details-summary").textContent =
    task.agent + " · " + task.context.project_id;
  taskDetailsBody.replaceChildren(preformatted("Loading…"));
  taskDetailsTask = task;
  resetRetryButton(task);
  taskDetails.showModal();
  try {
    const response = await apiFetch("/tasks/" + encodeURIComponent(task.id) + "/details");
    const { task: current, problems } = await response.json();
    if (requestId !== taskDetailsRequest) return;
    const sections = [];
    if (current.error) sections.push(detailsSection("Stopped by the server", [preformatted(current.error)]));
    if (current.handoff) sections.push(detailsSection("Agent's report", [preformatted(current.handoff)]));
    sections.push(...problems.map(problemSection));
    if (!sections.length) {
      sections.push(preformatted("No details were recorded. The project has no blocked or failed items."));
    }
    sections.push(detailsSection("Task instructions", [preformatted(current.prompt || "(empty)")]));
    taskDetailsBody.replaceChildren(...sections);
  } catch (error) {
    if (requestId === taskDetailsRequest) {
      taskDetailsBody.replaceChildren(preformatted("Could not load details: " + error.message));
    }
  }
}

// The table shows the newest FIRST_TASKS tasks until "Load all" is clicked.
const FIRST_TASKS = 20;
let showAllTasks = false;
const loadAllButton = document.getElementById("load-all");
loadAllButton.addEventListener("click", () => {
  showAllTasks = true;
  loadTasks();
});

async function loadTasks() {
  const tbody = document.getElementById("tasks");
  try {
    const response = await apiFetch("/tasks");
    const tasks = await response.json();
    promptLines.disconnect();
    tbody.replaceChildren();
    const hiddenCount = showAllTasks ? 0 : Math.max(tasks.length - FIRST_TASKS, 0);
    loadAllButton.hidden = hiddenCount === 0;
    loadAllButton.textContent = "Load all (" + hiddenCount + " more)";
    if (tasks.length === 0) {
      tbody.append(Object.assign(document.createElement("tr"), { innerHTML: '<td colspan="5">No tasks yet.</td>' }));
      return;
    }
    const newestFirst = tasks.slice().reverse();
    for (const task of showAllTasks ? newestFirst : newestFirst.slice(0, FIRST_TASKS)) {
      const row = document.createElement("tr");
      row.className = "task-details";
      row.append(
        cell(taskStartTime(task)),
        cell(task.context.project_id),
        cell(task.agent),
        statusCell(task),
      );
      row.append(tokensCell(task));
      const promptRow = document.createElement("tr");
      const promptCell = document.createElement("td");
      promptCell.colSpan = 5;
      promptCell.className = "prompt";
      const promptLine = document.createElement("div");
      promptLine.className = "prompt-line";
      const promptText = document.createElement("span");
      promptText.className = "prompt-text";
      promptText.textContent = task.prompt || "(empty)";
      promptLine.append(promptText, documentButton("Full prompt", "Full prompt of task " + task.id.slice(0, 8),
        () => showTaskPrompt(task)));
      promptCell.append(promptLine);
      promptLines.observe(promptText);
      promptRow.append(promptCell);
      tbody.append(row, promptRow);
    }
  } catch (error) {
    tbody.innerHTML = '<tr><td colspan="5">Could not load tasks.</td></tr>';
  }
}

function showBalance(value) {
  document.getElementById("balance").textContent = value.toLocaleString();
  document.getElementById("balance-line").classList.toggle("low", value <= 0);
}

async function loadBalance() {
  try {
    const response = await apiFetch("/tasks/balance");
    showBalance((await response.json()).current_balance);
  } catch (error) {
    document.getElementById("balance").textContent = "unavailable";
  }
}

const topUpButton = document.getElementById("top-up");
topUpButton.addEventListener("click", async () => {
  topUpButton.disabled = true;
  try {
    const response = await apiFetch("/tasks/balance/top-up", { method: "POST" });
    if (!response.ok) throw new Error(response.statusText);
    showBalance((await response.json()).current_balance);
  } catch (error) {
    document.getElementById("balance").textContent = "top-up failed";
  } finally {
    topUpButton.disabled = false;
  }
});

// The project list is not refreshed here: it loads only on page load and after a submit.
function refresh() {
  return Promise.all([
    loadTasks(), loadBalance(), loadDeployment(), refreshProjectBranch().catch(() => {}),
    schedulesPanel.hidden ? undefined : loadSchedules(),
  ]);
}

const refreshButton = document.getElementById("refresh");
refreshButton.addEventListener("click", async () => {
  if (refreshButton.disabled) return;
  refreshButton.disabled = true;
  refreshButton.setAttribute("aria-busy", "true");
  try {
    await Promise.allSettled([
      refresh(),
      new Promise(resolve => setTimeout(resolve, 2000)),
    ]);
  } finally {
    refreshButton.disabled = false;
    refreshButton.removeAttribute("aria-busy");
  }
});
loadProjects();
refresh();

// Refresh every 20 seconds, but only while this browser tab is visible.
// When the tab is shown again, refresh at once so the data is current.
const REFRESH_INTERVAL = 20000;
let refreshTimer = null;
function startRefreshTimer() {
  if (refreshTimer === null) refreshTimer = setInterval(refresh, REFRESH_INTERVAL);
}
function stopRefreshTimer() {
  clearInterval(refreshTimer);
  refreshTimer = null;
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopRefreshTimer();
  } else {
    refresh();
    startRefreshTimer();
  }
});
if (!document.hidden) startRefreshTimer();
