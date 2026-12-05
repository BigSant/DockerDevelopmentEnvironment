// Reads the shared test framework's runner contract (app/tests/test-framework/runner/contract.json, mounted read-only
// at /e2e/framework) for run-e2e.sh, inside the Playwright image (node, no python3 there):
//
//   node tf-contract.cjs <contract.json> <capability setup advertises>...
//
// Prints KEY=VALUE lines that run-e2e.sh PARSES (read_tf_contract in e2e-lib.sh; never sourced):
//   TF_CWD, TF_CONFIG, TF_PROJECT_CONFIG, TF_RUN_TARGET, TF_UNIT_CONFIG, TF_REPORTER, TF_LOCK  (paths inside the
//   framework, TF_PROJECT_CONFIG inside the project's tests), TF_REQUIRED (package names, space separated) and one
//   TF_GATE=<external|isolated><TAB><spec names, space separated><TAB><grep> line per unit gate, in the contract's order.
// Anything this setup does not know (another contract version, a capability it does not advertise, a path that leaves
// its directory, a name or pattern with unexpected characters) => the reason on stderr, exit 2.
'use strict';
const fs = require('fs');

const CONTRACT = 'tf-runner/1';
const PATH = /^[A-Za-z0-9_][A-Za-z0-9_.\/-]{0,199}$/;
const SPEC = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$/;
const PACKAGE = /^(@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]{0,99}$/;

function refuse(why) {
  process.stderr.write(`tf-contract: ${why}\n`);
  process.exit(2);
}

function relative(value, name, optional) {
  if ((value === undefined || value === '') && optional) return '';
  if (value === '.') return '.';
  if (typeof value !== 'string' || !PATH.test(value) || value.split('/').some((part) => part === '..' || part === '')) {
    refuse(`${name} must be a relative path inside its directory (letters, digits, _ . / -), got ${JSON.stringify(value)}`);
  }
  return value;
}

function gates(list, mode) {
  if (!Array.isArray(list) || list.length === 0) refuse(`e2e.unitGates.${mode} must list at least one gate`);
  return list.map((gate, index) => {
    const where = `e2e.unitGates.${mode}[${index}]`;
    if (!gate || !Array.isArray(gate.specs) || gate.specs.length === 0) refuse(`${where}.specs must list spec names`);
    for (const spec of gate.specs) {
      if (typeof spec !== 'string' || !SPEC.test(spec)) refuse(`${where}.specs: ${JSON.stringify(spec)} is not a spec name`);
    }
    const grep = gate.grep === undefined ? '' : gate.grep;
    if (typeof grep !== 'string' || grep.length > 1000 || /[\x00-\x1f\x7f]/.test(grep)) {
      refuse(`${where}.grep must be a pattern without control characters`);
    }
    return `TF_GATE=${mode}\t${gate.specs.join(' ')}\t${grep}`;
  });
}

function main(argv) {
  const [file, ...capabilities] = argv;
  if (!file) refuse('usage: tf-contract.cjs <contract.json> <capability>...');
  let data;
  try {
    data = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (error) {
    refuse(`${file} is not readable JSON (${error.message})`);
  }
  if (!data || data.contract !== CONTRACT) {
    refuse(`${file} is contract ${JSON.stringify(data && data.contract)}; this setup runs ${CONTRACT} only - update setup or the framework`);
  }
  if (typeof data.setupCapability !== 'string' || !capabilities.includes(data.setupCapability)) {
    refuse(`the framework needs setup capability ${JSON.stringify(data.setupCapability)}; this setup offers ${capabilities.join(' ') || 'none'} - update setup`);
  }
  const e2e = data.e2e || {};
  const dependencies = data.dependencies || {};
  const unitGates = e2e.unitGates || {};
  const required = dependencies.required === undefined ? [] : dependencies.required;
  if (!Array.isArray(required) || required.some((name) => typeof name !== 'string' || !PACKAGE.test(name))) {
    refuse('dependencies.required must list npm package names');
  }
  const lines = [
    `TF_CWD=${relative(e2e.cwd, 'e2e.cwd')}`,
    `TF_CONFIG=${relative(e2e.config, 'e2e.config')}`,
    `TF_PROJECT_CONFIG=${relative(e2e.projectConfig, 'e2e.projectConfig', true)}`,
    `TF_RUN_TARGET=${relative(e2e.runTarget, 'e2e.runTarget')}`,
    `TF_UNIT_CONFIG=${relative(e2e.unitConfig, 'e2e.unitConfig')}`,
    `TF_REPORTER=${relative(e2e.reporter, 'e2e.reporter')}`,
    `TF_LOCK=${relative(dependencies.lock, 'dependencies.lock', true)}`,
    `TF_REQUIRED=${required.join(' ')}`,
    ...gates(unitGates.external, 'external'),
    ...gates(unitGates.isolated, 'isolated'),
  ];
  process.stdout.write(lines.join('\n') + '\n');
}

main(process.argv.slice(2));
