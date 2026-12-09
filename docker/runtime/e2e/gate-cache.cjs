// The key of a run's pre-run unit gates (inside the Playwright image: node, no python3 there), so run-e2e.sh can skip
// gates that already passed with exactly the same inputs in this data directory.
//
//   node gate-cache.cjs key <mode> <path>...
//     The SHA-256 (hex) of: the gate mode; this node's version; the Playwright package the `playwright` on PATH belongs
//     to (its package.json: the version, and with it the browsers); every file below each path (relative name, mode and
//     content; a missing path counts as missing); and the whole environment but the names that change with every
//     container (HOSTNAME, PWD, ...), values included - the isolation settings, the session's accounts, the contract's
//     gate lines (TF_GATE_LINES). Anything that differs gives another key: the gates then run again.
'use strict';
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const VOLATILE = new Set([
  'HOSTNAME', 'PWD', 'OLDPWD', 'SHLVL', '_', 'TERM', 'COLUMNS', 'LINES',
  'AUTOTEST_WORKERS', 'AUTOTEST_SHARD', 'AUTOTEST_RUN_ID', 'AUTOTEST_HOST_ATTESTATION',
  'PLAYWRIGHT_MEMORY', 'PLAYWRIGHT_CPUS', 'TF_REPORT_RUN_ID', 'TF_WORKERS', 'TF_SHARED_STATE_DIR',
]);

function addTree(hash, root, rel) {
  const full = rel ? path.join(root, rel) : root;
  let st;
  try {
    st = fs.lstatSync(full);
  } catch {
    hash.update(`missing ${root}/${rel}\0`);
    return;
  }
  if (st.isSymbolicLink()) {
    hash.update(`link ${rel} ${fs.readlinkSync(full)}\0`);
  } else if (st.isDirectory()) {
    for (const name of fs.readdirSync(full).sort()) addTree(hash, root, rel ? `${rel}/${name}` : name);
  } else if (st.isFile()) {
    hash.update(`file ${rel} ${(st.mode & 0o7777).toString(8)} ${st.size}\0`);
    hash.update(fs.readFileSync(full));
    hash.update('\0');
  }
}

/** The package.json of the Playwright that `playwright` on PATH runs (its real file's nearest one), else that file. */
function playwrightPackage() {
  for (const dir of (process.env.PATH || '').split(':').filter(Boolean)) {
    const bin = path.join(dir, 'playwright');
    if (!fs.existsSync(bin)) continue;
    const real = fs.realpathSync(bin);
    for (let d = path.dirname(real), i = 0; i < 6 && d !== path.dirname(d); d = path.dirname(d), i += 1) {
      const pkg = path.join(d, 'package.json');
      if (fs.existsSync(pkg)) return fs.readFileSync(pkg);
    }
    return fs.readFileSync(real);
  }
  return Buffer.from('no playwright on PATH');
}

function sha(fn) {
  const h = crypto.createHash('sha256');
  fn(h);
  return h.digest('hex');
}

function buildManifest(mode, paths) {
  const parts = {
    mode: sha((h) => h.update(`mode ${mode}\0node ${process.version}\0`)),
    playwright: sha((h) => h.update(playwrightPackage())),
  };
  for (const p of paths) {
    const label = path.basename(p) || p;
    const key = parts[`input:${label}`] ? `input:${p}` : `input:${label}`;
    parts[key] = sha((h) => {
      h.update(`input ${p}\0`);
      addTree(h, p, '');
    });
  }
  const envNames = Object.keys(process.env).filter((n) => !VOLATILE.has(n)).sort();
  const envHashes = {};
  for (const name of envNames) {
    envHashes[name] = sha((h) => h.update(`${name}=${process.env[name]}\0`)).slice(0, 12);
  }
  parts.env = sha((h) => {
    for (const name of envNames) h.update(`env ${name}=${process.env[name]}\0`);
  });
  const total = sha((h) => {
    h.update(`mode ${mode}\0node ${process.version}\0`);
    h.update(playwrightPackage());
    h.update('\0');
    for (const p of paths) {
      h.update(`input ${p}\0`);
      addTree(h, p, '');
    }
    for (const name of envNames) h.update(`env ${name}=${process.env[name]}\0`);
  });
  return { key: total, parts, env: envHashes };
}

const args = process.argv.slice(2);
const command = args[0];
if (command === 'key') {
  let i = 1;
  let manifestOut = null;
  if (args[i] === '--manifest' && args[i + 1]) {
    manifestOut = args[i + 1];
    i += 2;
  }
  const mode = args[i];
  const paths = args.slice(i + 1);
  if (!mode) {
    process.stderr.write('usage: node gate-cache.cjs key [--manifest <file>] <mode> <path>...\n');
    process.exit(2);
  }
  const manifest = buildManifest(mode, paths);
  if (manifestOut) fs.writeFileSync(manifestOut, JSON.stringify(manifest));
  process.stdout.write(`${manifest.key}\n`);
} else if (command === 'diff' && args[1] && args[2]) {
  const prev = JSON.parse(fs.readFileSync(args[1], 'utf8'));
  const cur = JSON.parse(fs.readFileSync(args[2], 'utf8'));
  const changed = [];
  const allParts = new Set([...Object.keys(prev.parts || {}), ...Object.keys(cur.parts || {})]);
  for (const name of [...allParts].sort()) {
    if (name === 'env') continue;
    if ((prev.parts || {})[name] !== (cur.parts || {})[name]) changed.push(name);
  }
  const allEnv = new Set([...Object.keys(prev.env || {}), ...Object.keys(cur.env || {})]);
  for (const name of [...allEnv].sort()) {
    if ((prev.env || {})[name] !== (cur.env || {})[name]) changed.push(`env:${name}`);
  }
  process.stdout.write(`${changed.join(', ') || 'unknown'}\n`);
} else {
  process.stderr.write('usage: node gate-cache.cjs key [--manifest <file>] <mode> <path>... | diff <prev.json> <cur.json>\n');
  process.exit(2);
}
