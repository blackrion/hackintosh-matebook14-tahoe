# SPDX-License-Identifier: BSD-2-Clause
# FLMH-XX-PCB Hackintosh Workspace (macOS 26.7.3 Tahoe)

SHELL := /bin/bash
.DEFAULT_GOAL := help

# This Makefile lives in <repo>/workspace and is linked from the workspace root; locate both from its real path.
REPO := $(abspath $(dir $(realpath $(lastword $(MAKEFILE_LIST))))/..)
WS_SCRIPTS := $(REPO)/platform/tools

.PHONY: help check test manifest doctor status verify-esp builders smooth native-parity

help:
	@printf "FLMH-XX-PCB Hackintosh Workspace (4-Layer Manifest-Driven Architecture)\n"
	@printf "  make check          Check repository, builders and Tahoe ABI\n"
	@printf "  make test           Run Python and shell suites\n"
	@printf "  make manifest       Verify platform/manifest.json (schema v2) parity & zero orphan patches\n"
	@printf "  make doctor         Run 4-layer offline + live system alignment health check\n"
	@printf "  make status         Show live 4-layer GPU, Wi-Fi, AMFI, and kext health status\n"
	@printf "  make verify-esp     Run sudo pre-reboot OC_ESP invariant gate\n"
	@printf "  make smooth         Live desktop frame-pacing KPI + advice (no sudo)\n"
	@printf "  make native-parity  Run read-only native macOS parity suite (Metal/MPS/Vision/Audio/Display/Sleep)\n"
	@printf "  make builders       Validate the manifest-driven XeGfx/XeMTL builders\n"

check:
	@"$(REPO)/flmh" check

test:
	@python3 "$(WS_SCRIPTS)/run-tests.py"

manifest:
	@python3 "$(WS_SCRIPTS)/check_invariants.py" manifest "$(REPO)"

doctor:
	@bash "$(WS_SCRIPTS)/macos-dev.sh" doctor

builders:
	@python3 "$(REPO)/subsystems/display-kms/builders/stack_build.py" check

status:
	@bash "$(WS_SCRIPTS)/macos-dev.sh" status

verify-esp:
	@sudo bash "$(WS_SCRIPTS)/macos-dev.sh" verify-esp

smooth:
	@bash "$(WS_SCRIPTS)/smooth.sh" report

native-parity:
	@python3 "$(WS_SCRIPTS)/native_parity.py"
