import re
import shutil
import subprocess
import unittest
from pathlib import Path


DASHBOARD = Path(__file__).resolve().parents[1] / "static" / "dashboard.js"


class DashboardTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for page script checks")
    def test_stop_button_remains_available_during_slow_or_failed_status_refresh(self):
        source = DASHBOARD.read_text(encoding="utf-8")
        show = re.search(r"^function showDeployment\(value\) \{.*?\n}", source, re.S | re.M).group(0)
        load = re.search(r"^async function loadDeployment\(\) \{.*?\n}", source, re.S | re.M).group(0)
        click = re.search(r'^runServerButton.addEventListener\("click", async \(\) => \{.*?\n\}\);', source, re.S | re.M).group(0)
        script = """
const assert = require('node:assert/strict');
let click;
const runServerButton = { disabled: false, addEventListener: (event, callback) => { click = callback; } };
const projectSelect = { value: 'prj003', disabled: false };
const newProjectInput = { value: '', disabled: true };
const selectedProjectId = () => projectSelect.value;
const projectIsValid = () => true;
const reportProject = () => true;
const isNewProject = () => false;
const newProjectButton = { disabled: false };
const openApp = { hidden: true, removeAttribute: name => { delete openApp[name]; } };
const deploymentStatus = {};
const message = {};
let deployment = { project_id: 'prj003', status: 'stopped' };
let deploymentBusy = false;
let deploymentRequest = 0;
let resolveStatus, rejectStatus;
const requests = [];
const running = { project_id: 'prj003', status: 'running', url: 'http://localhost:9001/' };
const stopped = { project_id: 'prj003', status: 'stopped', url: running.url };
async function apiFetch(url, options) {
  requests.push(url);
  if (url.endsWith('/start')) return { json: async () => running };
  if (url.endsWith('/stop')) return { json: async () => stopped };
  return new Promise((resolve, reject) => { resolveStatus = resolve; rejectStatus = reject; });
}
""" + show + load + click + """
(async () => {
  const starting = click();
  for (let i = 0; i < 10; i++) await Promise.resolve();
  // Start succeeded, but the follow-up GET is still pending.
  assert.equal(runServerButton.disabled, false);
  assert.equal(runServerButton.textContent, 'Stop server');
  assert.equal(openApp.hidden, false);
  assert.equal(openApp.href, running.url);
  rejectStatus(new Error('Temporary status failure'));
  await starting;
  assert.equal(runServerButton.disabled, false);
  assert.equal(runServerButton.textContent, 'Stop server');
  const stopping = click();
  for (let i = 0; i < 10; i++) await Promise.resolve();
  assert.ok(requests.includes('/deployments/stop'));
  assert.equal(runServerButton.disabled, false);
  assert.equal(runServerButton.textContent, 'Run server');
  resolveStatus({ json: async () => stopped });
  await stopping;
  assert.equal(openApp.hidden, true);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for page script checks")
    def test_frequency_switch_disables_unused_time_validation(self):
        source = DASHBOARD.read_text(encoding="utf-8")
        function = re.search(r"^function updateScheduleFields\(\) \{.*?\n}", source, re.S | re.M).group(0)
        script = """
const assert = require('node:assert/strict');
const frequencyInput = { value: '10' };
const elements = {
  'schedule-time-field': {},
  'schedule-day-field': {},
  'schedule-time': { value: '09:00', disabled: true },
};
const document = { getElementById: id => elements[id] };
""" + function + """
updateScheduleFields();
assert.equal(elements['schedule-time'].disabled, true);
frequencyInput.value = 'daily';
updateScheduleFields();
assert.equal(elements['schedule-time'].disabled, false);
assert.equal(elements['schedule-time-field'].hidden, false);
elements['schedule-time'].value = '';
for (const frequency of ['hourly', '1', '5', '10', '15', '30']) {
  frequencyInput.value = frequency;
  updateScheduleFields();
  assert.equal(elements['schedule-time'].disabled, true);
  assert.equal(elements['schedule-time-field'].hidden, true);
}
frequencyInput.value = 'weekly';
updateScheduleFields();
assert.equal(elements['schedule-time'].disabled, false);
assert.equal(elements['schedule-time-field'].hidden, false);
assert.equal(elements['schedule-day-field'].hidden, false);
assert.equal(elements['schedule-time'].value, '');
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
