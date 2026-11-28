// The settings page's script (templates/settings.html): the settings in .env, through
// /api/settings (controller/settings_controller.py). Secret values never reach the page: a saved
// secret shows as MASK, which keeps the saved value; deleting it all and saving clears the setting.
const list = document.getElementById("settings-list");
const form = document.getElementById("settings-form");
const saveButton = document.getElementById("save-settings");
const message = document.getElementById("settings-message");
let settings = [];
// The same rule as env_settings.py's REQUIRED_GROUPS: at least one setting of each group.
const REQUIRED_GROUPS = [["OPENAI_API_KEY", "ANTHROPIC_API_KEY"], ["GITHUB_USERNAME"], ["GITHUB_TOKEN"]];
const MASK = "\u2022".repeat(12);  // stands for a saved secret; never a real value

async function apiFetch(url, options) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail
      : Array.isArray(data.detail) ? data.detail.map(item => item.msg).join("; ")
      : "Request failed: " + response.status;
    throw new Error(detail);
  }
  return data;
}

function showMessage(text, isError = false) {
  message.textContent = text;
  message.classList.toggle("error", isError);
}

function element(tag, properties = {}, children = []) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

function settingRow(setting) {
  const id = "setting-" + setting.name;
  const input = element("input", {
    id, name: setting.name, autocomplete: "off", spellcheck: false,
    type: setting.secret ? "password" : "text", readOnly: setting.read_only,
    value: setting.secret ? (setting.set ? MASK : "") : setting.value,
  });
  // Typing into a masked field replaces the whole mask.
  input.addEventListener("focus", () => { if (input.value === MASK) input.select(); });
  input.addEventListener("input", () => {
    if (form.dataset.checked) checkRequired();
  });

  const label = element("label", { htmlFor: id, textContent: setting.name });
  if (setting.required) {
    input.required = true;
    label.append(element("span", { className: "required", textContent: " *", title: "Required" }));
  }
  const children = [label];
  if (setting.description) children.push(element("small", { textContent: setting.description }));
  children.push(element("div", { className: "setting-controls" }, [input]));
  return element("div", { className: "setting" }, children);
}

function changes() {
  const values = {};
  for (const setting of settings) {
    if (setting.read_only) continue;
    const input = document.getElementById("setting-" + setting.name);
    if (setting.secret) {
      if (input.value === MASK) continue;
      if (input.value !== "" || setting.set) values[setting.name] = input.value;
    } else if (input.value !== setting.value) {
      values[setting.name] = input.value;
    }
  }
  return values;
}

// Whether a setting will have a value after saving: a masked secret keeps its saved value.
function willBeSet(setting) {
  const input = document.getElementById("setting-" + setting.name);
  if (setting.secret && input.value === MASK) return setting.set;
  return input.value.trim() !== "";
}

// Marks the empty required fields and returns the message for them, or "" when all are set.
function checkRequired() {
  const missing = [];
  for (const group of REQUIRED_GROUPS) {
    const members = settings.filter(setting => group.includes(setting.name));
    const isSet = members.some(willBeSet);
    for (const setting of members) {
      document.getElementById("setting-" + setting.name).setAttribute("aria-invalid", String(!isSet));
    }
    if (!isSet) missing.push(group.join(" or "));
  }
  const text = missing.length ? "Required: " + missing.join(", ") + "." : "";
  if (text) showMessage(text, true);
  else if (message.classList.contains("error")) showMessage("");
  return text;
}

function show(newSettings) {
  settings = newSettings;
  list.replaceChildren(...settings.map(settingRow));
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  form.dataset.checked = "true";  // from now on, re-check as the user types
  if (checkRequired()) return;
  const values = changes();
  if (Object.keys(values).length === 0) {
    window.location.href = "/dashboard";  // complete and unchanged
    return;
  }
  saveButton.disabled = true;
  showMessage("Saving…");
  try {
    const data = await apiFetch("/api/settings", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values }),
    });
    window.location.href = "/dashboard";
  } catch (error) {
    showMessage(error.message, true);
    saveButton.disabled = false;
  }
});

try {
  const data = await apiFetch("/api/settings");
  show(data.settings);
  if (!data.complete) showMessage("Fill in the required settings (*) to start using Brain.", true);
} catch (error) {
  list.replaceChildren(element("p", { textContent: error.message }));
}
