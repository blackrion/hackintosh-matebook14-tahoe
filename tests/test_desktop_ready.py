#!/usr/bin/env python3
"""Offline regression suite for desktop-ready-probe.sh and desktop_ready.m (#33).

On macOS, genuinely compiles platform/tools/desktop_ready.m with -Wall -Wextra -Werror
and directly exercises its production predicate/state-machine functions without launching
or quitting any app, touching live UI, or writing to the real HOME.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
from _native import run_native  # noqa: E402

PROBE_SH = REPO / "platform/tools/desktop-ready-probe.sh"
HELPER_M = REPO / "platform/tools/desktop_ready.m"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_static_hygiene() -> None:
    sh_bytes = PROBE_SH.read_bytes()
    m_bytes = HELPER_M.read_bytes()
    assert b"\r" not in sh_bytes, "CRLF found in desktop-ready-probe.sh"
    assert b"\r" not in m_bytes, "CRLF found in desktop_ready.m"

    sh_text = sh_bytes.decode("utf-8")
    m_text = m_bytes.decode("utf-8")

    assert "/tmp/flmh-win-open-probe" not in sh_text, "Shared /tmp binary path must be removed"
    assert "sleep 0.8" not in sh_text, "Fake fixed-sleep warm switch must be removed"
    assert "|| true" not in sh_text, "Must not hide errors with '|| true'"
    assert "mktemp -d" in sh_text, "Must build helper inside a private mktemp -d directory"
    assert "kAXTrustedCheckOptionPrompt" in m_text, "Must use non-prompting AX trust check"
    assert "CLOCK_MONOTONIC_RAW" in m_text, "Must use monotonic clock"

    res = subprocess.run(["bash", "-n", str(PROBE_SH)], capture_output=True, text=True)
    assert res.returncode == 0, f"bash -n failed: {res.stderr}"


def test_native_helper_compile_and_predicates() -> None:
    if sys.platform != "darwin":
        return

    # 1. Verify standalone production desktop_ready.m compiles cleanly with -Werror
    #    and enforces CLI argument validation without touching any app or UI.
    with tempfile.TemporaryDirectory(prefix="flmh-dr-build-") as td:
        bin_path = Path(td) / "desktop_ready"
        build = subprocess.run(
            [
                "clang",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fobjc-arc",
                "-framework",
                "Foundation",
                "-framework",
                "AppKit",
                "-framework",
                "ApplicationServices",
                str(HELPER_M),
                "-o",
                str(bin_path),
            ],
            capture_output=True,
            text=True,
        )
        assert build.returncode == 0, f"desktop_ready.m failed to compile:\n{build.stderr}"

        help_res = subprocess.run([str(bin_path), "--help"], capture_output=True, text=True)
        assert help_res.returncode == 0 and "--pane" in help_res.stdout

        for bad_args in (
            [],
            ["--pane"],
            ["--pane", "bad;cmd"],
            ["--pane", "../etc"],
            ["--pane", "com.apple.Displays-Settings.extension", "--timeout-ms", "10"],
            ["--unknown-flag"],
        ):
            bad_res = subprocess.run([str(bin_path), *bad_args], capture_output=True, text=True)
            assert bad_res.returncode == 2, f"Expected rc=2 for {bad_args}, got {bad_res.returncode}"

    # 2. Directly compile and invoke production predicate/state-machine functions.
    harness = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <stdio.h>

#import "desktop_ready.m"

static FLMHNodeSnapshot *mk_node(NSString *role, NSString *subrole, NSString *title,
                                 NSString *desc, NSString *label, NSArray<FLMHNodeSnapshot *> *kids) {
    FLMHNodeSnapshot *n = [[FLMHNodeSnapshot alloc] init];
    n.role = role;
    n.subrole = subrole;
    n.title = title;
    n.desc = desc;
    n.label = label;
    n.hasSize = YES;
    n.width = 120.0;
    n.height = 24.0;
    n.children = kids ?: @[];
    return n;
}

static FLMHNodeSnapshot *mk_sidebar(void) {
    // Sidebar intentionally contains keywords from all panes to verify exclusion.
    FLMHNodeSnapshot *row1 = mk_node(@"AXRow", @"AXOutlineRow", @"Displays", @"Refresh rate Brightness", nil, nil);
    FLMHNodeSnapshot *row2 = mk_node(@"AXRow", @"AXOutlineRow", @"Appearance", @"Accent color Show scroll bars", nil, nil);
    FLMHNodeSnapshot *row3 = mk_node(@"AXRow", @"AXOutlineRow", @"Network", @"Wi-Fi Firewall VPN", nil, nil);
    FLMHNodeSnapshot *outline = mk_node(@"AXOutline", @"AXSourceList", nil, @"Sidebar", nil, @[row1, row2, row3]);
    FLMHNodeSnapshot *search = mk_node(@"AXTextField", @"AXSearchField", @"Search", @"Brightness Resolution", nil, nil);
    FLMHNodeSnapshot *scroll = mk_node(@"AXScrollArea", nil, nil, nil, nil, @[outline]);
    return mk_node(@"AXGroup", nil, nil, nil, nil, @[search, scroll]);
}

static FLMHAppSnapshot *mk_settings_app(BOOL frontmost, BOOL appHidden,
                                        NSString *winTitle, BOOL winMinimized, BOOL winHidden,
                                        NSArray<FLMHNodeSnapshot *> *contentNodes) {
    FLMHNodeSnapshot *toolbar = mk_node(@"AXToolbar", nil, @"Displays", @"Brightness Refresh rate", nil, @[
        mk_node(@"AXButton", @"AXToolbarButton", @"Back", @"Resolution", nil, nil),
    ]);
    FLMHNodeSnapshot *titleText = mk_node(@"AXStaticText", nil, @"Displays", @"Refresh rate Color profile", @"Brightness", nil);
    FLMHNodeSnapshot *contentScroll = mk_node(@"AXScrollArea", nil, nil, nil, nil, contentNodes ?: @[]);
    FLMHNodeSnapshot *contentGroup = mk_node(@"AXGroup", nil, nil, nil, nil, @[contentScroll]);
    FLMHNodeSnapshot *split = mk_node(@"AXSplitGroup", nil, nil, nil, nil, @[mk_sidebar(), contentGroup]);

    FLMHNodeSnapshot *win = [[FLMHNodeSnapshot alloc] init];
    win.role = @"AXWindow";
    win.subrole = @"AXStandardWindow";
    win.title = winTitle;
    win.minimized = winMinimized;
    win.hidden = winHidden;
    win.isMain = YES;
    win.isFocused = frontmost;
    win.hasSize = YES;
    win.width = 1000.0;
    win.height = 800.0;
    win.children = @[toolbar, titleText, split];

    FLMHAppSnapshot *app = [[FLMHAppSnapshot alloc] init];
    app.running = YES;
    app.pid = 4242;
    app.frontmost = frontmost;
    app.appHidden = appHidden;
    app.axError = kAXErrorSuccess;
    app.windows = @[win];
    return app;
}

int main(void) {
    @autoreleasepool {
        // Extension validation and pane mapping
        assert(flmh_is_valid_pane_extension(@"com.apple.Displays-Settings.extension"));
        assert(flmh_is_valid_pane_extension(@"com.apple.Sound-Settings.extension"));
        assert(!flmh_is_valid_pane_extension(@""));
        assert(!flmh_is_valid_pane_extension(@"bad;cmd"));
        assert(!flmh_is_valid_pane_extension(@"a..b"));
        assert(!flmh_is_valid_pane_extension(@"-leading"));
        assert(flmh_pane_kind_for_extension(@"com.apple.Displays-Settings.extension") == FLMHPaneDisplays);
        assert(flmh_pane_kind_for_extension(@"com.apple.Appearance-Settings.extension") == FLMHPaneAppearance);
        assert(flmh_pane_kind_for_extension(@"com.apple.Network-Settings.extension") == FLMHPaneNetwork);
        assert(flmh_pane_kind_for_extension(@"com.apple.Desktop-Settings.extension") == FLMHPaneDesktop);
        assert(flmh_pane_kind_for_extension(@"com.apple.Sound-Settings.extension") == FLMHPaneCustomUnsupported);

        FLMHContentObservation emptyBase;
        memset(&emptyBase, 0, sizeof(emptyBase));
        emptyBase.observedPane = FLMHPaneNone;
        emptyBase.axError = kAXErrorSuccess;

        // 1. Permission denied (non-prompting AX failure)
        FLMHProbeResult res;
        assert(!flmh_check_preconditions(NO, FLMHPaneDisplays, NO, emptyBase, &res));
        assert(res.status == FLMHStatusPermissionDenied);
        assert(flmh_exit_code_for_status(res.status) == 3);
        NSString *sPerm = flmh_format_result(&res);
        assert([sPerm containsString:@"status=permission_denied"]);
        assert(![sPerm containsString:@"ready_ms="]);

        // 2. Unsupported custom extension -> unobservable (no fabricated ready)
        assert(!flmh_check_preconditions(YES, FLMHPaneCustomUnsupported, NO, emptyBase, &res));
        assert(res.status == FLMHStatusUnobservable);
        assert(flmh_exit_code_for_status(res.status) == 5);
        NSString *sCustom = flmh_format_result(&res);
        assert([sCustom containsString:@"status=unobservable"]);
        assert([sCustom containsString:@"reason=unsupported_pane"]);
        assert(![sCustom containsString:@"ready_ms="]);

        // 3. Blank 1000x800 window with Displays title, toolbar, and sidebar must NOT pass!
        FLMHAppSnapshot *blankApp = mk_settings_app(YES, NO, @"Displays", NO, NO, @[]);
        FLMHContentObservation blankObs = flmh_analyze_app_snapshot(blankApp, FLMHPaneDisplays, YES);
        assert(blankObs.observedPane == FLMHPaneNone);
        assert(blankObs.interactiveControls == 0);
        assert(!flmh_check_poll_ready(FLMHPaneDisplays, YES, emptyBase, blankObs));
        flmh_finalize_unready(FLMHPaneDisplays, YES, emptyBase, blankObs, YES, YES, 42.0, 500000000ULL, 10, &res);
        assert(res.status == FLMHStatusUnobservable);
        assert(flmh_exit_code_for_status(res.status) == 5);
        NSString *sBlank = flmh_format_result(&res);
        assert([sBlank containsString:@"status=unobservable"]);
        assert([sBlank containsString:@"reason=empty_content_area"]);
        assert(![sBlank containsString:@"ready_ms="]);

        // 4. Generic controls only (no pane-specific controls) -> timeout, never ready
        FLMHAppSnapshot *genericApp = mk_settings_app(YES, NO, @"Displays", NO, NO, @[
            mk_node(@"AXStaticText", nil, @"Settings", nil, nil, nil),
            mk_node(@"AXButton", nil, @"Done", nil, nil, nil),
            mk_node(@"AXButton", nil, @"Options", nil, nil, nil),
        ]);
        FLMHContentObservation genObs = flmh_analyze_app_snapshot(genericApp, FLMHPaneDisplays, YES);
        assert(genObs.observedPane == FLMHPaneUnknown);
        assert(!flmh_check_poll_ready(FLMHPaneDisplays, YES, emptyBase, genObs));
        flmh_finalize_unready(FLMHPaneDisplays, YES, emptyBase, genObs, YES, NO, 0.0, 1500000000ULL, 30, &res);
        assert(res.status == FLMHStatusTimeout);
        assert(flmh_exit_code_for_status(res.status) == 8);
        NSString *sTo = flmh_format_result(&res);
        assert([sTo containsString:@"status=timeout"]);
        assert(![sTo containsString:@"ready_ms="]);

        // 5. Displays pane (Chinese + English) + privacy check (private text must never appear in output)
        NSArray<FLMHNodeSnapshot *> *dispZhContent = @[
            mk_node(@"AXStaticText", nil, @"分辨率", nil, @"PrivateDisplaySerial-9999", nil),
            mk_node(@"AXSlider", nil, @"亮度", nil, nil, nil),
            mk_node(@"AXCheckBox", nil, @"自动调节亮度", nil, nil, nil),
            mk_node(@"AXPopUpButton", nil, @"刷新率", nil, @"120 赫兹", nil),
            mk_node(@"AXButton", nil, @"夜览...", nil, nil, nil),
        ];
        FLMHAppSnapshot *dispApp = mk_settings_app(YES, NO, @"显示器", NO, NO, dispZhContent);
        FLMHContentObservation dispObs = flmh_analyze_app_snapshot(dispApp, FLMHPaneDisplays, YES);
        assert(dispObs.observedPane == FLMHPaneDisplays);
        assert(dispObs.targetMatchedGroups >= 3);
        assert(flmh_check_preconditions(YES, FLMHPaneDisplays, NO, emptyBase, &res));
        assert(flmh_check_poll_ready(FLMHPaneDisplays, YES, emptyBase, dispObs));

        memset(&res, 0, sizeof(res));
        res.status = FLMHStatusReady;
        res.launchWasCold = YES;
        res.axTrusted = YES;
        res.hasProcMs = YES;
        res.procMs = 112.4;
        res.hasReadyMs = YES;
        res.readyMs = 428.9;
        res.baselinePane = FLMHPaneNone;
        res.observedPane = dispObs.observedPane;
        res.matchedGroups = dispObs.targetMatchedGroups;
        res.interactiveControls = dispObs.interactiveControls;
        res.visibleWindows = dispObs.visibleWindows;
        res.frontmost = YES;
        res.polls = 8;
        NSString *sReady = flmh_format_result(&res);
        assert([sReady containsString:@"status=ready"]);
        assert([sReady containsString:@"launch=cold"]);
        assert([sReady containsString:@"ready_ms=428.9"]);
        assert([sReady containsString:@"observation=ax_content_controls_not_scanout"]);
        assert(![sReady containsString:@"PrivateDisplaySerial-9999"]);

        // 6. Non-frontmost or hidden/minimized window showing Displays must NOT pass!
        FLMHAppSnapshot *bgDisp = mk_settings_app(NO, NO, @"Displays", NO, NO, dispZhContent);
        FLMHContentObservation bgObsPoll = flmh_analyze_app_snapshot(bgDisp, FLMHPaneDisplays, YES);
        assert(!flmh_check_poll_ready(FLMHPaneDisplays, YES, emptyBase, bgObsPoll));
        flmh_finalize_unready(FLMHPaneDisplays, YES, emptyBase, bgObsPoll, YES, NO, 0.0, 100000000ULL, 2, &res);
        assert(res.status == FLMHStatusUnobservable);
        assert([flmh_format_result(&res) containsString:@"reason=app_not_frontmost"]);

        FLMHAppSnapshot *minDisp = mk_settings_app(YES, NO, @"Displays", YES, NO, dispZhContent);
        FLMHContentObservation minObs = flmh_analyze_app_snapshot(minDisp, FLMHPaneDisplays, YES);
        assert(!flmh_check_poll_ready(FLMHPaneDisplays, YES, emptyBase, minObs));

        // 7. Same page (no_op): existing process already on Displays (even in background)
        FLMHContentObservation bgBase = flmh_analyze_app_snapshot(bgDisp, FLMHPaneDisplays, NO);
        assert(bgBase.observedPane == FLMHPaneDisplays);
        assert(!flmh_check_preconditions(YES, FLMHPaneDisplays, YES, bgBase, &res));
        assert(res.status == FLMHStatusNoOp);
        assert(flmh_exit_code_for_status(res.status) == 4);
        NSString *sNoOp = flmh_format_result(&res);
        assert([sNoOp containsString:@"status=no_op"]);
        assert(![sNoOp containsString:@"ready_ms="]);

        // 8. Wrong page (old page unchanged): target Appearance, still showing Displays
        FLMHContentObservation dispBaseForApp = flmh_analyze_app_snapshot(dispApp, FLMHPaneAppearance, NO);
        assert(flmh_check_preconditions(YES, FLMHPaneAppearance, YES, dispBaseForApp, &res));
        FLMHContentObservation stillDisp = flmh_analyze_app_snapshot(dispApp, FLMHPaneAppearance, YES);
        assert(!flmh_check_poll_ready(FLMHPaneAppearance, NO, dispBaseForApp, stillDisp));
        flmh_finalize_unready(FLMHPaneAppearance, NO, dispBaseForApp, stillDisp, YES, NO, 0.0, 200000000ULL, 4, &res);
        assert(res.status == FLMHStatusWrongPage);
        assert(flmh_exit_code_for_status(res.status) == 7);
        NSString *sWrong = flmh_format_result(&res);
        assert([sWrong containsString:@"status=wrong_page"]);
        assert([sWrong containsString:@"observed_page=displays"]);
        assert([sWrong containsString:@"baseline_unchanged=1"]);
        assert(![sWrong containsString:@"ready_ms="]);

        // 9. Warm switch Displays -> Appearance ("Sidebar icon size" must NOT be excluded!)
        FLMHAppSnapshot *appPane = mk_settings_app(YES, NO, @"Appearance", NO, NO, @[
            mk_node(@"AXRadioButton", nil, @"Light", nil, nil, nil),
            mk_node(@"AXRadioButton", nil, @"Dark", nil, nil, nil),
            mk_node(@"AXPopUpButton", nil, @"Sidebar icon size", @"Sidebar icon size", nil, nil),
            mk_node(@"AXRadioButton", nil, @"Show scroll bars", nil, nil, nil),
        ]);
        FLMHContentObservation appObs = flmh_analyze_app_snapshot(appPane, FLMHPaneAppearance, YES);
        assert(appObs.observedPane == FLMHPaneAppearance);
        assert(appObs.targetMatchedGroups >= 3);
        assert(flmh_check_poll_ready(FLMHPaneAppearance, NO, dispBaseForApp, appObs));

        // 10. Network (ZH) and Desktop & Dock (EN + ZH)
        FLMHAppSnapshot *netPane = mk_settings_app(YES, NO, @"网络", NO, NO, @[
            mk_node(@"AXButton", nil, @"无线局域网", nil, @"MyPrivateHomeSSID", nil),
            mk_node(@"AXButton", nil, @"防火墙", nil, nil, nil),
            mk_node(@"AXButton", nil, @"其他服务", nil, nil, nil),
        ]);
        FLMHContentObservation netObs = flmh_analyze_app_snapshot(netPane, FLMHPaneNetwork, YES);
        assert(netObs.observedPane == FLMHPaneNetwork);
        assert(flmh_check_poll_ready(FLMHPaneNetwork, NO, appObs, netObs));

        FLMHAppSnapshot *deskPane = mk_settings_app(YES, NO, @"Desktop & Dock", NO, NO, @[
            mk_node(@"AXPopUpButton", nil, @"Position on screen", nil, nil, nil),
            mk_node(@"AXCheckBox", nil, @"Automatically hide and show the Dock", nil, nil, nil),
            mk_node(@"AXCheckBox", nil, @"Stage Manager", nil, nil, nil),
            mk_node(@"AXButton", nil, @"Hot Corners...", nil, nil, nil),
        ]);
        FLMHContentObservation deskObs = flmh_analyze_app_snapshot(deskPane, FLMHPaneDesktop, YES);
        assert(deskObs.observedPane == FLMHPaneDesktop);
        assert(flmh_check_poll_ready(FLMHPaneDesktop, NO, netObs, deskObs));

        // 11. open_failed formatting: non-zero exit code, never emits ready_ms
        memset(&res, 0, sizeof(res));
        res.status = FLMHStatusOpenFailed;
        res.launchWasCold = YES;
        res.openExitCode = 1;
        res.reason = "open_command_failed";
        assert(flmh_exit_code_for_status(res.status) == 6);
        NSString *sOpen = flmh_format_result(&res);
        assert([sOpen containsString:@"status=open_failed"]);
        assert(![sOpen containsString:@"ready_ms="]);

        puts("PASS: native desktop_ready.m predicate and state-machine proofs");
        return 0;
    }
}
"""
    flags = [
        "-DFLMH_DESKTOP_READY_NO_MAIN",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fobjc-arc",
        "-framework",
        "Foundation",
        "-framework",
        "AppKit",
        "-framework",
        "ApplicationServices",
    ]
    out = run_native(
        "desktop_ready_predicates",
        harness,
        "m",
        flags,
        extra_files={"desktop_ready.m": HELPER_M.read_text(encoding="utf-8")},
    )
    assert "PASS:" in out, out


def _make_stub_env(
    root: Path,
    queue_entries: list[tuple[int, str]],
    initially_running: bool = False,
    access_check: tuple[int, str] | None = None,
) -> dict[str, str]:
    fake_home = root / "home"
    fake_tmp = root / "tmp"
    stub_bin = root / "bin"
    state_dir = root / "state"
    log_dir = root / "logs"
    for d in (fake_home, fake_tmp, stub_bin, state_dir, log_dir):
        d.mkdir(parents=True, exist_ok=True)

    queue_file = state_dir / "queue.txt"
    queue_file.write_text(
        "\n".join(f"{rc}|{line}" for rc, line in queue_entries) + ("\n" if queue_entries else ""),
        encoding="utf-8",
    )
    access_file = state_dir / "access_check.txt"
    if access_check is not None:
        acc_rc, acc_line = access_check
        access_file.write_text(f"{acc_rc}|{acc_line}\n", encoding="utf-8")
    running_file = state_dir / "running"
    if initially_running:
        running_file.write_text("1\n", encoding="utf-8")

    # Sentinel: desktop-ready-probe.sh itself must never invoke 'open'.
    _write_exec(
        stub_bin / "open",
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log_dir}/open.log"
exit 99
""",
    )

    _write_exec(
        stub_bin / "osascript",
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log_dir}/osascript.log"
rm -f "{running_file}"
exit 0
""",
    )

    _write_exec(
        stub_bin / "clang",
        f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log_dir}/clang.log"
out=""
while [ $# -gt 0 ]; do
    if [ "$1" = "-o" ]; then
        shift
        out="$1"
    fi
    shift
done
[ -n "$out" ] || exit 1
cat > "$out" <<'HELPER'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >> "{log_dir}/helper.log"
is_check_access=0
if [ $# -gt 0 ]; then
    for arg in "$@"; do
        if [ "$arg" = "--check-access" ]; then
            is_check_access=1
            break
        fi
    done
fi
if [ "$is_check_access" = "1" ]; then
    af="{access_file}"
    if [ -s "$af" ]; then
        entry="$(head -n 1 "$af")"
        rc="${{entry%%|*}}"
        msg="${{entry#*|}}"
        if [ -n "$msg" ]; then
            printf '%s\\n' "$msg"
        fi
        exit "$rc"
    fi
    exit 0
fi
q="{queue_file}"
if [ ! -s "$q" ]; then
    echo "status=unobservable reason=stub_queue_exhausted"
    exit 5
fi
first="$(head -n 1 "$q")"
tail -n +2 "$q" > "${{q}}.next"
mv -f "${{q}}.next" "$q"
rc="${{first%%|*}}"
msg="${{first#*|}}"
if [ "$rc" = "0" ]; then
    touch "{running_file}"
fi
printf '%s\\n' "$msg"
exit "$rc"
HELPER
chmod 0700 "$out"
exit 0
""",
    )

    _write_exec(
        stub_bin / "pgrep",
        f"""#!/usr/bin/env bash
if [ "${{1:-}}" = "-x" ] && [ "${{2:-}}" = "System Settings" ]; then
    [ -f "{running_file}" ] && echo 4242 && exit 0
    exit 1
fi
echo 101
exit 0
""",
    )

    _write_exec(
        stub_bin / "ps",
        """#!/usr/bin/env bash
echo "Mon Dec 14 10:00:15 2026"
""",
    )

    _write_exec(
        stub_bin / "sysctl",
        f"""#!/usr/bin/env bash
if [ "${{1:-}}" = "-n" ] && [ "${{2:-}}" = "kern.boottime" ]; then
    echo "{{ sec = 1797213600, usec = 0 }} Mon Dec 14 10:00:00 2026"
    exit 0
fi
if [ "${{1:-}}" = "-n" ] && [ "${{2:-}}" = "debug.nvaccel_iop_xe_tl" ]; then
    cfile="{state_dir}/tl_calls"
    n=0
    [ -f "$cfile" ] && n="$(cat "$cfile")"
    n=$((n + 1))
    echo "$n" > "$cfile"
    if [ "$n" -eq 1 ]; then
        echo "frames 10 (us)"
        echo "8300 100 1200 100 400 100 8300 1 0 1"
    else
        echo "frames 12 (us)"
        echo "8300 100 1200 100 400 100 8300 1 0 1"
        echo "8400 100 1300 100 500 100 8400 2 0 1"
        echo "8500 100 1400 100 600 100 8500 3 0 1"
    fi
    exit 0
fi
exit 1
""",
    )

    _write_exec(
        stub_bin / "system_profiler",
        """#!/usr/bin/env bash
echo "      UI Looks like: 1536 x 1024 @ 120.00Hz"
""",
    )

    _write_exec(
        stub_bin / "shasum",
        """#!/usr/bin/env bash
echo "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef  /dev/null"
""",
    )

    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["TMPDIR"] = str(fake_tmp)
    env["PATH"] = f"{stub_bin}:/usr/bin:/bin:/usr/sbin:/sbin"
    return env


def _run_probe(args: list[str], env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(PROBE_SH), *args],
        cwd=REPO if cwd is None else cwd,
        env=env,
        capture_output=True,
        text=True,
    )


def _assert_no_tmp_leftovers(tmp_dir: Path) -> None:
    leftovers = list(tmp_dir.glob("flmh-desktop-ready.*"))
    assert not leftovers, f"Temporary build directory leaked: {leftovers}"


def test_probe_script_offline_scenarios() -> None:
    # 1. --dry-run: no compile, no launch, no quit, no permission check, writes only to isolated HOME.
    with tempfile.TemporaryDirectory(prefix="flmh-dr-dry-") as td:
        root = Path(td)
        env = _make_stub_env(root, [])
        res = _run_probe(["--dry-run", "--label", "drycheck", "--pane", "com.apple.Sound-Settings.extension"], env)
        assert res.returncode == 0, res.stderr
        assert "dry_run: skipped helper build, permission check, UI launch, and quit" in res.stdout
        assert "display_mode: 1536 x 1024 @ 120.00Hz" in res.stdout
        assert "boot_proc_offsets:" in res.stdout
        assert "boot_timeline:" not in res.stdout
        assert not (root / "logs/clang.log").exists(), "--dry-run must not compile"
        assert not (root / "logs/osascript.log").exists(), "--dry-run must not quit apps"
        assert not (root / "logs/open.log").exists(), "--dry-run must not open apps"
        assert not (root / "logs/helper.log").exists(), "--dry-run must not invoke helper"
        reports = list((root / "home/Library/Logs/flmh-kpi").glob("*-desktop-ready-drycheck.txt"))
        assert len(reports) == 1
        _assert_no_tmp_leftovers(root / "tmp")

        # The optional kernel query must stay offline here and never fail the probe.
        _write_exec(root / "bin/python3", """#!/usr/bin/env bash
if [[ "$1" == */boot_timeline.py && "$2" == --live ]]; then
    [ -z "${FAIL_TIMELINE:-}" ] || exit 1
    echo "boot_timeline: fixture"
    exit 0
fi
exec /usr/bin/python3 "$@"
""")
        for label, fail, expected in (("timeline", "", "fixture"), ("nolog", "1", "unavailable")):
            env["FAIL_TIMELINE"] = fail
            res = _run_probe(["--dry-run", "--label", label, "--boot-timeline"], env, cwd=root)
            assert res.returncode == 0, res.stderr
            assert f"boot_timeline: {expected}" in res.stdout, res.stdout
            assert "overall_status: ok (dry_run)" in res.stdout

    # 2. --no-quit + ready + warm switches + frame timeline (from non-repo cwd): must NEVER quit before or after.
    with tempfile.TemporaryDirectory(prefix="flmh-dr-ready-") as td:
        root = Path(td)
        env = _make_stub_env(
            root,
            [
                (0, "status=ready launch=existing ready_ms=145.2 baseline_page=unknown observed_page=displays matched_groups=3 controls=7 windows=1 frontmost=1 polls=4 observation=ax_content_controls_not_scanout"),
                (0, "status=ready launch=existing ready_ms=98.4 baseline_page=displays observed_page=appearance matched_groups=3 controls=8 windows=1 frontmost=1 polls=3 observation=ax_content_controls_not_scanout"),
                (0, "status=ready launch=existing ready_ms=110.1 baseline_page=appearance observed_page=network matched_groups=3 controls=6 windows=1 frontmost=1 polls=3 observation=ax_content_controls_not_scanout"),
            ],
            initially_running=True,
        )
        res = _run_probe(["--no-quit", "--label", "okrun", "--warm-switches", "2"], env, cwd=root)
        assert res.returncode == 0, f"rc={res.returncode}\n{res.stdout}\n{res.stderr}"
        assert not (root / "logs/osascript.log").exists(), "--no-quit must never quit System Settings before or after"
        assert not (root / "logs/open.log").exists()
        assert "pre_quit: skipped (--no-quit)" in res.stdout
        assert "post_quit: skipped (--no-quit)" in res.stdout
        assert "first_open (com.apple.Displays-Settings.extension): status=ready" in res.stdout
        assert "warm_switch_1 (com.apple.Appearance-Settings.extension): status=ready" in res.stdout
        assert "warm_switch_2 (com.apple.Network-Settings.extension): status=ready" in res.stdout
        assert "latch_proxy_during_probe:" not in res.stdout
        assert "frame_timeline_during_probe: enqueue_gap p95=8500 us max=8500 us;" in res.stdout
        assert "latch_proxy p95=8700 us max=8700 us >50ms=0/1;" in res.stdout
        assert "mark_p50=1300 us; signed_turn_p50=6400 us" in res.stdout
        assert "driver latch proxy, not scanout" in res.stdout
        assert "overall_status: ok" in res.stdout
        _assert_no_tmp_leftovers(root / "tmp")

    # 3. Non-zero failure/unobservable statuses under --no-quit: preserve diagnostics, no ready_ms, never quit.
    failure_cases = [
        ("noop", 4, "status=no_op launch=existing baseline_page=displays observed_page=displays baseline_frontmost=1 reason=already_on_target_page", "com.apple.Displays-Settings.extension", "0"),
        ("wrong", 7, "status=wrong_page launch=existing baseline_page=displays observed_page=displays baseline_unchanged=1 matched_groups=0 controls=7 windows=1 frontmost=1 polls=10 elapsed_ms=502.0 reason=observed_other_pane", "com.apple.Appearance-Settings.extension", "2"),
        ("perm", 3, "status=permission_denied launch=existing ax_trusted=0 reason=accessibility_permission_required", "com.apple.Displays-Settings.extension", "2"),
        ("timeout", 8, "status=timeout launch=cold baseline_page=none observed_page=unknown matched_groups=1 controls=3 windows=1 frontmost=1 polls=10 elapsed_ms=501.3 reason=target_controls_not_ready", "com.apple.Displays-Settings.extension", "2"),
        ("custom", 5, "status=unobservable launch=cold baseline_page=none observed_page=none matched_groups=0 controls=0 windows=0 frontmost=0 polls=0 reason=unsupported_pane", "com.apple.Sound-Settings.extension", "2"),
        ("openfail", 6, "status=open_failed launch=cold open_rc=1 reason=open_command_failed", "com.apple.Displays-Settings.extension", "2"),
    ]
    for tag, want_rc, line, pane, warm in failure_cases:
        with tempfile.TemporaryDirectory(prefix=f"flmh-dr-{tag}-") as td:
            root = Path(td)
            env = _make_stub_env(root, [(want_rc, line)], initially_running=True)
            res = _run_probe(["--no-quit", "--label", tag, "--pane", pane, "--warm-switches", warm], env)
            assert res.returncode == want_rc, f"{tag}: expected rc={want_rc}, got {res.returncode}\n{res.stdout}"
            assert not (root / "logs/osascript.log").exists(), f"{tag}: --no-quit must never quit"
            assert line in res.stdout, f"{tag}: missing diagnostic line"
            assert "ready_ms=" not in line and "ready_ms=" not in res.stdout.split("first_open", 1)[1]
            if warm != "0":
                assert "warm_switches: skipped" in res.stdout
            assert f"overall_status: failed (rc={want_rc})" in res.stdout
            _assert_no_tmp_leftovers(root / "tmp")

    # 4. Default mode (without --no-quit): quits running app before cold probe and cleans up after.
    with tempfile.TemporaryDirectory(prefix="flmh-dr-quit-") as td:
        root = Path(td)
        env = _make_stub_env(
            root,
            [(0, "status=ready launch=cold proc_ms=120.0 ready_ms=410.5 baseline_page=none observed_page=displays matched_groups=3 controls=7 windows=1 frontmost=1 polls=8 observation=ax_content_controls_not_scanout")],
            initially_running=True,
        )
        res = _run_probe(["--label", "coldrun", "--warm-switches", "0"], env)
        assert res.returncode == 0, f"rc={res.returncode}\n{res.stdout}\n{res.stderr}"
        osa_lines = (root / "logs/osascript.log").read_text(encoding="utf-8").splitlines()
        assert len(osa_lines) == 2, f"Expected pre-quit + post-quit (2 calls), got {osa_lines}"
        assert "pre_quit: quit_ok" in res.stdout and "post_quit: quit_ok" in res.stdout
        _assert_no_tmp_leftovers(root / "tmp")

    # 5. Default mode with System Settings already running: preflight permission_denied
    #    returns rc=3, preserves diagnostics, does not quit/launch/probe further, and cleans tmpdir.
    with tempfile.TemporaryDirectory(prefix="flmh-dr-preflight-perm-") as td:
        root = Path(td)
        perm_line = "status=permission_denied launch=existing ax_trusted=0 reason=accessibility_permission_required"
        decoy_line = "status=ready launch=cold ready_ms=111.0 baseline_page=none observed_page=displays matched_groups=3 controls=7 windows=1 frontmost=1 polls=2 observation=ax_content_controls_not_scanout"
        env = _make_stub_env(
            root,
            [(0, decoy_line)],
            initially_running=True,
            access_check=(3, perm_line),
        )
        res = _run_probe(["--label", "preflightperm", "--warm-switches", "2"], env)
        assert res.returncode == 3, f"expected rc=3, got {res.returncode}\n{res.stdout}\n{res.stderr}"
        assert perm_line in res.stdout, f"missing preflight diagnostic:\n{res.stdout}"
        assert "ready_ms=" not in res.stdout, f"permission_denied must never emit ready_ms:\n{res.stdout}"
        assert "overall_status: failed (rc=3)" in res.stdout, f"missing overall_status failed (rc=3):\n{res.stdout}"
        assert "first_open (" not in res.stdout, f"must not run first_open after preflight failure:\n{res.stdout}"
        assert "warm_switch_1 (" not in res.stdout, f"must not run warm switches after preflight failure:\n{res.stdout}"
        assert (root / "logs/clang.log").exists(), "helper must be compiled before access preflight"
        assert not (root / "logs/osascript.log").exists(), "preflight permission_denied must not quit System Settings"
        assert not (root / "logs/open.log").exists(), "preflight permission_denied must not launch System Settings"
        assert (root / "state/running").exists(), "System Settings running state must remain untouched"
        helper_lines = (root / "logs/helper.log").read_text(encoding="utf-8").splitlines()
        assert len(helper_lines) == 1, f"Expected only 1 preflight helper call, got {helper_lines}"
        assert "--check-access" in helper_lines[0], f"Expected --check-access preflight call, got {helper_lines}"
        assert "--pane com.apple.Displays-Settings.extension" in helper_lines[0], (
            f"Expected target --pane in preflight call, got {helper_lines}"
        )
        assert (root / "state/queue.txt").read_text(encoding="utf-8").strip() == f"0|{decoy_line}", (
            "preflight failure must not consume probe queue"
        )
        reports = list((root / "home/Library/Logs/flmh-kpi").glob("*-desktop-ready-preflightperm.txt"))
        assert len(reports) == 1
        assert perm_line in reports[0].read_text(encoding="utf-8")
        _assert_no_tmp_leftovers(root / "tmp")

    # 6. CLI validation rejects unsafe arguments before creating workdirs or invoking tools.
    with tempfile.TemporaryDirectory(prefix="flmh-dr-cli-") as td:
        root = Path(td)
        env = _make_stub_env(root, [])
        for bad_args in (
            ["--label", "../escape"],
            ["--label", "bad label"],
            ["--pane", "bad;rm"],
            ["--pane", "a..b"],
            ["--warm-switches", "-1"],
            ["--warm-switches", "99"],
            ["--timeout-ms", "10"],
            ["--label"],
            ["--bogus"],
        ):
            res = _run_probe(bad_args, env)
            assert res.returncode == 2, f"Expected rc=2 for {bad_args}, got {res.returncode}"
        assert not (root / "logs/clang.log").exists()
        assert not (root / "logs/osascript.log").exists()
        assert not (root / "logs/open.log").exists()
        assert not (root / "home/Library/Logs/flmh-kpi").exists()
        _assert_no_tmp_leftovers(root / "tmp")


def main() -> int:
    test_static_hygiene()
    test_native_helper_compile_and_predicates()
    test_probe_script_offline_scenarios()
    print("PASS: desktop_ready helper and desktop-ready-probe.sh offline regressions passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
