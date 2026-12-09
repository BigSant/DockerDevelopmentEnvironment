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

const VOLATILE = new Set(['HOSTNAME', 'PWD', 'OLDPWD', 'SHLVL', '_', 'TERM', 'COLUMNS', 'LINES']);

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

const [command, mode, ...paths] = process.argv.slice(2);
if (command !== 'key' || !mode) {
  process.stderr.write('usage: node gate-cache.cjs key <mode> <path>...\n');
  process.exit(2);
}
const hash = crypto.createHash('sha256');
hash.update(`mode ${mode}\0node ${process.version}\0`);
hash.update(playwrightPackage());
hash.update('\0');
for (const p of paths) {
  hash.update(`input ${p}\0`);
  addTree(hash, p, '');
}
for (const name of Object.keys(process.env).filter((n) => !VOLATILE.has(n)).sort()) {
  hash.update(`env ${name}=${process.env[name]}\0`);
}
process.stdout.write(`${hash.digest('hex')}\n`);
