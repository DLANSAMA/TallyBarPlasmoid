.PHONY: help install install-cli upgrade remove build test lint qmllint typecheck check preview screenshots render-baselines pot clean

APPLET := io.github.dlansama.tallybar
VENV := .venv/bin
BINDIR ?= $(HOME)/.local/bin

.DEFAULT_GOAL := help

help:
	@echo "TallyBar make targets:"
	@echo "  install           install the widget and tallybar CLI (first time)"
	@echo "  install-cli       install only the tallybar CLI launcher into $(BINDIR)"
	@echo "  upgrade           reinstall after changes (refuses to drop installed features; FORCE=1 overrides)"
	@echo "  remove            uninstall the widget and tallybar CLI"
	@echo "  build             package $(APPLET).plasmoid"
	@echo "  test              run the pytest suite"
	@echo "  check             lint + qmllint + typecheck (the CI gates)"
	@echo "  lint              flake8 (pyflakes errors only)"
	@echo "  qmllint           Qt6 qmllint on the QML"
	@echo "  typecheck         mypy on the backend"
	@echo "  preview           open a UI component in a standalone window (COMPONENT=CostPopout)"
	@echo "  render-baselines  re-render tests/render-baselines/ from the mock fixture"
	@echo "  screenshots       re-render docs/screenshots/ from this machine's live usage (MOCK=1: the mock fixture)"
	@echo "  pot               regenerate the translation template"
	@echo "  clean             remove the built package, __pycache__ and the mypy cache"

install:
	@find $(APPLET) -type d -name "__pycache__" -prune -exec rm -rf {} +
	@sh tools/build_info.sh $(APPLET)
	@kpackagetool6 -t Plasma/Applet -i $(APPLET); rc=$$?; \
	if [ $$rc -eq 4 ]; then echo "Already installed: upgrading."; $(MAKE) --no-print-directory upgrade; \
	elif [ $$rc -eq 0 ]; then $(MAKE) --no-print-directory install-cli; \
	else exit $$rc; fi

install-cli:
	@mkdir -p "$(BINDIR)"
	@install -m 0755 tools/tallybar "$(BINDIR)/tallybar"
	@echo "Installed CLI launcher to $(BINDIR)/tallybar"

# Refuses when the installed copy has files the source lacks or was built from a commit that
# is not an ancestor of HEAD; FORCE=1 overrides (tools/deploy_guard.sh).
upgrade:
	@sh tools/deploy_guard.sh $(APPLET)
	@find $(APPLET) -type d -name "__pycache__" -prune -exec rm -rf {} +
	@sh tools/build_info.sh $(APPLET)
	kpackagetool6 -t Plasma/Applet -u $(APPLET)
	@$(MAKE) --no-print-directory install-cli

remove:
	kpackagetool6 -t Plasma/Applet -r $(APPLET)
	@rm -f "$(BINDIR)/tallybar"

build:
	@echo "Building $(APPLET).plasmoid..."
	@rm -f $(APPLET).plasmoid
	@sh tools/build_info.sh $(APPLET)
	@# A .plasmoid must be a ZIP archive: KPackage 6 (kpackagetool6, the Plasma
	@# "Get New Widgets" installer) opens packages with KZip only and rejects a
	@# tarball with "Could not open package file". Entries are relative to the
	@# applet root (metadata.json at the top level), with no leading "./".
	@cd $(APPLET) && zip -q -r -X ../$(APPLET).plasmoid . \
	     -x "*/__pycache__/*" "__pycache__/*" "*.pyc" "*.pyo" "*.bak-*/*" \
	        ".mypy_cache/*" "*/.mypy_cache/*" ".ruff_cache/*" "*/.ruff_cache/*" \
	        ".pytest_cache/*" "*/.pytest_cache/*" "*/.DS_Store" ".DS_Store" \
	        "requirements.txt"
	@unzip -l $(APPLET).plasmoid | grep -q " metadata.json$$" || { echo "ERROR: $(APPLET).plasmoid is missing metadata.json" >&2; exit 1; }
	@echo "Build complete."

test:
	$(VENV)/pytest tests/

lint:
	$(VENV)/python -m flake8 --select=F -j auto $(APPLET)/contents/code/ tests/ integrations/

# QML static analysis via the Qt6 qmllint — logic and rationale in tools/qmllint_gate.sh.
# The binary is resolved explicitly: on many distros a bare `qmllint` on PATH is the Qt5
# tool (which silently accepts this Qt6 tree, syntax errors included), while the Qt6 one
# lives off-PATH under /usr/lib/qt6/bin. A bare `qmllint` is only trusted if it reports 6.x.
# QMLLINT_MODE=full (default) trusts the linter's verdict; CI uses `syntax` because the
# QtQuick/Plasma QML modules aren't installable there. Missing linter: skipped locally, a
# hard failure under CI (so the gate can't rot silently).
QMLLINT ?= $(firstword $(wildcard /usr/lib/qt6/bin/qmllint /usr/lib64/qt6/bin/qmllint /usr/bin/qmllint6 /usr/bin/qmllint-qt6) \
	$(shell qmllint --version 2>/dev/null | grep -q '^qmllint 6\.' && command -v qmllint))
QMLLINT_MODE ?= full
qmllint:
	@if [ -n "$(QMLLINT)" ] && [ -x "$(QMLLINT)" ]; then \
	    echo "Running $(QMLLINT) ($$($(QMLLINT) --version), mode=$(QMLLINT_MODE)) on $(APPLET)/contents/ui/*.qml and components/*.qml ..."; \
	    sh tools/qmllint_gate.sh "$(QMLLINT)" "$(QMLLINT_MODE)" $(APPLET)/contents/ui/*.qml $(APPLET)/contents/ui/components/*.qml; \
	elif [ -n "$$CI" ]; then \
	    echo "Qt6 qmllint not found — failing because CI is set (install qt6-declarative-dev-tools)"; exit 1; \
	else \
	    echo "Qt6 qmllint not found — skipping QML lint (install qt6-declarative / qt6-declarative-dev-tools)"; \
	fi

# Type-check the Python backend with mypy (config in mypy.ini).
# Prefers the repo venv so local and CI runs use the same requirements.txt pin;
# missing mypy is skipped locally and a hard failure under CI (mirrors qmllint).
typecheck:
	@if [ -x "$(VENV)/mypy" ]; then \
	    echo "Running mypy ($(VENV)/mypy) on $(APPLET)/contents/code/ ..."; \
	    cd $(APPLET)/contents/code && ../../../$(VENV)/mypy . --config-file ../../../mypy.ini; \
	elif command -v mypy > /dev/null 2>&1; then \
	    echo "Running mypy on $(APPLET)/contents/code/ ..."; \
	    cd $(APPLET)/contents/code && mypy . --config-file ../../../mypy.ini; \
	elif command -v uvx > /dev/null 2>&1; then \
	    echo "Running mypy (via uvx) on $(APPLET)/contents/code/ ..."; \
	    cd $(APPLET)/contents/code && uvx mypy . --config-file ../../../mypy.ini; \
	elif [ -n "$$CI" ]; then \
	    echo "mypy not found — failing because CI is set (pip install -r requirements.txt)"; exit 1; \
	else \
	    echo "mypy not found — skipping type-check (pip install mypy or: uvx mypy)"; \
	fi

# Aggregate static-analysis gate: lint + qmllint + typecheck run concurrently so wall-clock
# time is bounded by the slowest check while keeping output grouped and failing if any fails.
check:
	@tmp=$$(mktemp -d) || exit 1; trap 'rm -rf "$$tmp"' EXIT; \
	$(MAKE) --no-print-directory lint      >"$$tmp/lint.log"      2>&1 & p1=$$!; \
	$(MAKE) --no-print-directory qmllint   >"$$tmp/qmllint.log"   2>&1 & p2=$$!; \
	$(MAKE) --no-print-directory typecheck >"$$tmp/typecheck.log" 2>&1 & p3=$$!; \
	rc=0; \
	wait $$p1 || rc=1; \
	wait $$p2 || rc=1; \
	wait $$p3 || rc=1; \
	cat "$$tmp/lint.log" "$$tmp/qmllint.log" "$$tmp/typecheck.log"; \
	exit $$rc

# QML preview — loads a plasmoid UI component in the standalone qml runner.
# Usage:
#   make preview                       # default: FullRepresentation
#   make preview COMPONENT=CostPopout
#   make preview COMPONENT=CompactRepresentation
COMPONENT ?= FullRepresentation
# QML_XHR_ALLOW_FILE_READ: the harness reads its telemetry fixture via
# XMLHttpRequest, which QML blocks for file:// URLs unless this is set.
# QT_FORCE_STDERR_LOGGING: without it Qt routes console.log/console.error to the
# journal and the terminal stays silent.
QML_ENV := QML_XHR_ALLOW_FILE_READ=1 QT_FORCE_STDERR_LOGGING=1
preview:
	@if command -v qml6 > /dev/null 2>&1; then \
	    echo "Launching preview for $(COMPONENT) (qml6/Qt6) ..."; \
	    $(QML_ENV) qml6 tools/preview/harness.qml -- componentName=$(COMPONENT); \
	elif command -v qml > /dev/null 2>&1; then \
	    echo "Launching preview for $(COMPONENT) (qml/Qt) ..."; \
	    $(QML_ENV) qml tools/preview/harness.qml -- componentName=$(COMPONENT); \
	else \
	    echo "Neither qml6 nor qml found — install qt6-tools or qtdeclarative6-dev-tools"; \
	    exit 1; \
	fi

# Offscreen renders of the widget's own QML (no Plasma session, no display).
# QT_QUICK_BACKEND=software: the offscreen platform has no GL surface.
# XDG_ICON_THEME=breeze-dark: without it Kirigami.Icon resolves the light Breeze glyphs,
# which vanish against the widget's dark card. XDG_CONFIG_HOME: a repo-local kdeglobals
# pins the icon theme (the kde platform theme reads it from there, overriding
# XDG_ICON_THEME) so renders don't follow the developer's desktop theme.
SHOT_DAY := 2026-09-17
SHOT_ENV := $(QML_ENV) QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software \
            XDG_ICON_THEME=breeze-dark QT_QPA_PLATFORMTHEME=kde \
            XDG_CONFIG_HOME=$(CURDIR)/tools/preview/xdg-config
# The same under Breeze Light, for theme=light renders. Later assignments win in `env`.
SHOT_ENV_LIGHT := env $(SHOT_ENV) XDG_ICON_THEME=breeze \
                  XDG_CONFIG_HOME=$(CURDIR)/tools/preview/xdg-config-light
SHOT := tools/preview/screenshot.qml
BACKEND := $(APPLET)/contents/code/backend.py

DEMO := tools/preview/demo_gif.py
# The pointer drawn in walk= renders: a 24 px Breeze cursor at the grab's default scale=2.
CURSOR_PX := 48

# README images (docs/screenshots/): the widget and cost-flyout PNGs plus cost-demo.gif (a
# pointer touring the flyout's three tabs), all from ONE fresh backend snapshot of THIS
# machine's real usage, fetched the way the widget fetches it (--background: no KWallet
# prompt). The snapshot and the GIF's frames live in a temp dir, removed on exit. The images
# are published and show real spend: look at every one before committing. They change with
# every refresh, so the render tests compare against render-baselines instead. The GIF needs
# ffmpeg, Qt's QtTest QML module and the Breeze cursor theme.
# MOCK=1 renders tools/preview/mock-telemetry.json instead (rebased onto today, the backend
# never runs), for images that must not carry anyone's real spend or plan.
SHOT_MOCK := $(filter 1,$(MOCK))
screenshots:
	@command -v qml6 > /dev/null 2>&1 || { \
	    echo "qml6 not found — install qt6-declarative (qt6-tools)"; exit 1; }
	@command -v ffmpeg > /dev/null 2>&1 || { echo "ffmpeg not found — install ffmpeg"; exit 1; }
	@mkdir -p docs/screenshots
	@tmp=$$(mktemp -d) && trap 'rm -rf "$$tmp"' EXIT && \
	$(if $(SHOT_MOCK),,python3 $(BACKEND) --once --timeout 12 --background > "$$tmp/snapshot.json" &&) \
	$(MAKE) --no-print-directory _render OUTDIR=docs/screenshots SOURCE="$(if $(SHOT_MOCK),,snapshot=$$tmp/snapshot.json)" && \
	python3 $(DEMO) cursors "$$tmp/cursors" $(CURSOR_PX) && mkdir "$$tmp/frames" && \
	$(SHOT_ENV) qml6 $(SHOT) -- $(if $(SHOT_MOCK),,snapshot="$$tmp/snapshot.json") component=CostPopout graphMode=day \
	    walk=tour demo="$$tmp/frames" cursors="$$tmp/cursors" && \
	python3 $(DEMO) assemble "$$tmp/frames" docs/screenshots/cost-demo.gif 624
	@echo "Wrote docs/screenshots/*.png and cost-demo.gif$(if $(SHOT_MOCK), from the mock fixture)"

# Render baselines (tests/render-baselines/): the same shots from the mock fixture, with
# its week/month buckets rebased onto SHOT_DAY so the PNGs are byte-stable on any day, plus
# the Day tab with a pointer resting on its busiest bar (its tooltip must show).
# tests/test_qml_render.py compares against these and reads SHOT_DAY + SHOT_ENV from here.
# → tests/test_enforced_rules.py::test_qml_render_reads_shot_env_from_makefile
render-baselines:
	@command -v qml6 > /dev/null 2>&1 || { \
	    echo "qml6 not found — install qt6-declarative (qt6-tools)"; exit 1; }
	@mkdir -p tests/render-baselines
	@tmp=$$(mktemp -d) || exit 1; trap 'rm -rf "$$tmp"' EXIT; \
	python3 $(DEMO) cursors "$$tmp" $(CURSOR_PX) || exit 1; \
	pids=""; \
	for spec in \
	    "provider=claude|widget-claude.png" \
	    "provider=antigravity|widget-antigravity.png" \
	    "component=CostPopout graphMode=day|cost-day.png" \
	    "component=CostPopout graphMode=week|cost-week.png" \
	    "component=CostPopout graphMode=month|cost-month.png" \
	    "provider=grok|widget-grok.png" \
	    "component=SettingsPopout|settings.png" \
	    "component=SettingsPopout keys=Tab,Tab,Tab,Tab,Right|settings-focus.png" \
	    "component=CompactRepresentation panelMode=reset|panel-reset.png" \
	    "component=CompactRepresentation panelMode=cost|panel-cost.png" \
	    "component=CompactRepresentation panelMode=pace|panel-pace.png" \
	    "component=CostPopout graphMode=day walk=hover cursors=$$tmp|cost-day-hover.png"; do \
	    args=$${spec%%|*}; out=$${spec#*|}; \
	    $(SHOT_ENV) qml6 $(SHOT) -- today=$(SHOT_DAY) $$args out=tests/render-baselines/$$out & \
	    pids="$$pids $$!"; \
	done; \
	for spec in \
	    "provider=claude|light-widget-claude.png" \
	    "provider=all|light-widget-all.png" \
	    "component=CostPopout graphMode=month|light-cost-month.png" \
	    "component=SettingsPopout keys=Right,Space|light-settings-alerts.png"; do \
	    args=$${spec%%|*}; out=$${spec#*|}; \
	    $(SHOT_ENV_LIGHT) qml6 $(SHOT) -- today=$(SHOT_DAY) theme=light $$args out=tests/render-baselines/$$out & \
	    pids="$$pids $$!"; \
	done; \
	rc=0; for p in $$pids; do wait $$p || rc=1; done; exit $$rc
	@echo "Wrote tests/render-baselines/*.png"

_render:
	@pids=""; \
	for spec in \
	    "provider=claude|widget-claude.png" \
	    "provider=antigravity|widget-antigravity.png" \
	    "component=CostPopout graphMode=day|cost-day.png" \
	    "component=CostPopout graphMode=week|cost-week.png" \
	    "component=CostPopout graphMode=month|cost-month.png"; do \
	    args=$${spec%%|*}; out=$${spec#*|}; \
	    $(SHOT_ENV) qml6 $(SHOT) -- $(SOURCE) $$args out=$(OUTDIR)/$$out & \
	    pids="$$pids $$!"; \
	done; \
	rc=0; for p in $$pids; do wait $$p || rc=1; done; exit $$rc

# Regenerate the translation template from the i18n() calls in the QML.
# Run after adding user-visible prose.
POT := po/plasma_applet_io.github.dlansama.tallybar.pot
pot:
	@command -v xgettext > /dev/null 2>&1 || { \
	    echo "xgettext not found — install gettext"; exit 1; }
	@xgettext --from-code=UTF-8 --language=JavaScript \
	    --keyword=i18n:1 --keyword=i18nc:1c,2 --keyword=i18np:1,2 --keyword=i18ncp:1c,2,3 \
	    --package-name=plasma_applet_$(APPLET) \
	    --copyright-holder="DLANSAMA" \
	    --msgid-bugs-address="https://github.com/DLANSAMA/TallyBarPlasmoid/issues" \
	    -o $(POT) $(APPLET)/contents/ui/*.qml $(APPLET)/contents/ui/components/*.qml $(APPLET)/contents/ui/lib/*.js
	@sed -i \
	    -e 's/^# SOME DESCRIPTIVE TITLE\./# Translation template for TallyBar./' \
	    -e 's/^# FIRST AUTHOR <EMAIL@ADDRESS>, YEAR\./# Generated by `make pot` — do not edit by hand./' \
	    $(POT)
	@echo "Wrote $(POT) ($$(grep -c '^msgid' $(POT)) entries)"

clean:
	@rm -f $(APPLET).plasmoid
	@find $(APPLET) -type d -name "__pycache__" -prune -exec rm -rf {} +
	@rm -rf $(APPLET)/contents/code/.mypy_cache .mypy_cache
