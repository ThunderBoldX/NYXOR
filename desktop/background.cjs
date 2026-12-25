'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { randomUUID } = require('node:crypto');

const PROFILE = /^(?:default|[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/;
const planPath = root => path.join(root, 'background.json');

function readPlan(root) {
 try {
  const plan = JSON.parse(fs.readFileSync(planPath(root), 'utf8'));
  if (Array.isArray(plan.profiles) && plan.profiles.length <= 20 &&
      new Set(plan.profiles).size === plan.profiles.length &&
      plan.profiles.every(id => PROFILE.test(id)) && PROFILE.test(plan.generation) &&
      plan.generation !== 'default') return plan;
 } catch (error) {
  if (error.code !== 'ENOENT') throw error;
 }
 return null;
}

function clearPlan(root) {
 try { fs.unlinkSync(planPath(root)); }
 catch (error) { if (error.code !== 'ENOENT') throw error; }
}

function writePlan(root, plan) {
 const temporary = path.join(root, randomUUID() + '.tmp');
 try {
  fs.writeFileSync(temporary, JSON.stringify(plan), { flag: 'wx' });
  fs.renameSync(temporary, planPath(root));
 } finally {
  fs.rmSync(temporary, { force: true });
 }
 return plan;
}

function savePlan(root, profiles) {
 return writePlan(root, { generation: randomUUID(), profiles });
}

function engineRoot(root, id) {
 if (typeof id !== 'string' || !PROFILE.test(id)) throw new Error('Invalid NYXOR profile');
 return path.join(id === 'default' ? root : path.join(root, 'accounts', id), 'engine');
}

function accountLabel(record) {
 const identity = record?.identity;
 const login = identity?.account;
 if (identity?.authenticated && typeof login === 'string' && /^[a-z0-9_]{1,25}$/i.test(login)) {
  return ['--account=@' + login];
 }
 return [];
}

async function launchBackground(root, plan, engine, appFile, profiles) {
 return Promise.all(plan.profiles.map(async id => {
  const record = profiles.find(profile => profile.id === id);
  const args = [...accountLabel(record), engineRoot(root, id), '--background', planPath(root), plan.generation, appFile, id];
  const worker = spawn(engine, args, {
   windowsHide: true, detached: true, stdio: 'ignore', cwd: path.dirname(engine),
  });
  await once(worker, 'spawn');
  worker.unref();
  return worker;
 }));
}

function syncStartShortcut(appData, executable, shell, visible) {
 const shortcut = path.join(appData, 'Microsoft', 'Windows', 'Start Menu', 'Programs', 'NYXOR.lnk');
 if (fs.existsSync(shortcut)) {
  if (visible) return;
  const target = shell.readShortcutLink(shortcut).target;
  if (path.resolve(target).toLowerCase() === path.resolve(executable).toLowerCase()) fs.unlinkSync(shortcut);
 } else if (visible) {
  fs.mkdirSync(path.dirname(shortcut), { recursive: true });
  shell.writeShortcutLink(shortcut, { target: executable, description: 'NYXOR' });
 }
}

module.exports = { readPlan, clearPlan, savePlan, writePlan, engineRoot, launchBackground, syncStartShortcut, accountLabel };
