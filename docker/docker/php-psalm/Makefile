# Psalm taint analysis (make psalm / make psalm-baseline in the environment repository run these targets).
ENTRY_PATH=/usr/local/bin/entrypoint.sh
CONFIG=/tmp/psalm/config
CACHE=/tmp/psalm/cache
REASONS=php /opt/psalm/baseline-reasons.php
# The accepted issues, each with its reason (config/psalm/baseline.xml).
BASELINE=$(CONFIG)/baseline.xml
READ_BASELINE=$(or $(wildcard $(BASELINE)),/opt/psalm/baseline.xml)
# One thread by default: the taint graph is joined in one process, more threads only add memory.
THREADS ?= 1
REPORTS=--threads=$(THREADS) --report=$(CACHE)/taint-report.json --report=$(CACHE)/taint-report.txt
# Psalm restarts PHP in a child process: a child killed by SIGKILL (the out-of-memory killer, Docker Desktop's VM
# too) comes back as status 9 (or 137) with nothing printed. Say so, with the memory the container sees now.
KILLED=if [ "$$status" = 9 ] || [ "$$status" = 137 ]; then echo "[error] Psalm was killed (SIGKILL), most likely out of memory: $$(awk '/MemAvailable/ {print int($$2 / 1024)}' /proc/meminfo) MB available now (limit PSALM_MEMORY). Free memory - on Docker Desktop raise its VM memory - and run it again."; fi;

# Always the whole projectFiles of psalm.xml: a flow crosses files and classes (a path argument leaves out the
# overrides a class extends, and Psalm then skips that class). Narrow the scope in psalm.xml instead.
# Fails on a new tainted flow (one not in the baseline), on an accepted one without a reason, and when Psalm
# analyses 0 files or produces no valid report (never a false green pass).
taint:
	@rm -f $(CACHE)/taint-report.json $(CACHE)/taint-report.txt $(CACHE)/taint-run.log $(CACHE)/taint-exit; \
	status=0; $(ENTRY_PATH) --taint-analysis --no-progress --use-baseline=$(READ_BASELINE) $(REPORTS) > $(CACHE)/taint-run.log 2>&1 || status=$$?; \
	cat $(CACHE)/taint-run.log; \
	$(KILLED) \
	if [ "$$status" = 0 ] && grep -q 'No files analyzed' $(CACHE)/taint-run.log; then \
		echo "[error] Psalm analyzed 0 files (check projectFiles in config/psalm/psalm.xml)"; status=1; \
	fi; \
	if [ "$$status" = 0 ] && [ ! -s "$(CACHE)/taint-report.json" ]; then \
		echo "[error] Psalm exited 0 without writing taint-report.json"; status=1; \
	fi; \
	$(REASONS) check $(READ_BASELINE) || status=1; \
	echo $$status > $(CACHE)/taint-exit || exit 1; \
	echo "[report] taint-report.json, taint-report.txt in .generated/psalm/ of the environment repository"; \
	exit $$status

# Accept the current findings: config/psalm/baseline.xml is rewritten from this run, each entry keeping the
# reason it had; a new entry gets "reason: TODO" until someone writes why it is safe.
baseline:
	@grep -q ' $(CONFIG) rw[, ]' /proc/self/mountinfo && test -w $(CONFIG) || \
		{ echo '[error] make psalm-baseline requires a writable config/psalm/ directory' >&2; exit 1; }
	@rm -f $(CACHE)/baseline.generated.xml
	@$(ENTRY_PATH) --taint-analysis --no-progress --threads=$(THREADS) --set-baseline=$(CACHE)/baseline.generated.xml \
		--use-baseline=$(CACHE)/baseline.generated.xml > $(CACHE)/baseline.log 2>&1 || true
	@test -f $(CACHE)/baseline.generated.xml || { tail -n 30 $(CACHE)/baseline.log; echo '[error] Psalm wrote no baseline'; exit 1; }
	@$(REASONS) merge $(BASELINE) $(CACHE)/baseline.generated.xml $(BASELINE)
	@$(REASONS) check $(BASELINE) || true

# The accepted issues without a reason.
reasons:
	@$(REASONS) check $(READ_BASELINE)

# Graphviz DOT of every tainted flow, for a closer look at one.
graph:
	$(ENTRY_PATH) --taint-analysis --no-progress --use-baseline=$(READ_BASELINE) --dump-taint-graph=$(CACHE)/taint-graph.dot

.PHONY: taint baseline reasons graph
