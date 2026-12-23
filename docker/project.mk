# Included by the identical Makefile distributed to every project.
SETUP_DIRECTORY ?= $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/..)
ENV ?= local
PROJECT_DIRECTORY ?= $(if $(filter app,$(notdir $(patsubst %/,%,$(dir $(PROJECT_DOCKER_DIRECTORY))))),$(abspath $(PROJECT_DOCKER_DIRECTORY)/../..),$(abspath $(PROJECT_DOCKER_DIRECTORY)/..))
PYTHON ?= python3
PROJECT_RUNNER := $(SETUP_DIRECTORY)/docker/project.py
.DEFAULT_GOAL := help
.PHONY: init doctor pull shell ide-init ide-refresh db-backup files-backup media-set db-pull files-pull media-pull translations-migration translations-migrate translations-base script-migration script-migrate script-rollback ssh db-prepare bootstrap test-init setup-info db-after-load
.PHONY: db-fixtures-plan db-fixtures-load setup-capabilities
# What this setup can do, for a project's workflow to probe before it trusts a deploy to it, running only setup:
#   make -s -f <setup>/docker/project.mk setup-capabilities                       what any project gets
#   make -s -f <setup>/docker/project.mk setup-capabilities PROJECT_DOCKER_DIRECTORY=<root>/app ENV=stage
# The second also says release-hardened-v1 when that environment isolates its deploys (RELEASE_ISOLATION=container,
# a target on this machine, Docker here); it reads the project's env files as data and runs none of its code.
SETUP_CAPABILITIES := deploy-attempt-v1 deploy-health-v1 deploy-status-v1 release-build-network-v1 test-session-v1 test-session-v2 test-session-v3 test-session-v4 test-session-v5 test-session-v6 test-session-v7 media-set-v1 media-set-v2 e2e-shop-source-v1 app-build-v1 deploy-scripts-v2 rollback-pipeline-v1 script-migrations-v1 autotest-v1 mock-v1 test-from-backup-v1 test-framework-v3 session-autotest-v1 session-report-v2 test-backup-kind-v1
setup-capabilities:
	@$(if $(PROJECT_DOCKER_DIRECTORY),$(RUN_PROJECT) $@,echo '$(SETUP_CAPABILITIES)')

image-prune:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(apply)),--apply,) $(if $(filter 1,$(cache)),--cache,)

.PHONY: app-prepare app-build image-prune db-restrict-grants db-monitor-user setup schema-resolve db-migrate db-rollback migration-draft db-dataset db-load test-prepare test-sync phpunit test release deploy-images deploy deploy-health deploy-status cron-reload tool-access pipeline-deploy pipeline-rollback deploy-variables module-pull
.PHONY: help check config up build down ps logs phpstan phpstan-baseline phpcs php-lint php-lint-baseline psalm psalm-baseline semgrep semgrep-baseline security-sqlmap e2e e2e-install autotest-prepare autotest-context autotest-e2e autotest-egress-probe autotest-check mock-status mock-reset doctrine doctrine-diff doctrine-build db-import db-import-plan schema-export schema-check schema-hook-install git-hooks restart composer npm cache-clear db-backup-prune runtime-info

# Quote each value as one shell argument, including paths with whitespace.
quote = '$(subst ','"'"',$(1))'
# A variable given on make's command line only, never one inherited from the environment: an exported url= or data=
# must not point make e2e at a real address, nor an exported dump= feed test-prepare.
given = $(if $(filter command line,$(origin $(1))),$($(1)),)
# --OPTION=VALUE of a command-line variable (one argument, so a value such as -foo is never read as an option).
option = $(if $(call given,$(2)),$(1)=$(call quote,$(call given,$(2))),)
RUN_PROJECT = $(PYTHON) $(call quote,$(PROJECT_RUNNER)) --docker-directory $(call quote,$(PROJECT_DOCKER_DIRECTORY)) --project-directory $(call quote,$(PROJECT_DIRECTORY)) --env $(call quote,$(ENV)) $(if $(filter undefined,$(origin PROFILES)),,--profiles $(call quote,$(PROFILES)))

help:
	@echo 'setup-capabilities: what this setup can do (deploy-attempt-v1, deploy-health-v1, ...), without a project'
	@echo 'setup: prepare this project from a clean clone (init, bootstrap + schema hook, build, app-prepare, up); the DB is left alone'
	@echo 'app-prepare: only the application step (profile files such as PS_RELEASE_PATHS into the code, then config/deploy/build.sh unless APP_BUILD=off); runs after build'
	@echo 'app-build [ENV=test]: run config/deploy/build.sh (front-end assets, cached) in app/public or in the ENV=test copy now'
	@echo 'bootstrap: prepare/check host, TLS and IDE; test-init: isolated test checkout and env'
	@echo 'db-backup [file=backup.sql.gz] [full=1]: export without the data of registry skip tables (full=1: all); setup-info: shared version'
	@echo 'files-backup ENV=stage|prod|<extra> [file=files.tar.gz]: BACKUP_FILE_PATHS of the server code tree into a tar.gz'
	@echo 'media-set ENV=prod|stage|<extra> [set=dev] [file=media.tar.gz]: the data set'"'"'s images, language packs and module uploads from the server; without database/data/<set>/ only MEDIA_SET_PATHS and DEPLOY_PROTECTED_PATHS (e.g. set=stage for test-prepare backup=)'
	@echo 'db-pull [from=prod|stage|<extra>] [full=1] [fresh=1] [import=1] [backup=1] [configure=1]: server backup over SSH'
	@echo 'files-pull [from=prod|stage|<extra>] [fresh=1] [extract=1] [configure=1]: a files backup of the server (BACKUP_FILE_PATHS)'
	@echo 'media-pull [from=prod|stage|<extra>] [configure=1]: the media set of the server, for test-prepare media='
	@echo 'translations-migration name=NAME: a migration of the module translations changed locally since the base'
	@echo 'translations-migrate [ENV=stage|prod] [dry=1]: apply pending translation migrations; translations-base: take the base again'
	@echo '        (newest registry backup; full=1 every table; fresh=1 a new one made now; asks for the server once)'
	@echo 'ssh [from=prod|stage|<extra>] [root=1|readonly=1] [cmd="…"] | host=1 [cmd="…"] | docker="ps -a" | access=1:'
	@echo '        php-fpm terminal or command on the server through setup-server (host=1 the server, docker= its containers)'
	@echo 'ide-init: prepare PhpStorm project settings; ide-refresh: refresh its private Compose file'
	@echo 'init / doctor: prepare local files / check readiness; pull: fetch external images; shell: PHP terminal'
	@echo 'check / config: validate / render shared sources without starting containers'
	@echo 'build: explicitly build images; up: start using existing images; down / ps / logs'
	@echo 'restart [service=php-fpm]: apply configuration; logs [service=database] [follow=1] [tail=100] [day=2026-10-14|today|yesterday]'
	@echo 'runtime-info: resolved cache/mail policy; cache-clear: clear application and PHP caches'
	@echo 'composer / npm [dir=themes/example/_dev] [cmd="install"]: run package tools in application sources'
	@echo 'db-backup-prune [apply=1]: preview / prune old backups'
	@echo 'image-prune [apply=1] [cache=1]: preview / remove unused outdated setup images (and build cache)'
	@echo 'phpstan / phpcs / psalm / e2e: run QA tools; ENV=local|test|stage|prod|<extra>; PROFILES= selects core only'
	@echo 'phpstan ps=<version> [cmd=...]: the same phpstan.neon with that PrestaShop release as the core (before an upgrade); report in data/phpstan/prestashop-<version>/'
	@echo 'php-lint [php=x.y] [paths="modules/mymodule"]: php -l and PHPCompatibility of config/php-lint/scope.txt for PHP_VERSION (or php=); report in .generated/php-lint/'
	@echo 'php-lint-baseline [php=x.y]: accept the current php-lint findings of that PHP version into config/php-lint/baseline.json, each needing a reason'
	@echo 'e2e [grep=RE] [grep_invert=RE] [files="a.spec.ts b.spec.ts:12"] [json=1] [storage_states="ROLE=/file.json ..."] [container=NAME] [memory=3072m] [run_env="AUTOTEST_WORKERS=2 ..."]: Playwright in ENV=test; json=1 adds data/playwright/report.json'
	@echo 'e2e [projects="candidate project project-alone"] [report=add|new] [framework_content=/dir]: Playwright projects; the unified run report (tf report); the framework'"'"'s spec directories from another commit'
	@echo 'e2e shard=i/N: Playwright'"'"'s shard i of N (--shard=i/N, N <= 64); report=new for the first shard, report=add for the others keeps one report'
	@echo 'e2e url=https://… [data=DIR] [...]: the same Playwright against a real address (STAGE/LIVE), on its own network'
	@echo 'e2e-install: npm ci of tests/playwright from its package-lock.json (cached by the lock file; the runs stay read-only)'
	@echo 'autotest-prepare: after make test-prepare, prove the ENV=test stack has no way out and give the framework fresh BO/FO accounts (setup e2e runner)'
	@echo 'autotest-e2e [args="tests/sanity --read-only"] [workers=N]: the framework suite in ENV=test, the stack checked before and after the run; workers=1..8 (default AUTOTEST_WORKERS_DEFAULT, ENV=test 3) sizes the Playwright container (PLAYWRIGHT_MEMORY/PLAYWRIGHT_CPUS) too'
	@echo 'autotest-e2e report=add [args=...]: add this run (e.g. the failed cases again) to the existing run report instead of starting a new one'
	@echo 'autotest-check: offline check of what the project owns for e2e (shop.ts, after-import SQL by its result, egress allowlist, module review); test-prepare runs it first'
	@echo 'autotest-egress-probe: read-only live proof that the running ENV=test stack has no way out'
	@echo 'mock-status ENV=test / mock-reset ENV=test: the outside-service simulator (always in ENV=test unless MOCKS=off): stub sets, hosts, unmatched requests; reset stubs, scenarios, journal'
	@echo 'psalm [cmd="taint THREADS=2"]: Psalm taint analysis (SQL, XSS, header, file, shell) of config/psalm/psalm.xml; report in .generated/psalm/'
	@echo 'psalm-baseline: accept the current taint findings into config/psalm/baseline.xml, each needing a reason comment'
	@echo 'semgrep [cmd="scan modules/mymodule"]: PrestaShop security rules (SQL, redirects, files, tokens, Smarty) on config/semgrep/scope.txt; report in .generated/semgrep/'
	@echo 'semgrep-baseline: accept the current semgrep findings into config/semgrep/baseline.yml, each needing a reason'
	@echo 'security-sqlmap [targets=FILE] [dry=1]: sqlmap against the isolated ENV=test shop only (config/security/sqlmap-targets.txt); report in .generated/test/data/sqlmap/'
	@echo 'phpstan-baseline / doctrine cmd=status: baseline and schema tools'
	@echo 'doctrine-build: build only the optional migration tool, independently of application PHP'
	@echo 'doctrine-diff [ref=HEAD]: generate a migration from committed schema to the local DB'
	@echo 'db-import-plan file=dump.sql: preview; db-import file=dump.sql: import then run SQL hooks'
	@echo 'db-fixtures-plan / db-fixtures-load set=local|test: preview / load common + selected SQL fixtures'
	@echo 'db-import file=dump.sql db-fixtures=local: append fixtures after the import hooks'
	@echo 'db-prepare ENV=test: start only the isolated database before importing test data'
	@echo 'db-after-load [ENV=…]: run config/after-load/common/*.php and config/after-load/<ENV>/*.php in php-fpm (after a load they run by themselves)'
	@echo 'db-restrict-grants: one-time: own database (+ DATABASE_EXTRA_SCHEMAS) privileges only, separate root password'
	@echo 'db-import file=dump.sql.gz backup=1: save a backup before importing a compressed dump'
	@echo 'db-import file=dump.sql skip=1: leave out the data of tables the registry marks skip (default: everything)'
	@echo 'schema-export / schema-check: export DB table definitions / compare with staged Git files'
	@echo 'schema-hook-install: pre-commit hook that exports the schema and stops a commit that changes it'
	@echo 'git-hooks: pre-commit (.gitignore, gitleaks and oxlint on staged changes, schema check, then bin/pre-commit) and pre-push (bin/pre-push) in this clone; fetches gitleaks and oxlint into .tools/'
	@echo 'schema-resolve: classify database tables the table registry does not know (include / drop)'
	@echo 'db-migrate [dry=1]: apply pending guarded migrations (database/migrations; dry=1 prints the SQL)'
	@echo 'migration-draft [name=short-name]: export the schema and draft the migrations from the last commit (no commit needed)'
	@echo 'db-rollback [steps=N|to=NAME|deployed=COMMIT] [dry=1]: run the rollback part of the latest applied migrations, newest first (deployed: those the deploys after that one applied)'
	@echo 'script-migration name=NAME: a one-time script scripts/migrations/<time>-NAME.sh and its .rollback.sh'
	@echo 'script-migrate [ENV=stage|prod] [dry=1]: run the pending one-time scripts once (php-fpm); dry=1 lists them'
	@echo 'script-rollback [steps=N|to=NAME|deployed=COMMIT] [dry=1]: run the .rollback.sh of the latest one-time scripts, newest first'
	@echo 'db-monitor-user: create/update the DB monitor account (performance_schema, sys, PROCESS only)'
	@echo 'db-dataset [set=dev]: rebuild the anonymised base data set from the local LIVE copy'
	@echo 'db-load [set=dev] [replace=1] [backup=1]: load schema + data set + fixtures, then the after-import sequence'
	@echo 'test-prepare [set=dev|dump=FILE|backup=FILE] [backup_kind=db-short|db] [media=FILE.tar.gz]: refresh the isolated ENV=test copy, load the data set (or import the dump, or a server backup; TEST_ANONYMIZE=off|contacts|full) into its DB and start it; media=: a media set (make media-set) extracted into the copy'
	@echo 'test-sync: refresh the ENV=test application copy from the working tree (PhpStorm runs it before tests)'
	@echo 'phpunit [module=NAME] [filter=PATTERN] [sync=0]: run PHPUnit suites in ENV=test only (e2e also runs there)'
	@echo 'test kind=KIND [area=] [module=] [asana=] [changed=BASE] [suite=] [case=] [report=add] [sync=0]: one check kind of the shared test framework'
	@echo '        (e2e unit-ts phpunit phpstan psalm-taint deps-audit exposed-files leaks smarty php-compat secrets duplicates migrations integrity) into the run report'
	@echo 'release ENV=stage|prod|<extra>: build images here from committed setup, write the image lock and release compose'
	@echo 'deploy-images ENV=stage|prod|<extra> [transfer=0]: load the release images into DEPLOY_CONTEXT and start them there'
	@echo 'deploy ENV=stage|prod|<extra> ref=TAG [backup=1] | rollback=1 [to=COMMIT] [vars="NAME=value ..."]: release the code, (back up), rsync, the after-rsync scripts, migrate, the after-deploy scripts (cache, OPcache: the project'"'"'s)'
	@echo 'deploy-health ENV=stage|prod|<extra> [attempt=ID] [rollback=1]: HTTP check of the deployed release (DEPLOY_HEALTH_*); a failure marks it failed'
	@echo 'deploy-status ENV=stage|prod|<extra> [attempt=ID] [field=live|code_reached|outcome] [fetch=1]: the deploy status JSON (read only)'
	@echo 'cron-reload [ENV=stage|prod|<extra>]: the running cron container takes config/cron/ now (checked, no restart)'
	@echo 'tool-access ENV=stage|prod|<extra>: the tool users and addresses setup-server keeps (tool-access/<env>/) to the server now'
	@echo 'module-pull ENV=stage|prod|<extra> name=MODULE: copy a module that exists only on the target into the shop checkout'
	@echo 'pipeline-deploy [ENV=stage|prod|<extra>]: the Bitbucket / GitHub Actions deploy step in the build root (REF, IMAGES, CRON, BACKUP, HEALTH, DEPLOY_ATTEMPT, DEPLOY_EXPECTED_LIVE; the project's own pipeline variables go to its scripts)'
	@echo 'pipeline-rollback [ENV=stage|prod|<extra>]: the rollback step: DB backup, the setup migrations of the later deploys undone, the code of REF (empty: the deploy before the last) again (REF, IMAGES)'
	@echo 'deploy-variables [ENV=stage|prod|<extra>] [from=FILE [replace=1]] [token=PATH] [names=1]: check / fill Bitbucket Deployment variables or GitHub environment secrets'

setup app-prepare app-build init doctor pull shell ide-refresh check config up build down ps phpstan-baseline psalm-baseline semgrep-baseline schema-export schema-check schema-hook-install git-hooks schema-resolve test-sync db-monitor-user bootstrap setup-info db-prepare db-restrict-grants cache-clear runtime-info doctrine-build db-after-load:
	@$(RUN_PROJECT) $@

restart:
	@$(RUN_PROJECT) $@ $(if $(service),--service $(call quote,$(service)),)

logs:
	@$(RUN_PROJECT) $@ $(if $(service),--service $(call quote,$(service)),) $(if $(filter 1,$(follow)),--follow,) $(if $(tail),--tail $(call quote,$(tail)),) $(if $(day),--day $(call quote,$(day)),)

composer npm:
	@$(RUN_PROJECT) $@ $(if $(cmd),--command $(call quote,$(cmd)),) $(if $(dir),--workdir $(call quote,$(dir)),)

db-migrate:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(dry)),--dry,)

migration-draft:
	@$(RUN_PROJECT) $@ $(if $(name),--name $(call quote,$(name)),)

db-rollback:
	@$(RUN_PROJECT) $@ $(if $(steps),--steps $(call quote,$(steps)),) $(if $(to),--to $(call quote,$(to)),) $(if $(deployed),--deployed $(call quote,$(deployed)),) $(if $(filter 1,$(dry)),--dry,)

db-backup-prune:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(apply)),--apply,)

ide-init:
	@$(RUN_PROJECT) $@ $(if $(IDE_DOCKER_SERVER),--docker-server $(call quote,$(IDE_DOCKER_SERVER)),) $(if $(IDE_CONFIG_DIRECTORY),--ide-config-directory $(call quote,$(IDE_CONFIG_DIRECTORY)),)

phpcs psalm semgrep doctrine:
	@$(RUN_PROJECT) $@ $(if $(cmd),--command $(call quote,$(cmd)),)

phpstan:
	@$(RUN_PROJECT) $@ $(if $(cmd),--command $(call quote,$(cmd)),) $(call option,--prestashop,ps)

php-lint php-lint-baseline:
	@$(RUN_PROJECT) $@ $(call option,--php,php) $(if $(filter php-lint,$@),$(call option,--paths,paths),)

security-sqlmap:
	@$(RUN_PROJECT) $@ $(if $(targets),--targets $(call quote,$(targets)),) $(if $(filter 1,$(dry)),--dry,)

e2e:
	@$(RUN_PROJECT) $@ $(call option,--command,cmd) $(call option,--grep,grep) $(call option,--grep-invert,grep_invert) $(call option,--files,files) $(if $(filter 1,$(call given,json)),--json,) $(call option,--url,url) $(call option,--storage-states,storage_states) $(call option,--data,data) $(call option,--container,container) $(call option,--memory,memory) $(call option,--cpus,cpus) $(call option,--run-env,run_env) $(call option,--report,report) $(call option,--projects,projects) $(call option,--framework-content,framework_content) $(call option,--shard,shard)

e2e-install:
	@$(RUN_PROJECT) $@ $(call option,--container,container)

# ENV=test's outside-service simulator (unless MOCKS=off): what it serves and what it was asked; a clean slate.
mock-status mock-reset:
	@$(RUN_PROJECT) $@

# Offline (no Docker, database or network): the project's e2e settings, egress allowlist, module review and
# after-import SQL by its result; make test-prepare runs it first.
autotest-check:
	@$(RUN_PROJECT) $@

# setup's e2e runner on a developer machine (docker/autotest): after make test-prepare, prove the ENV=test stack has no
# way out and give the framework fresh accounts (autotest-prepare); run the suite checked before and after (autotest-e2e).
AUTOTEST_RUN = AUTOTEST_PROJECT_ROOT=$(call quote,$(PROJECT_DOCKER_DIRECTORY)) SETUP_DIRECTORY=$(call quote,$(SETUP_DIRECTORY)) bash
autotest-prepare:
	@$(AUTOTEST_RUN) $(call quote,$(SETUP_DIRECTORY)/docker/autotest/autotest-prepare)

# What make autotest-prepare reads of setup's ENV=test (KEY=VALUE lines; a missing image stops it): project_autotest.
autotest-context:
	@$(RUN_PROJECT) $@

autotest-e2e:
	@AUTOTEST_REPORT=$(call quote,$(call given,report)) AUTOTEST_RUN_WORKERS=$(call quote,$(call given,workers)) $(AUTOTEST_RUN) $(call quote,$(SETUP_DIRECTORY)/docker/autotest/autotest-e2e) $(call given,args)

autotest-egress-probe:
	@$(AUTOTEST_RUN) $(call quote,$(SETUP_DIRECTORY)/docker/autotest/live-egress-probe.sh)

doctrine-diff:
	@$(RUN_PROJECT) $@ $(if $(ref),--ref $(call quote,$(ref)),)

db-import db-import-plan:
	$(if $(filter undefined,$(origin fixtures)),,$(error Use db-fixtures=SET instead of fixtures=SET))
	@$(RUN_PROJECT) $@ --dump $(call quote,$(file)) $(if $(filter 1,$(backup)),--backup,) $(if $(filter 1,$(skip)),--skip,) $(if $(filter undefined,$(origin db-fixtures)),,--db-fixtures $(call quote,$(db-fixtures)))

db-fixtures-plan db-fixtures-load:
	@$(RUN_PROJECT) $@ --db-fixtures $(call quote,$(set))

release:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(allow_dirty)),--allow-dirty,)

deploy:
	@$(RUN_PROJECT) $@ $(if $(ref),--release-ref $(call quote,$(ref)),) $(if $(filter 1,$(backup)),--backup,) $(if $(filter 1,$(rollback)),--rollback,) $(if $(filter command line,$(origin vars)),--deploy-variables $(call quote,$(vars)),) $(if $(to),--rollback-to $(call quote,$(to)),) $(if $(attempt),--attempt $(call quote,$(attempt)),)

deploy-health:
	@$(RUN_PROJECT) $@ $(if $(attempt),--attempt $(call quote,$(attempt)),) $(if $(filter 1,$(rollback)),--rollback,)

deploy-status:
	@$(RUN_PROJECT) $@ $(if $(attempt),--attempt $(call quote,$(attempt)),) $(if $(field),--field $(call quote,$(field)),) $(if $(filter 1,$(fetch)),--fetch,) $(if $(run_id),--run-id $(call quote,$(run_id)),) $(if $(run_attempt),--run-attempt $(call quote,$(run_attempt)),) $(if $(request_id),--request-id $(call quote,$(request_id)),) $(if $(operation),--operation $(call quote,$(operation)),)

pipeline-deploy pipeline-rollback:
	@$(RUN_PROJECT) $@

deploy-variables:
	@$(RUN_PROJECT) $@ $(if $(from),--from $(call quote,$(from)),) $(if $(filter 1,$(replace)),--replace,) $(if $(token),--token-file $(call quote,$(token)),) $(if $(filter 1,$(names)),--names,)

module-pull:
	@$(RUN_PROJECT) $@ --name $(call quote,$(name))

deploy-images:
	@$(RUN_PROJECT) $@ $(if $(filter 0,$(transfer)),--no-transfer,)

cron-reload:
	@$(RUN_PROJECT) $@

tool-access:
	@$(RUN_PROJECT) $@

test-prepare:
	$(if $(and $(set),$(call given,dump)),$(error Use set=NAME or dump=FILE, not both))
	$(if $(and $(set),$(call given,backup)),$(error Use set=NAME or backup=FILE, not both))
	@$(RUN_PROJECT) $@ $(if $(set),--set $(call quote,$(set)),) $(if $(filter command line,$(origin dump)),--dump=$(call quote,$(dump)),) $(if $(filter command line,$(origin backup)),--from-backup=$(call quote,$(backup)),) $(if $(filter command line,$(origin backup_kind)),--backup-kind=$(call quote,$(backup_kind)),) $(if $(media),--media=$(call quote,$(media)),)

# make test kind=<kind>: the shared test framework's check kinds (docker/project_test_kinds.py); a selection argument the
# kind does not take is refused. Command-line values only, never inherited ones (given).
test:
	@$(RUN_PROJECT) $@ $(call option,--kind,kind) $(call option,--area,area) $(call option,--module,module) $(call option,--asana,asana) $(call option,--changed,changed) $(call option,--suite,suite) $(call option,--case,case) $(call option,--report,report) $(call option,--report-dir,report_dir) $(call option,--workers,workers) $(if $(filter 0,$(call given,sync)),--no-sync,)

phpunit:
	@$(RUN_PROJECT) $@ $(if $(module),--module $(call quote,$(module)),) $(if $(filter),--filter $(call quote,$(filter)),) $(if $(filter 0,$(sync)),--no-sync,)

db-dataset:
	@$(RUN_PROJECT) $@ $(if $(set),--set $(call quote,$(set)),)

db-load:
	@$(RUN_PROJECT) $@ $(if $(set),--set $(call quote,$(set)),) $(if $(filter 1,$(replace)),--replace,) $(if $(filter 1,$(backup)),--backup,)

db-backup:
	@$(RUN_PROJECT) $@ $(if $(file),--output $(call quote,$(file)),) $(if $(filter 1,$(full)),--full,)

files-backup:
	@$(RUN_PROJECT) $@ $(if $(file),--output $(call quote,$(file)),)

media-set:
	@$(RUN_PROJECT) $@ $(if $(set),--set $(call quote,$(set)),) $(if $(file),--output $(call quote,$(file)),)

db-pull:
	@$(RUN_PROJECT) $@ $(if $(from),--from $(call quote,$(from)),) $(if $(filter 1,$(import)),--import,) $(if $(filter 1,$(backup)),--backup,) $(if $(filter 1,$(configure)),--configure,) $(if $(filter 1,$(full)),--full,) $(if $(filter 1,$(fresh)),--fresh,)

files-pull:
	@$(RUN_PROJECT) $@ $(if $(from),--from $(call quote,$(from)),) $(if $(filter 1,$(fresh)),--fresh,) $(if $(filter 1,$(extract)),--extract,) $(if $(filter 1,$(configure)),--configure,)

media-pull:
	@$(RUN_PROJECT) $@ $(if $(from),--from $(call quote,$(from)),) $(if $(filter 1,$(configure)),--configure,)

translations-migration:
	@$(RUN_PROJECT) $@ --name $(call quote,$(name))

translations-migrate:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(dry)),--dry,)

translations-base:
	@$(RUN_PROJECT) $@

script-migration:
	@$(RUN_PROJECT) $@ $(if $(name),--name $(call quote,$(name)),)

script-migrate:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(dry)),--dry,)

script-rollback:
	@$(RUN_PROJECT) $@ $(if $(steps),--steps $(call quote,$(steps)),) $(if $(to),--to $(call quote,$(to)),) $(if $(deployed),--deployed $(call quote,$(deployed)),) $(if $(filter 1,$(dry)),--dry,)

ssh:
	@$(RUN_PROJECT) $@ $(if $(from),--from $(call quote,$(from)),) $(if $(filter 1,$(root)),--root,) $(if $(filter 1,$(readonly)),--readonly,) $(if $(filter 1,$(host)),--host,) $(if $(filter 1,$(access)),--access,) $(if $(cmd),--command $(call quote,$(cmd)),) $(if $(docker),--docker $(call quote,$(docker)),)

test-init:
	@$(RUN_PROJECT) $@ $(if $(filter 1,$(refresh)),--refresh-test,)
