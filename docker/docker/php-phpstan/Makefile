ENTRY_PATH=/usr/local/bin/entrypoint.sh
PROJECT_DIRECTORY=/var/www/html
# Host path to the project (for clickable links in the HTML report). Injected by
# docker-compose as HOST_PROJECT_PATH=${PROJECT_WEB_DIRECTORY}; falls back to the
# container path when run standalone.
HOST_PROJECT_PATH ?= /var/www/html
BASE_BRANCH ?= origin/main
# How many errors make phpstan ps= prints (the report has every one).
LIMIT ?= 200
# Where report-raw, dir-analysis and prestashop write report.json (make phpstan ps=: its own directory per release).
REPORT_DIR := $(or $(PHPSTAN_REPORT_DIR),/tmp/phpstan/cache)
DIR:=$(or $(wordlist 2, $(words $(MAKECMDGOALS)), $(MAKECMDGOALS)), $(dir))

dir-analysis:
ifndef DIR
	$(error DIR is required. Usage: make dir-analysis DIR=src/MyModule)
endif
	cd $(PROJECT_DIRECTORY) && $(ENTRY_PATH) --error-format=json $(PROJECT_DIRECTORY)/$(DIR) > $(REPORT_DIR)/report.json

baseline:
	cd $(PROJECT_DIRECTORY) && $(ENTRY_PATH) --generate-baseline=/tmp/phpstan/cache/phpstan-baseline.neon

report:
	$(MAKE) report-raw
	$(MAKE) report-html

report-raw:
	cd $(PROJECT_DIRECTORY) && $(ENTRY_PATH) --error-format=json > $(REPORT_DIR)/report.json

report-html:
	HOST_PROJECT_PATH=$(HOST_PROJECT_PATH) /usr/local/bin/generate-report.sh

git-analysis:
	@cd $(PROJECT_DIRECTORY) && \
	\
	echo "## Analyze only uncommitted changed PHP files (working tree vs HEAD)" && \
	changed_files=$$(GIT_DIR=$(PROJECT_DIRECTORY)/.git GIT_WORK_TREE=$(PROJECT_DIRECTORY) git diff --name-only --diff-filter=d HEAD 2>/dev/null | grep '\.php$$') && \
	if [ -z "$$changed_files" ]; then \
		echo "No changed PHP files found."; \
	else \
		echo "Analyzing changed files:"; \
		echo "$$changed_files" | tr ' ' '\n'; \
		$(ENTRY_PATH) --no-progress --error-format=table $$changed_files; \
	fi && \
	\
	echo "## Analyze only staged PHP files (pre-commit use)" && \
	staged_files=$$(GIT_DIR=$(PROJECT_DIRECTORY)/.git GIT_WORK_TREE=$(PROJECT_DIRECTORY) git diff --name-only --diff-filter=d --cached 2>/dev/null | grep '\.php$$') && \
	if [ -z "$$staged_files" ]; then \
		echo "No staged PHP files found."; \
	else \
		echo "Analyzing staged files:"; \
		echo "$$staged_files" | tr ' ' '\n'; \
		$(ENTRY_PATH) --no-progress --error-format=table $$staged_files; \
	fi && \
	\
	echo "## Analyze PHP files changed vs base branch (default: $(BASE_BRANCH))" && \
	branch_changed_files=$$(GIT_DIR=$(PROJECT_DIRECTORY)/.git GIT_WORK_TREE=$(PROJECT_DIRECTORY) git diff --name-only --diff-filter=d $(BASE_BRANCH)...HEAD 2>/dev/null | grep '\.php$$') && \
	if [ -z "$$branch_changed_files" ]; then \
		echo "No changed PHP files vs $(BASE_BRANCH) (branch may not exist or be up to date)."; \
	else \
		echo "Analyzing files changed vs $(BASE_BRANCH):"; \
		echo "$$branch_changed_files" | tr ' ' '\n'; \
		$(ENTRY_PATH) --no-progress --error-format=table $$branch_changed_files; \
	fi

# make phpstan ps=<version> (php-phpstan-ps): the whole configuration with that PrestaShop release as the core.
# report.json and report.html in data/phpstan/prestashop-<version>/, a summary here; PHPStan's exit status.
prestashop:
	@mkdir -p $(REPORT_DIR); status=0; \
	cd $(PROJECT_DIRECTORY) && $(ENTRY_PATH) --error-format=json --no-progress > $(REPORT_DIR)/report.json || status=$$?; \
	if ! jq -e .totals $(REPORT_DIR)/report.json > /dev/null 2>&1; then \
		cat $(REPORT_DIR)/report.json; echo '[error] PHPStan wrote no report'; exit 2; fi; \
	HOST_PROJECT_PATH=$(HOST_PROJECT_PATH) /usr/local/bin/generate-report.sh > /dev/null; \
	jq -r '.errors[] | "  " + .' $(REPORT_DIR)/report.json; \
	jq -r '.files | to_entries[] | .key as $$file | .value.messages[] | "  \($$file | sub("^$(PROJECT_DIRECTORY)/"; "")):\(.line) \(.message)"' \
		$(REPORT_DIR)/report.json | head -n $(LIMIT); \
	jq -r '"PHPStan against PrestaShop $(PHPSTAN_PS_VERSION): \(.totals.file_errors) errors in \(.files | length) files, \(.totals.errors) general errors (the first $(LIMIT) above)"' \
		$(REPORT_DIR)/report.json; \
	echo "[report] report.json, report.html in data/phpstan/prestashop-$(PHPSTAN_PS_VERSION)/ of the environment repository"; \
	exit $$status

git-action-analysis:
	cd $(PROJECT_DIRECTORY) && $(ENTRY_PATH) --no-progress --error-format=github

bitbucket-analysis:
	cd $(PROJECT_DIRECTORY) && $(ENTRY_PATH) --no-progress --error-format=table
