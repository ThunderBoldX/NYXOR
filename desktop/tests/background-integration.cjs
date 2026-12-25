'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { setTimeout: delay } = require('node:timers/promises');
const { Engine } = require('../bridge.cjs');
const { clearPlan, engineRoot, launchBackground, readPlan, savePlan, writePlan } = require('../background.cjs');

const desktop = path.resolve(__dirname, '..');
const app = path.join(desktop, 'dist/win-unpacked/NYXOR.exe');
const workerExe = path.join(desktop, 'dist/win-unpacked/resources/engine/NYXOR.exe');
const base = path.resolve(desktop, '../.local');
fs.mkdirSync(base, { recursive: true });
const root = fs.mkdtempSync(path.join(base, 'background-test-'));
const directory = engineRoot(root, 'default');
const journal = path.join(directory, 'data', 'events.jsonl');
const workers = [];
const profiles = [{id:'default', identity:{authenticated:true, account:'test_channel'}}];

async function waitForExit(child, expected = 0) {
 child.ref();
 const [code] = await once(child, 'exit', { signal: AbortSignal.timeout(10000) });
 assert.equal(code, expected);
}

async function waitForFile(file) {
 const deadline = Date.now() + 12000;
 while (!fs.existsSync(file)) {
  assert(Date.now() < deadline, 'Missing ' + path.basename(file));
  await delay(100);
 }
}

async function verifyLogin() {
 const loginRoot = path.join(root, 'login');
 const userData = path.join(loginRoot, 'user-data');
 fs.mkdirSync(userData, { recursive: true });
 const secondProfile = '955f19b0-d033-4c2a-8272-922a3ea9ef12';
 const expectedProfiles = ['default', secondProfile];
 const plan = writePlan(userData, { ...savePlan(userData, expectedProfiles), suspended: true });
 const args = ['--smoke-dir=' + loginRoot];
 const launch = arg => spawn(app, [...args, arg], { windowsHide: true, stdio: 'ignore' });
 await waitForExit(launch('--autostart'));
 const startedPlan = readPlan(userData);
 assert.deepEqual(startedPlan.profiles, expectedProfiles);
 assert.notEqual(startedPlan.generation, plan.generation);
 assert(!startedPlan.suspended);
 for (const id of expectedProfiles) {
  await waitForFile(path.join(engineRoot(userData, id), 'locales'));
 }
 assert(!fs.existsSync(path.join(loginRoot, 'result.json')), 'Logon started the window flow');

 const openWindow = launch('--wait-for-update');
 try {
  const closed = waitForExit(openWindow);
  await waitForFile(path.join(loginRoot, 'ready.json'));
  const reopened = readPlan(userData);
  assert(reopened.suspended, 'Opening NYXOR cleared the persistent background mode');
  assert.deepEqual(reopened.profiles, expectedProfiles);
  await waitForExit(launch('--quit-for-update'));
  await closed;
 } finally {
  if (openWindow.exitCode === null && openWindow.signalCode === null) openWindow.kill();
 }
 console.log('Windows logon launches both saved profiles without opening the UI. Manual open preserves the mode.');
}

async function verify() {
 const engine = new Engine(workerExe, [directory]);
 try {
  assert((await engine.request({ action: 'snapshot' })).ok);
  const [cancelled] = await launchBackground(root, savePlan(root, ['default']), workerExe, app, profiles);
  workers.push(cancelled);
  clearPlan(root);
  await waitForExit(cancelled);
  assert(!fs.existsSync(journal), 'Cancelled worker wrote to the foreground profile');

  const [background] = await launchBackground(root, savePlan(root, ['default']), workerExe, app, profiles);
  workers.push(background);
  assert.equal(background.spawnargs[1], '--account=@test_channel');
  const exited = waitForExit(background, 2);
  await engine.stop();
  await exited;
  assert(!fs.existsSync(journal), 'Background worker wrote to the activity log');
  console.log('Packaged worker waits for the profile, respects cancellation and rejects missing login without logging it.');
 } finally {
  clearPlan(root);
  await engine.stop();
  for (const worker of workers) {
   if (worker.exitCode === null && worker.signalCode === null) worker.kill();
  }
 }
 await verifyLogin();
}
verify().catch(error => { console.error(error); process.exitCode = 1; });
