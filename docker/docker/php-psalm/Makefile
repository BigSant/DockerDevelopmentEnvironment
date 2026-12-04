# Psalm taint analysis (make psalm / make psalm-baseline in the environment repository run these targets).
ENTRY_PATH=/usr/local/bin/entrypoint.sh
CONFIG=/tmp/psalm/config
CACHE=/tmp/psalm/cache
REASONS=php /opt/psalm/baseline-reasons.php
# The accepted issues, each with its reason (config/psalm/baseline.xml).
BASELINE=$(CONFIG)/baseline.xml
# One thread by default: the taint graph is joined in one process, more threads only add memory.
THREADS ?= 1
REPORTS=--threads=$(THREADS) --report=$(CACHE)/taint-report.json --report=$(CACHE)/taint-report.txt

# Always the whole projectFiles of psalm.xml: a flow crosses files and classes (a path argument leaves out the
# overrides a class extends, and Psalm then skips that class). Narrow the scope in psalm.xml instead.
# Fails on a new tainted flow (one not in the baseline) and on an accepted one without a reason.
taint:
	@status=0; $(ENTRY_PATH) --taint-analysis --no-progress --use-baseline=$(BASELINE) $(REPORTS) || status=$$?; \
	$(REASONS) check $(BASELINE) || status=1; \
	echo "[report] taint-report.json, taint-report.txt in .generated/psalm/ of the environment repository"; \
	exit $$status

# Accept the current findings: config/psalm/baseline.xml is rewritten from this run, each entry keeping the
# reason it had; a new entry gets "reason: TODO" until someone writes why it is safe.
baseline:
	@rm -f $(CACHE)/baseline.generated.xml
	@$(ENTRY_PATH) --taint-analysis --no-progress --threads=$(THREADS) --set-baseline=$(CACHE)/baseline.generated.xml \
		--use-baseline=$(CACHE)/baseline.generated.xml > $(CACHE)/baseline.log 2>&1 || true
	@test -f $(CACHE)/baseline.generated.xml || { tail -n 30 $(CACHE)/baseline.log; echo '[error] Psalm wrote no baseline'; exit 1; }
	@$(REASONS) merge $(BASELINE) $(CACHE)/baseline.generated.xml $(BASELINE)
	@$(REASONS) check $(BASELINE) || true

# The accepted issues without a reason.
reasons:
	@$(REASONS) check $(BASELINE)

# Graphviz DOT of every tainted flow, for a closer look at one.
graph:
	$(ENTRY_PATH) --taint-analysis --no-progress --use-baseline=$(BASELINE) --dump-taint-graph=$(CACHE)/taint-graph.dot

.PHONY: taint baseline reasons graph
