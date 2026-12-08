// The spec files a failing kit hygiene gate names, so run-e2e.sh can leave out only those instead of the whole run
// (inside the Playwright image: node, no python3 there).
//
//   node gate-offenders.cjs offenders <gate's JSON report> <unit config> <work> <spec directory>...
//     One "<path relative to work><TAB><reason>" line per spec file the gate's failures name. Exit 0 only when EVERY
//     failure of the report names files and every one is a spec file (*.spec.ts|js|mjs|cjs|mts, a regular file) below
//     one of the spec directories (the shared suites and the project's specs of the work copy): those can be left out.
//     Anything else - a failure that names no file (the confinement tests), a kit helper, the shop config, a spec
//     helper, a file outside the directories, an error outside a test, an unreadable report, more than MAX files - is
//     exit 1 with the reason on stderr: the run stops as before.
//   node gate-offenders.cjs records <report inbox> <work>        (stdin: the offenders lines)
//     One record per left-out spec in the unified reporter's inbox (excluded-<n>.json, the framework's playwright-test
//     record), outcome `excluded` with the reason, so the run report lists it.
//
// The gate's tests report offenders as Playwright's expect(offenders).toEqual([]) diff: one `+   "<file>[:<line>] ..."`
// line each, the file relative to the kit, to the unit tests' root or absolute.
'use strict';
const fs = require('fs');
const path = require('path');

const MAX = 20;
const SPEC = /\.spec\.(ts|js|mjs|cjs|mts)$/;
const ANSI = /\x1b\[[0-9;]*m/g;

function stop(why) {
  process.stderr.write(`gate-offenders: ${why}\n`);
  process.exit(1);
}

function real(p) {
  try {
    return fs.realpathSync(p);
  } catch (error) {
    return null;
  }
}

function inside(dir, p) {
  return p === dir || p.startsWith(dir + path.sep);
}

/** The offender strings of a failure message: the "+" lines of an expected-empty array diff. */
function listed(message) {
  const out = [];
  for (const line of message.replace(ANSI, '').split('\n')) {
    const m = /^\+\s+("(?:[^"\\]|\\.)*"),?\s*$/.exec(line);
    if (!m) continue;
    try {
      out.push(JSON.parse(m[1]));
    } catch (error) {
      return [];
    }
  }
  return out;
}

/** The existing file an offender names (whole, or before ":<line>" / ": " / a space), against the bases. */
function fileOf(offender, bases) {
  const candidates = [offender, offender.replace(/:\d+(\s.*)?$/, ''), offender.replace(/: .*$/, ''), offender.split(' ')[0]];
  for (const c of candidates) {
    for (const base of path.isAbsolute(c) ? [''] : bases) {
      const p = real(path.resolve(base || '/', c));
      if (!p || !fs.statSync(p).isFile()) continue;
      const rest = offender.slice(c.length);
      const at = /^:(\d+)\s*(.*)$/.exec(rest);
      return { file: p, detail: at ? `line ${at[1]}${at[2] ? `: ${at[2]}` : ''}` : rest.replace(/^[:\s]+/, '') };
    }
  }
  return null;
}

function tests(suite, out = []) {
  for (const spec of suite.specs || []) {
    for (const test of spec.tests || []) out.push({ title: spec.title, results: test.results || [] });
  }
  for (const child of suite.suites || []) tests(child, out);
  return out;
}

function offenders(argv) {
  const [reportFile, unitConfig, work, ...dirs] = argv;
  if (!reportFile || !unitConfig || !work || dirs.length === 0) stop('usage: offenders <report> <unit config> <work> <spec dir>...');
  let report;
  try {
    report = JSON.parse(fs.readFileSync(reportFile, 'utf8'));
  } catch (error) {
    stop(`the gate wrote no readable report (${error.message})`);
  }
  if ((report.errors || []).length) stop('the gate failed outside its tests (a file could not be loaded)');
  const workReal = real(work);
  const specDirs = dirs.map(real).filter(Boolean);
  if (!workReal || specDirs.some((d) => !inside(workReal, d))) stop('the spec directories must lie in the work copy');
  const bases = [path.dirname(unitConfig), (report.config || {}).rootDir, work].filter(Boolean);
  const found = new Map();
  let failures = 0;
  for (const t of tests({ suites: report.suites || [] })) {
    const final = t.results[t.results.length - 1];
    if (!final || final.status === 'passed' || final.status === 'skipped') continue;
    failures += 1;
    const names = (final.errors || []).flatMap((e) => listed(String(e.message || '')));
    if (names.length === 0) stop(`"${t.title}" failed without naming a file`);
    for (const name of names) {
      const hit = fileOf(name, bases);
      if (!hit || !SPEC.test(hit.file) || !specDirs.some((d) => inside(d, hit.file))) {
        stop(`"${t.title}" names ${JSON.stringify(name.slice(0, 200))}, not a spec file of the shared suites or the project's specs`);
      }
      const reason = `${t.title}${hit.detail ? ` (${hit.detail})` : ''}`.replace(/[\t\r\n]+/g, ' ').slice(0, 300);
      const reasons = found.get(hit.file) || [];
      if (!reasons.includes(reason)) reasons.push(reason);
      found.set(hit.file, reasons);
    }
  }
  if (failures === 0) stop('the gate failed, but its report has no failed test');
  if (found.size > MAX) stop(`the gate names ${found.size} spec files (more than ${MAX}): the kit or its rules, not a spec, is wrong`);
  for (const [file, reasons] of found) {
    process.stdout.write(`${path.relative(workReal, file)}\t${reasons.join('; ').slice(0, 600)}\n`);
  }
}

function records(argv) {
  const [inbox, work] = argv;
  if (!inbox || !work) stop('usage: records <inbox> <work>');
  fs.mkdirSync(inbox, { recursive: true, mode: 0o700 });
  const started = new Date().toISOString();
  let n = 0;
  for (const line of fs.readFileSync(0, 'utf8').split('\n')) {
    const tab = line.indexOf('\t');
    if (tab < 1) continue;
    const file = line.slice(0, tab);
    const reason = `left out of this run by the kit hygiene gate: ${line.slice(tab + 1)}`;
    n += 1;
    const record = {
      title: `excluded by the kit hygiene gate: ${file}`,
      file,
      absFile: path.join(work, file),
      line: 1,
      tags: [],
      annotations: [{ type: 'excluded', description: reason }],
      expectedStatus: 'skipped',
      project: '',
      multiProject: false,
      results: [{ status: 'skipped', duration: 0, startTime: started, retry: 0, errors: [], steps: [], annotations: [], attachments: [] }],
    };
    fs.writeFileSync(path.join(inbox, `excluded-${n}.json`), JSON.stringify(record), { mode: 0o600 });
  }
}

const [command, ...rest] = process.argv.slice(2);
if (command === 'offenders') offenders(rest);
else if (command === 'records') records(rest);
else stop('usage: gate-offenders.cjs offenders|records ...');
