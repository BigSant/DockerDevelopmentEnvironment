# Setup

One shared checkout that builds and runs an isolated Docker stack per PHP project; projects keep only their settings and sources.

## Language

**Database client**:
Setup's single way of talking to a project's database from the host: it runs SQL, loads a dump and dumps data, choosing the account and the installed client itself.
_Avoid_: DB adapter, mysql_query, database port

**Load**:
Putting data into a project database from a dump, a data set or fixtures as one locked, pre-checked run; a dump or data-set load is followed by the after-load steps (pending migrations, shop policy, schema report).
_Avoid_: import (when a data set or fixtures are meant), restore

**Deploy attempt**:
One deploy as its caller (AI OS) names it with `DEPLOY_ATTEMPT`: refused when the environment knows the id already, recorded in the history entries it causes, and described stage by stage in its attempt file for `make deploy-status`.
_Avoid_: deploy run (the CI job), request (the caller's dispatch)

**Deploy script**:
A project's shell script that a deploy runs at a fixed phase (`config/deploy/build|after-rsync|after-deploy/<common or ENV>/NNN-name.sh`, in name order, every deploy); it must be safe to run again. What the code needs on a deploy (the application cache, OPcache, CSS/JS versions) is done by these scripts, never by setup (module upgrades are no deploy step); they decide from the `DEPLOY_*` values and the project variables.
_Avoid_: hook (the single `build.sh` / `after-rsync.sh` of earlier setups), migration (runs once, recorded)

**Script migration**:
A one-time shell script of the environment repository (`scripts/migrations/<YYYYMMDDHHMMSS>-<name>.sh`) that setup runs once per environment, on a deploy and after a database load, and records in `setup_script_migrations`; `<name>.rollback.sh` undoes it on a rollback.
_Avoid_: deploy script (runs every deploy), hook

**E2e runner**:
setup's way to run a project's e2e tests through the shared test framework in ENV=test: `make autotest-prepare` / `make autotest-e2e` on a developer machine, `run-e2e.sh --server-ops-session` in a Server OPS test session, `make e2e url=` against STAGE/LIVE. A project gets it by having no `config/playwright/` of its own; it keeps only its shop overlay (`tests/playwright/shop.ts`), its own specs (`tests/playwright/specs/`), its `tests/playwright/tf.config.ts` and its test data SQL; `make autotest-check` checks them offline, and the generic ENV=test SQL (shop open, test accounts, the `autotest_gate` user) is setup's profile `after-import/test/`.
_Avoid_: autotest scripts (the copies projects used to carry), bin/autotest-*

**Shared test framework**:
The test-framework repository, a git submodule at `app/tests/test-framework` (next to `app/tests/playwright`), the only thing the e2e runner runs. Its runner contract (`runner/contract.json`, `tf-runner/1`, setup capability `test-framework-v2`) tells setup the config (the project's `tf.config.ts`, else the kit's), the unit gates, run-target and the unified reporter; without the contract, setup refuses the run. It is mounted read-only at `/e2e/framework` and copied next to the project's tests (`<work>/playwright`, `<work>/test-framework`) so the project's `@tf/*` paths resolve; the project's manifest `tests/project.json` goes next to them as `<work>/project.json`, where the framework's kit reads it, and a developer's run gets the facts `make autotest-prepare` measured (`tf facts`) as `TF_FACTS`.
_Avoid_: kit (one folder of it), new framework (it has a name), `tests/playwright/framework` (the old framework, no longer run)

**Outside-service simulator**:
ENV=test's `mock` service (WireMock): always in ENV=test unless `MOCKS=off`: the outside hosts of the test-framework stub sets the project names in `tests/project.json` and of every set of the project's `tests/mocks/` (the same name merged, the project's winning) answer inside the test network, for PHP, cron, after-load and tests, with a throwaway CA only ENV=test's PHP trusts; what nobody stubbed is reported after `make e2e`.
_Avoid_: mock server (too vague), fake gateway

**Deploy target**:
Where a release's files go: this machine, or a server reached over ssh (`DEPLOY_SSH`); the containers' Docker daemon is a separate setting (`DEPLOY_CONTEXT`). A files target (`DEPLOY_MODE=files`) takes the code files only: no container runs there and setup manages no database there.
_Avoid_: remote (the git origin), server (when this machine is meant), Docker context
