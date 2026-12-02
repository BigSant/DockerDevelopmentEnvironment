// Network probes of run-e2e.sh, run with the image's node (round 4 items 2 and 11). No dependencies.
//   node e2e-probe.cjs egress HOST:PORT... [--name NAME]   every target must NOT connect, NAME must NOT resolve
//   node e2e-probe.cjs dns NAME ADDRESS                    NAME must resolve to exactly ADDRESS
// Prints CLOSED / OPEN:<what> (egress) or MATCH / MISMATCH:<answer> (dns); exit 0 only on CLOSED / MATCH.
'use strict';
const net = require('net');
const dns = require('dns');

const tcp = (host, port) =>
  new Promise((resolve) => {
    const s = net.connect({ host, port: Number(port) });
    const t = setTimeout(() => (s.destroy(), resolve(null)), 4000);
    s.on('connect', () => (clearTimeout(t), s.destroy(), resolve(`OPEN:${host}:${port}`)));
    s.on('error', () => (clearTimeout(t), resolve(null)));
  });
const lookup = (name) =>
  new Promise((resolve) => {
    const t = setTimeout(() => resolve({ error: 'timeout' }), 4000);
    dns.lookup(name, { all: true }, (e, a) => (clearTimeout(t), resolve(e ? { error: e.code || e.message } : { addresses: a.map((x) => x.address) })));
  });

async function main(argv) {
  const [mode, ...rest] = argv;
  if (mode === 'egress') {
    const i = rest.indexOf('--name');
    const name = i >= 0 ? rest[i + 1] : null;
    const targets = (i >= 0 ? rest.slice(0, i) : rest).map((t) => {
      const m = /^\[?([^\]]+?)\]?:(\d{1,5})$/.exec(t);
      if (!m) throw new Error(`bad target ${t}`);
      return [m[1], m[2]];
    });
    if (!targets.length && !name) throw new Error('nothing to probe');
    const open = (await Promise.all([...targets.map(([h, p]) => tcp(h, p)), name ? lookup(name).then((r) => (r.addresses ? `OPEN:dns ${name}` : null)) : null])).filter(Boolean);
    console.log(open.length ? open.join(' ') : 'CLOSED');
    return open.length ? 1 : 0;
  }
  if (mode === 'dns') {
    const [name, want] = rest;
    if (!name || !want) throw new Error('dns NAME ADDRESS');
    const r = await lookup(name);
    const got = r.addresses ? [...new Set(r.addresses)].sort() : [];
    const ok = got.length === 1 && got[0] === want;
    console.log(ok ? 'MATCH' : `MISMATCH:${r.addresses ? got.join(',') : r.error}`);
    return ok ? 0 : 1;
  }
  throw new Error(`unknown mode ${mode}`);
}

main(process.argv.slice(2)).then(
  (code) => process.exit(code),
  (e) => (console.log(`ERROR:${e.message}`), process.exit(2)),
);
