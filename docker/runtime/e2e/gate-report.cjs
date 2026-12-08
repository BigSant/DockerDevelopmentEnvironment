// The kit hygiene gate's own report for gate-offenders.cjs (run-e2e.sh tf_unit_gate, inside the Playwright image):
//   playwright test --config=<unit config> --reporter=line,/e2e/config/gate-report.cjs ...   with TF_GATE_JSON=<file>
// It writes the part of Playwright's JSON report gate-offenders.cjs reads (config.rootDir, errors, suites > specs >
// tests > results with status and error messages) to TF_GATE_JSON, a name only this reporter reads.
// Not Playwright's json reporter with PLAYWRIGHT_JSON_OUTPUT_FILE: the gate's unit tests start nested Playwright runs
// with the gate's environment, and that variable would send the children's own JSON reports into the gate's file
// (runTarget's "honours the caller JSON redirection", isolatedWiring's report), failing the gate on every run.
'use strict';

const fs = require('fs');

function results(test) {
  return test.results.map((r) => ({
    status: r.status,
    errors: (r.errors || []).map((e) => ({ message: String(e.message || e.value || '') })),
  }));
}

function suite(s) {
  return {
    title: s.title,
    specs: s.tests.map((t) => ({ title: t.title, tests: [{ results: results(t) }] })),
    suites: s.suites.map(suite),
  };
}

class GateReport {
  constructor() {
    this.file = process.env.TF_GATE_JSON || '';
    this.errors = [];
    this.root = null;
    this.rootDir = '';
  }

  printsToStdio() {
    return false;
  }

  onBegin(config, root) {
    this.rootDir = config.rootDir;
    this.root = root;
  }

  onError(error) {
    this.errors.push({ message: String(error.message || error.value || '') });
  }

  onEnd() {
    if (!this.file) return;
    const report = {
      config: { rootDir: this.rootDir },
      errors: this.errors,
      suites: this.root ? this.root.suites.map(suite) : [],
    };
    fs.writeFileSync(this.file, JSON.stringify(report));
  }
}

module.exports = GateReport;
