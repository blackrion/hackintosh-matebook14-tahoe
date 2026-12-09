/*
 * flmh-clamshell-sleepd -- Event-driven IOKit userspace daemon for lid-close sleep on FLMH-XX-PCB.
 *
 * Why: On macOS 26 Tahoe Modern Standby laptops (e.g. HUAWEI MateBook 14 2024 with XeGfxDisplay),
 * AppleACPILid updates IOPMrootDomain::AppleClamshellState reliably, but IOPMrootDomain keeps
 * AppleClamshellCausesSleep = No. Following L2 modern Hackintosh architecture (thin kernel,
 * policy in userspace), this zero-polling daemon listens to IOPMrootDomain interest notifications
 * and calls IOPMSleepSystem() only when all safety guards pass:
 *   1. AppleClamshellState transitions open -> closed and stays closed for --debounce-ms (default 1500 ms).
 *   2. IOPMrootDomain::SleepDisabled is false (respects `pmset disablesleep 1`).
 *   3. debug.xegfx_pm_state reports "pm_en 1" and "joined 1" (unless --allow-without-xegfx-pm).
 *   4. Not in clamshell-desktop mode (external display count <= 1 or on battery power).
 *   5. At least 10 s elapsed since last system wake.
 *
 * Build:
 *   clang -O2 -Wall -Wextra -Werror -framework IOKit -framework CoreFoundation \
 *     macos/clamshell-sleepd.c -o /usr/local/libexec/flmh-clamshell-sleepd
 */
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/IOMessage.h>
#include <IOKit/pwr_mgt/IOPM.h>
#include <IOKit/pwr_mgt/IOPMLib.h>
#include <IOKit/ps/IOPowerSources.h>
#include <IOKit/ps/IOPSKeys.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <time.h>

static bool gDryRun = false;
static bool gAllowNoXeGfxPm = false;
static bool gOneshot = false;
static double gDebounceSec = 1.5;
static bool gLastClosed = false;
static time_t gLastWakeEpoch = 0;
static time_t gLastSleepReqEpoch = 0;
static CFRunLoopTimerRef gDebounceTimer = NULL;
static io_service_t gRootDomain = IO_OBJECT_NULL;
static io_connect_t gPmConnect = IO_OBJECT_NULL;
static CFRunLoopRef gMainLoop = NULL;

static void
log_msg(const char *fmt, ...)
{
	time_t now = time(NULL);
	struct tm tm_now;
	char ts[32];
	va_list ap;

	localtime_r(&now, &tm_now);
	strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &tm_now);
	fprintf(stdout, "%s [clamshell-sleepd] ", ts);
	va_start(ap, fmt);
	vfprintf(stdout, fmt, ap);
	va_end(ap);
	fputc('\n', stdout);
	fflush(stdout);
}

static bool
read_root_bool(CFStringRef key, bool fallback)
{
	if (gRootDomain == IO_OBJECT_NULL)
		return fallback;
	CFTypeRef v = IORegistryEntryCreateCFProperty(gRootDomain, key, kCFAllocatorDefault, 0);
	if (v == NULL)
		return fallback;
	bool out = fallback;
	if (CFGetTypeID(v) == CFBooleanGetTypeID())
		out = CFBooleanGetValue((CFBooleanRef)v);
	CFRelease(v);
	return out;
}

static bool
xegfx_s0ix_pm_ready(void)
{
	char buf[384];
	size_t len = sizeof(buf) - 1;

	memset(buf, 0, sizeof(buf));
	if (sysctlbyname("debug.xegfx_pm_state", buf, &len, NULL, 0) != 0)
		return false;
	return strstr(buf, "pm_en 1") != NULL && strstr(buf, "joined 1") != NULL;
}

static int
count_connected_displays(void)
{
	io_iterator_t it = IO_OBJECT_NULL;
	CFMutableDictionaryRef match = IOServiceMatching("IODisplayConnect");
	int count = 0;

	if (match == NULL)
		return 1;
	if (IOServiceGetMatchingServices(kIOMainPortDefault, match, &it) == KERN_SUCCESS) {
		io_object_t obj;
		while ((obj = IOIteratorNext(it)) != IO_OBJECT_NULL) {
			count++;
			IOObjectRelease(obj);
		}
		IOObjectRelease(it);
	}
	return count > 0 ? count : 1;
}

static bool
is_on_ac_power(void)
{
	CFTypeRef info = IOPSCopyPowerSourcesInfo();
	if (info == NULL)
		return false;
	CFStringRef src = IOPSGetProvidingPowerSourceType(info);
	bool on_ac = (src != NULL && CFEqual(src, CFSTR(kIOPMACPowerKey)));
	CFRelease(info);
	return on_ac;
}

static bool
evaluate_should_sleep(const char **reason_out)
{
	const bool closed = read_root_bool(CFSTR("AppleClamshellState"), false);
	const bool sleep_disabled = read_root_bool(CFSTR("SleepDisabled"), true);
	const bool xegfx_ok = gAllowNoXeGfxPm || xegfx_s0ix_pm_ready();
	const int displays = count_connected_displays();
	const bool on_ac = is_on_ac_power();
	const time_t now = time(NULL);

	if (!closed) {
		*reason_out = "lid-open";
		return false;
	}
	if (sleep_disabled) {
		*reason_out = "sleep-disabled";
		return false;
	}
	if (!xegfx_ok) {
		*reason_out = "xegfx-s0ix-pm-not-armed";
		return false;
	}
	if (on_ac && displays > 1) {
		*reason_out = "external-display-on-ac";
		return false;
	}
	if (gLastWakeEpoch > 0 && (now - gLastWakeEpoch) < 10) {
		*reason_out = "post-wake-cooldown";
		return false;
	}
	if (gLastSleepReqEpoch > 0 && (now - gLastSleepReqEpoch) < 10) {
		*reason_out = "sleep-req-cooldown";
		return false;
	}
	*reason_out = "ok";
	return true;
}

static void
cancel_debounce_timer(void)
{
	if (gDebounceTimer != NULL) {
		CFRunLoopTimerInvalidate(gDebounceTimer);
		CFRelease(gDebounceTimer);
		gDebounceTimer = NULL;
	}
}

static void
debounce_fired(CFRunLoopTimerRef timer, void *info)
{
	(void)timer;
	(void)info;
	cancel_debounce_timer();

	const char *reason = "unknown";
	if (!evaluate_should_sleep(&reason)) {
		log_msg("lid-close ignored after debounce (%s)", reason);
		return;
	}
	if (gDryRun) {
		log_msg("DRY-RUN: would call IOPMSleepSystem() (lid closed, guards passed)");
		return;
	}
	gLastSleepReqEpoch = time(NULL);
	IOReturn kr = IOPMSleepSystem(gPmConnect);
	log_msg("lid closed -> IOPMSleepSystem() rc=0x%x", (unsigned)kr);
}

static void
schedule_debounce(void)
{
	cancel_debounce_timer();
	gDebounceTimer = CFRunLoopTimerCreate(
	    kCFAllocatorDefault,
	    CFAbsoluteTimeGetCurrent() + gDebounceSec,
	    0, 0, 0, debounce_fired, NULL);
	if (gDebounceTimer != NULL && gMainLoop != NULL)
		CFRunLoopAddTimer(gMainLoop, gDebounceTimer, kCFRunLoopDefaultMode);
}

static void
handle_clamshell_update(const char *src)
{
	const bool closed = read_root_bool(CFSTR("AppleClamshellState"), false);
	if (closed == gLastClosed)
		return;
	gLastClosed = closed;
	if (closed) {
		log_msg("lid closed (%s); debouncing %.1fs", src, gDebounceSec);
		schedule_debounce();
	} else {
		log_msg("lid opened (%s)", src);
		cancel_debounce_timer();
	}
}

static void
root_interest_cb(void *refcon, io_service_t service, natural_t msg_type, void *msg_arg)
{
	(void)refcon;
	(void)service;
	(void)msg_arg;
	if (msg_type == kIOPMMessageClamshellStateChange) {
		handle_clamshell_update("kIOPMMessageClamshellStateChange");
		return;
	}
	/* Also re-check on general power notifications in case AppleClamshellState flipped */
	handle_clamshell_update("kIOGeneralInterest");
}

static void
sys_power_cb(void *refcon, io_service_t service, natural_t msg_type, void *msg_arg)
{
	(void)refcon;
	(void)service;
	switch (msg_type) {
	case kIOMessageCanSystemSleep:
		IOAllowPowerChange(gPmConnect, (long)msg_arg);
		break;
	case kIOMessageSystemWillSleep:
		cancel_debounce_timer();
		IOAllowPowerChange(gPmConnect, (long)msg_arg);
		break;
	case kIOMessageSystemHasPoweredOn:
		gLastWakeEpoch = time(NULL);
		gLastClosed = read_root_bool(CFSTR("AppleClamshellState"), false);
		log_msg("system powered on (clamshell=%d)", gLastClosed ? 1 : 0);
		break;
	default:
		break;
	}
}

static void
on_signal(int sig)
{
	(void)sig;
	if (gMainLoop != NULL)
		CFRunLoopStop(gMainLoop);
}

static void
usage(const char *prog)
{
	fprintf(stderr,
	    "Usage: %s [--dry-run] [--oneshot] [--debounce-ms <ms>] [--allow-without-xegfx-pm]\n",
	    prog);
}

int
main(int argc, char **argv)
{
	for (int i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--dry-run") == 0) {
			gDryRun = true;
		} else if (strcmp(argv[i], "--oneshot") == 0) {
			gOneshot = true;
		} else if (strcmp(argv[i], "--allow-without-xegfx-pm") == 0) {
			gAllowNoXeGfxPm = true;
		} else if (strcmp(argv[i], "--debounce-ms") == 0 && i + 1 < argc) {
			long ms = strtol(argv[++i], NULL, 10);
			if (ms < 0 || ms > 30000) {
				fprintf(stderr, "ERROR: --debounce-ms must be 0..30000\n");
				return 2;
			}
			gDebounceSec = (double)ms / 1000.0;
		} else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
			usage(argv[0]);
			return 0;
		} else {
			usage(argv[0]);
			return 2;
		}
	}

	gRootDomain = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOPMrootDomain"));
	if (gRootDomain == IO_OBJECT_NULL) {
		fprintf(stderr, "ERROR: IOPMrootDomain not found\n");
		return 1;
	}

	if (gOneshot) {
		const char *reason = "unknown";
		bool would = evaluate_should_sleep(&reason);
		printf("clamshell=%d sleep_disabled=%d xegfx_pm=%d displays=%d ac=%d would_sleep=%d reason=%s\n",
		    read_root_bool(CFSTR("AppleClamshellState"), false) ? 1 : 0,
		    read_root_bool(CFSTR("SleepDisabled"), true) ? 1 : 0,
		    xegfx_s0ix_pm_ready() ? 1 : 0,
		    count_connected_displays(),
		    is_on_ac_power() ? 1 : 0,
		    would ? 1 : 0,
		    reason);
		IOObjectRelease(gRootDomain);
		return 0;
	}

	IONotificationPortRef pwr_port = NULL;
	io_object_t pwr_notifier = IO_OBJECT_NULL;
	gPmConnect = IORegisterForSystemPower(NULL, &pwr_port, sys_power_cb, &pwr_notifier);
	if (gPmConnect == IO_OBJECT_NULL || pwr_port == NULL) {
		fprintf(stderr, "ERROR: IORegisterForSystemPower failed\n");
		IOObjectRelease(gRootDomain);
		return 1;
	}

	IONotificationPortRef int_port = IONotificationPortCreate(kIOMainPortDefault);
	io_object_t int_notifier = IO_OBJECT_NULL;
	kern_return_t kr = IOServiceAddInterestNotification(
	    int_port, gRootDomain, kIOGeneralInterest, root_interest_cb, NULL, &int_notifier);
	if (kr != KERN_SUCCESS) {
		fprintf(stderr, "ERROR: IOServiceAddInterestNotification failed (0x%x)\n", (unsigned)kr);
		IONotificationPortDestroy(int_port);
		IODeregisterForSystemPower(&pwr_notifier);
		IOServiceClose(gPmConnect);
		IONotificationPortDestroy(pwr_port);
		IOObjectRelease(gRootDomain);
		return 1;
	}

	gMainLoop = CFRunLoopGetCurrent();
	CFRunLoopAddSource(gMainLoop, IONotificationPortGetRunLoopSource(pwr_port), kCFRunLoopDefaultMode);
	CFRunLoopAddSource(gMainLoop, IONotificationPortGetRunLoopSource(int_port), kCFRunLoopDefaultMode);

	signal(SIGINT, on_signal);
	signal(SIGTERM, on_signal);

	gLastClosed = read_root_bool(CFSTR("AppleClamshellState"), false);
	log_msg("started (dry_run=%d debounce=%.1fs allow_no_xegfx=%d xegfx_pm=%d sleep_disabled=%d clamshell=%d)",
	    gDryRun ? 1 : 0, gDebounceSec, gAllowNoXeGfxPm ? 1 : 0,
	    xegfx_s0ix_pm_ready() ? 1 : 0,
	    read_root_bool(CFSTR("SleepDisabled"), true) ? 1 : 0,
	    gLastClosed ? 1 : 0);

	CFRunLoopRun();

	cancel_debounce_timer();
	IOObjectRelease(int_notifier);
	IONotificationPortDestroy(int_port);
	IODeregisterForSystemPower(&pwr_notifier);
	IOServiceClose(gPmConnect);
	IONotificationPortDestroy(pwr_port);
	IOObjectRelease(gRootDomain);
	log_msg("exiting");
	return 0;
}
