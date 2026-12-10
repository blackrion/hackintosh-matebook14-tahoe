# SPDX-License-Identifier: BSD-2-Clause
# FLMH-XX-PCB Hackintosh Workspace (macOS 26.7.3 Tahoe)

SHELL := /bin/bash
.DEFAULT_GOAL := help

# This Makefile lives in <repo>/workspace and is linked from the workspace root; locate both from its real path.
REPO := $(abspath $(dir $(realpath $(lastword $(MAKEFILE_LIST))))/..)
ROOT ?= $(abspath $(REPO)/..)
WS_SCRIPTS := $(REPO)/workspace/scripts
NVMTL_DIR := $(REPO)/macos/modules/metal-renderfix

SECONDS_ARG ?= 15
LABEL ?= snapshot
FULL ?=

.PHONY: help check test manifest doctor build-nvmtl test-nvmtl status verify-esp perf-kpi seal-golden smooth

help:
	@printf "FLMH-XX-PCB Hackintosh Workspace (4-Layer Manifest-Driven Architecture)\n"
	@printf "  make check        Fast parallel workspace & invariant gate (FULL=1 for vendor SHA-256)\n"
	@printf "  make test         Run the full parallel test suite (local superset of CI lint-and-test)\n"
	@printf "  make manifest     Verify docs/manifest.json (schema v2) parity & zero orphan patches\n"
	@printf "  make doctor       Run 4-layer offline + live system alignment health check\n"
	@printf "  make status       Show live 4-layer GPU, Wi-Fi, AMFI, and kext health status\n"
	@printf "  make verify-esp   Run sudo pre-reboot OC_ESP invariant gate\n"
	@printf "  make smooth       Live desktop frame-pacing KPI + advice (no sudo)\n"
	@printf "  make perf-kpi     Capture sudo KPI snapshot (SECONDS_ARG=%s LABEL=%s)\n" "$(SECONDS_ARG)" "$(LABEL)"
	@printf "  make seal-golden  Seal verified OC_ESP + AuxKC + XeMTL + NMTrust + Bootguard (rolling KEEP=2)\n"
	@printf "  make build-nvmtl  [Legacy Track-1] Build NVMTLDriver.bundle -> build/xegfx/stage-nvmtl-0021\n"
	@printf "  make test-nvmtl   [Regression] Run parallel XeMTL/NVMTL regression suite\n"

check:
	@bash "$(WS_SCRIPTS)/check-workspace.sh"$(if $(filter 1 true yes,$(FULL)), --full)

test:
	@python3 "$(WS_SCRIPTS)/run-tests.py"$(if $(filter 1 true yes,$(FULL)), --full)

manifest:
	@python3 "$(REPO)/macos/check_invariants.py" manifest "$(REPO)"

doctor:
	@bash "$(REPO)/macos/macos-dev.sh" doctor

build-nvmtl:
	@HACKINTOSH_ROOT="$(ROOT)" bash "$(NVMTL_DIR)/build_nvmtl_bundle.sh" "$(ROOT)/build/xegfx/stage-nvmtl-0021"

test-nvmtl:
	@HACKINTOSH_ROOT="$(ROOT)" python3 "$(NVMTL_DIR)/test_nvmtl.py"

seal-golden:
	@bash "$(WS_SCRIPTS)/seal-golden.sh"

status:
	@bash "$(REPO)/macos/macos-dev.sh" status

verify-esp:
	@sudo bash "$(REPO)/macos/macos-dev.sh" verify-esp

perf-kpi:
	@sudo bash "$(REPO)/macos/perf-kpi.sh" "$(SECONDS_ARG)" "$(LABEL)"

smooth:
	@bash "$(REPO)/macos/smooth.sh" report
