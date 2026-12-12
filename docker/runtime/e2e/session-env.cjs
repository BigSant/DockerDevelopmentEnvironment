// Round 6: the environment a Server OPS test session gives the suite, built INSIDE the container,
// because no host step (make autotest-prepare) runs there. Run by run-e2e.sh --server-ops-session:
//   node session-env.cjs <mysql2 module directory ...>
// Reads the ENV=test database as 'autotest_gate' (after-import/test/020-e2e-gate.sql: read-only,
// SELECT on the test schema only, no password) at the Compose service `database`, and prints KEY=VALUE
// lines for load_autotest_env:
//   AUTOTEST_DB_*        the gate account and the ONE *_test schema it can see;
//   BO_USER / FO_USER    the first active SuperAdmin employee / active customer with an address, both
//                        dev-set accounts (<x>@example.test); BO_PASSWORD / FO_PASSWORD = the dev data
//                        set's documented password (setup database_dataset.DEV_PASSWORD, not a secret);
//   AUTOTEST_TIE_MARKER  that customer's lastname, set to a fresh random marker by after-import/test 010 on every
//                        load (which also gives it the gdpr module's mandatory approvals and clears the employee's
//                        2FA token); a session's make autotest-prepare sets another of the same shape and keeps the
//                        password, so a run without its results (a later prepare stopped) still reads the accounts;
//   AUTOTEST_WEB_ADDRESSES  what the tested host resolves to from here (a measurement in this container,
//                        NOT a host attestation - in a session the isolation is setup-server's).
// Any doubt (no or two schemas, a non-dev account, no marker) => exit 1 with the reason; prints no password.
'use strict';
const dns = require('dns');
const path = require('path');

const DEV_PASSWORD = 'dev12345';
const DEV_EMAIL = /^[A-Za-z0-9._%+-]+@example\.test$/;
const MARKER = /^Autotest[a-p]{16}$/;

function loadMysql(dirs) {
  for (const d of dirs) {
    try {
      return require(require.resolve('mysql2/promise', { paths: [d] }));
    } catch {
      /* next */
    }
  }
  throw new Error(`mysql2 is not installed in ${dirs.join(' or ')} (make e2e-install of tests/playwright/package-lock.json)`);
}

// The shop's host: a network alias of nginx-proxy on the session network. Retried for a while (a restarting container is
// briefly off the network); then a clear reason - a name Docker's resolver does not know answers EAI_AGAIN on an
// internal network, which says nothing about the database.
async function shopAddresses(host) {
  const wait = Number(process.env.AUTOTEST_SESSION_DNS_WAIT ?? 30);
  const until = Date.now() + Math.max(0, wait) * 1000;
  for (;;) {
    try {
      return (await dns.promises.lookup(host, { all: true })).map((a) => a.address);
    } catch (e) {
      if (Date.now() >= until) {
        throw new Error(`the shop's host ${host} does not resolve in this container (${e.code || e.message}) after ${wait}s: ` +
          'nginx-proxy is not running in the session or not on its network (its alias is the shop\'s DOMAIN); ' +
          'the test database was read and is as 010/020 leave it');
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  }
}

async function main(dirs) {
  const base = process.env.BASE_URL || '';
  const host = new URL(base).hostname;
  if (!/^[a-z0-9-]+(\.[a-z0-9-]+)*\.test\.local$/.test(host)) throw new Error(`BASE_URL host "${host}" is not a *.test.local host`);
  const mysql = loadMysql(dirs);
  const conn = await mysql.createConnection({ host: 'database', port: 3306, user: 'autotest_gate', password: '', connectTimeout: 10000 });
  try {
    const [dbs] = await conn.query('SHOW DATABASES');
    const names = dbs.map((r) => String(Object.values(r)[0])).filter((n) => !['information_schema', 'performance_schema'].includes(n));
    if (names.length !== 1 || !/^[A-Za-z0-9_]+_test$/.test(names[0])) throw new Error(`the gate account sees ${JSON.stringify(names)}, not exactly one *_test schema`);
    const db = names[0];
    const prefix = process.env.AUTOTEST_DB_PREFIX || 'ps_';
    if (!/^[A-Za-z0-9_]+$/.test(prefix)) throw new Error('invalid test database prefix');
    const q = async (sql) => (await conn.query(sql))[0];
    const [optional] = await q(`SELECT
      (SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='${db}' AND TABLE_NAME='${prefix}employee'
        AND COLUMN_NAME='gatoken') AS tokenColumn,
      (SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='${db}'
        AND TABLE_NAME IN ('${prefix}gdpr_approval','${prefix}gdpr_approval_shop','${prefix}gdpr_approval_customer')) AS gdprTables`);
    const gdprTables = Number(optional.gdprTables);
    if (![0, 3].includes(gdprTables)) throw new Error('incomplete GDPR approval schema');
    const token = Number(optional.tokenColumn) === 0 ? 'NULL AS gatoken' : 'gatoken';
    const bo = await q(`SELECT email, ${token}, id_lang FROM \`${db}\`.\`${prefix}employee\` WHERE active = 1 AND id_profile = 1 ORDER BY id_employee LIMIT 1`);
    // The employees 010 added to the pool: employee<id>@example.test addresses (a seeded test employee keeps its own).
    const boExtra = await q(`SELECT id_employee, email, ${token}, id_lang FROM \`${db}\`.\`${prefix}employee\` WHERE active = 1 AND id_profile = 1
      AND email = CONCAT('employee', id_employee, '@example.test') ORDER BY id_employee LIMIT 8`);
    const fo = await q(`SELECT c.id_customer, c.email, c.lastname FROM \`${db}\`.\`${prefix}customer\` c WHERE c.active = 1 AND c.is_guest = 0 AND c.deleted = 0
      AND EXISTS (SELECT 1 FROM \`${db}\`.\`${prefix}address\` a WHERE a.id_customer = c.id_customer AND a.deleted = 0) ORDER BY c.id_customer LIMIT 8`);
    const boEmail = String(bo[0]?.email ?? '');
    const foEmail = String(fo[0]?.email ?? '');
    const marker = String(fo[0]?.lastname ?? '');
    if (!DEV_EMAIL.test(boEmail) || !DEV_EMAIL.test(foEmail)) throw new Error('the BO or FO test account is not a dev-set @example.test account');
    if (!MARKER.test(marker)) throw new Error('the FO test customer carries no tie marker - after-import/test 010-e2e-session-accounts.sql did not run on this database');
    // The same accounts 010 made usable (round 8): a 2FA token blocks the BO login; a missing mandatory gdpr
    // approval redirects every page of the logged-in customer to module/gdpr/privacy (no identity form, no tie).
    if (String(bo[0]?.gatoken ?? '') !== '') throw new Error('the BO test employee has a Google Authenticator token - 010-e2e-session-accounts.sql did not clear it');
    const missingGdpr = async (id) => {
      if (!gdprTables) return 0;
      const [{ missing }] = await q(`SELECT COUNT(*) AS missing FROM \`${db}\`.\`${prefix}gdpr_approval\` ga
        JOIN \`${db}\`.\`${prefix}gdpr_approval_shop\` gas ON gas.id_gdpr_approval = ga.id_gdpr_approval
        WHERE ga.is_mandatory = 1 AND ga.type = 'default' AND NOT EXISTS (SELECT 1 FROM \`${db}\`.\`${prefix}gdpr_approval_customer\` x
          WHERE x.id_gdpr_approval = ga.id_gdpr_approval AND x.id_customer = ${Number(id)})`);
      return Number(missing);
    };
    const missing = await missingGdpr(fo[0].id_customer);
    if (missing !== 0) throw new Error(`the FO test customer lacks ${missing} mandatory gdpr approval(s) - the shop would send it to module/gdpr/privacy (010-e2e-session-accounts.sql)`);
    // Pool accounts share the session password only with the address 010 gave them (customer<id>@example.test): a
    // seeded test account of its own (a project's checkout customer) has its own password.
    const shopperPool = [foEmail];
    for (const candidate of fo.slice(1)) {
      const email = String(candidate?.email ?? '');
      if (DEV_EMAIL.test(email) && email === `customer${Number(candidate.id_customer)}@example.test`
        && (await missingGdpr(candidate.id_customer)) === 0) shopperPool.push(email);
    }
    // ... and the employees that sign in like the primary one: no 2FA token, the same language.
    const boPool = [boEmail];
    for (const candidate of boExtra) {
      const email = String(candidate?.email ?? '');
      if (email !== boEmail && DEV_EMAIL.test(email) && email === `employee${Number(candidate.id_employee)}@example.test` && String(candidate?.gatoken ?? '') === ''
        && String(candidate?.id_lang) === String(bo[0]?.id_lang) && boPool.length < 8) boPool.push(email);
    }
    const addrs = await shopAddresses(host);
    // The outside-service simulator (setup's mock service, unless MOCKS=off): its address on the session network,
    // and every mocked host must resolve to exactly that address (a network alias of the mock container, nothing else).
    const mockHosts = String(process.env.AUTOTEST_MOCK_HOSTS || '').split(',').filter(Boolean);
    let mockAddrs = [];
    if (mockHosts.length) {
      const lookupAll = async (name) => [...new Set((await dns.promises.lookup(name, { all: true })).map((a) => a.address))].sort();
      const adminHost = String(process.env.AUTOTEST_MOCK_ADMIN || '').replace(/^https?:\/\//, '').split(/[:/]/)[0];
      if (!/^[a-z0-9-]+$/.test(adminHost)) throw new Error(`AUTOTEST_MOCK_ADMIN "${process.env.AUTOTEST_MOCK_ADMIN || ''}" does not name the mock service`);
      mockAddrs = await lookupAll(adminHost);
      const isPrivate = (a) => /^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)/.test(a);
      if (!mockAddrs.length || !mockAddrs.every(isPrivate)) throw new Error(`the mock service resolves to ${JSON.stringify(mockAddrs)}, not a private address of the session network`);
      for (const name of mockHosts) {
        const got = await lookupAll(name);
        if (got.join(',') !== mockAddrs.join(',')) throw new Error(`mocked host ${name} resolves to ${JSON.stringify(got)}, not the mock container ${JSON.stringify(mockAddrs)}`);
      }
    }
    // Mailpit's HTTP API (a test reads the e-mails the shop sent): its address on the session network, private only.
    let mailAddrs = [];
    try {
      mailAddrs = [...new Set((await dns.promises.lookup('mailpit', { all: true })).map((a) => a.address))].sort();
    } catch { mailAddrs = []; }
    const privateAddr = (a) => /^(10\.|172\.(1[6-9]|2[0-9]|3[01])\.|192\.168\.)/.test(a);
    if (mailAddrs.length && !mailAddrs.every(privateAddr)) throw new Error(`mailpit resolves to ${JSON.stringify(mailAddrs)}, not a private address of the session network`);
    const out = {
      AUTOTEST_DB_HOST: 'database', AUTOTEST_DB_NAME: db, AUTOTEST_DB_USER: 'autotest_gate', AUTOTEST_DB_PASSWORD: '', AUTOTEST_DB_PREFIX: prefix,
      BO_USER: boEmail, BO_PASSWORD: DEV_PASSWORD, FO_USER: foEmail, FO_PASSWORD: DEV_PASSWORD,
      ...(shopperPool.length > 1 ? { AUTOTEST_SHOPPER_POOL: shopperPool.join(',') } : {}),
      ...(boPool.length > 1 ? { AUTOTEST_BO_POOL: boPool.join(',') } : {}),
      AUTOTEST_TIE_MARKER: marker, AUTOTEST_WEB_ADDRESSES: [...new Set(addrs)].join(','),
      ...(mockAddrs.length ? { AUTOTEST_MOCK_ADDRESSES: mockAddrs.join(',') } : {}),
      ...(mailAddrs.length ? { AUTOTEST_MAIL_API: 'mailpit:8025', AUTOTEST_MAIL_API_ADDRESSES: mailAddrs.join(',') } : {}),
    };
    process.stdout.write(Object.entries(out).map(([k, v]) => `${k}=${v}`).join('\n') + '\n');
  } finally {
    await conn.end().catch(() => undefined);
  }
}

main(process.argv.slice(2).length ? process.argv.slice(2) : [path.join('/e2e/tests', 'node_modules')]).catch((e) => {
  process.stderr.write(`session-env: ${e.message}\n`);
  process.exit(1);
});
