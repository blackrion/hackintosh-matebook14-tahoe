// desktop_ready.m -- Native System Settings pane readiness observer for FLMH (#33).
//
// Uses public Foundation / AppKit / ApplicationServices APIs only:
//   - Non-prompting Accessibility check (kAXTrustedCheckOptionPrompt = @NO)
//   - Pre-open baseline capture (distinguishes cold launch vs existing process and no_op)
//   - Monotonic clock measurement from before /usr/bin/open to AX content-control observation
//   - Strict exclusion of sidebar, toolbar, navigation, window title, hidden/non-frontmost UI
//   - Bilingual (EN + ZH) pane-specific visible control/label matching for built-in panes
//
// NOTE: AX content-control readiness is an accessibility-tree observation and does NOT prove
// final display scanout or visual presentation correctness.

#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <Foundation/Foundation.h>

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static const int kMaxAXDepth = 24;
static const int kMaxAXNodes = 2000;

typedef NS_ENUM(NSInteger, FLMHPaneKind) {
    FLMHPaneNone = 0,
    FLMHPaneUnknown,
    FLMHPaneDisplays,
    FLMHPaneAppearance,
    FLMHPaneNetwork,
    FLMHPaneDesktop,
    FLMHPaneCustomUnsupported,
};

typedef NS_ENUM(NSInteger, FLMHProbeStatus) {
    FLMHStatusReady = 0,
    FLMHStatusNoOp,
    FLMHStatusPermissionDenied,
    FLMHStatusUnobservable,
    FLMHStatusOpenFailed,
    FLMHStatusWrongPage,
    FLMHStatusTimeout,
};

@interface FLMHNodeSnapshot : NSObject
@property (nonatomic, copy) NSString *role;
@property (nonatomic, copy) NSString *subrole;
@property (nonatomic, copy) NSString *identifier;
@property (nonatomic, copy) NSString *roleDescription;
@property (nonatomic, copy) NSString *title;
@property (nonatomic, copy) NSString *desc;
@property (nonatomic, copy) NSString *label;
@property (nonatomic, assign) BOOL hidden;
@property (nonatomic, assign) BOOL minimized;
@property (nonatomic, assign) BOOL isMain;
@property (nonatomic, assign) BOOL isFocused;
@property (nonatomic, assign) BOOL hasSize;
@property (nonatomic, assign) double width;
@property (nonatomic, assign) double height;
@property (nonatomic, copy) NSArray<FLMHNodeSnapshot *> *children;
@end

@implementation FLMHNodeSnapshot
@end

@interface FLMHAppSnapshot : NSObject
@property (nonatomic, assign) BOOL running;
@property (nonatomic, assign) pid_t pid;
@property (nonatomic, assign) BOOL frontmost;
@property (nonatomic, assign) BOOL appHidden;
@property (nonatomic, assign) AXError axError;
@property (nonatomic, assign) uint64_t processSeenNs;
@property (nonatomic, copy) NSArray<FLMHNodeSnapshot *> *windows;
@end

@implementation FLMHAppSnapshot
@end

typedef struct {
    FLMHPaneKind observedPane;
    int targetMatchedGroups;
    int observedMatchedGroups;
    int interactiveControls;
    int visibleWindows;
    BOOL frontmost;
    AXError axError;
    uint64_t contentFingerprint;
} FLMHContentObservation;

typedef struct {
    FLMHProbeStatus status;
    BOOL launchWasCold;
    BOOL axTrusted;
    BOOL hasProcMs;
    double procMs;
    BOOL hasReadyMs;
    double readyMs;
    BOOL hasElapsedMs;
    double elapsedMs;
    BOOL baselineFrontmost;
    BOOL hasBaselineUnchanged;
    BOOL baselineUnchanged;
    int openExitCode;
    int polls;
    FLMHPaneKind baselinePane;
    FLMHPaneKind observedPane;
    int matchedGroups;
    int interactiveControls;
    int visibleWindows;
    BOOL frontmost;
    AXError axError;
    const char *reason;
} FLMHProbeResult;

static const char *flmh_pane_name(FLMHPaneKind kind) {
    switch (kind) {
        case FLMHPaneNone:              return "none";
        case FLMHPaneUnknown:           return "unknown";
        case FLMHPaneDisplays:          return "displays";
        case FLMHPaneAppearance:        return "appearance";
        case FLMHPaneNetwork:           return "network";
        case FLMHPaneDesktop:           return "desktop";
        case FLMHPaneCustomUnsupported: return "custom_unsupported";
    }
    return "unknown";
}

static const char *flmh_status_name(FLMHProbeStatus status) {
    switch (status) {
        case FLMHStatusReady:            return "ready";
        case FLMHStatusNoOp:             return "no_op";
        case FLMHStatusPermissionDenied: return "permission_denied";
        case FLMHStatusUnobservable:     return "unobservable";
        case FLMHStatusOpenFailed:       return "open_failed";
        case FLMHStatusWrongPage:        return "wrong_page";
        case FLMHStatusTimeout:          return "timeout";
    }
    return "unobservable";
}

static int flmh_exit_code_for_status(FLMHProbeStatus status) {
    switch (status) {
        case FLMHStatusReady:            return 0;
        case FLMHStatusPermissionDenied: return 3;
        case FLMHStatusNoOp:             return 4;
        case FLMHStatusUnobservable:     return 5;
        case FLMHStatusOpenFailed:       return 6;
        case FLMHStatusWrongPage:        return 7;
        case FLMHStatusTimeout:          return 8;
    }
    return 1;
}

static BOOL flmh_is_valid_pane_extension(NSString *ext) {
    if (!ext || ext.length == 0 || ext.length > 128) return NO;
    if ([ext rangeOfString:@".."].location != NSNotFound) return NO;
    for (NSUInteger i = 0; i < ext.length; i++) {
        unichar c = [ext characterAtIndex:i];
        BOOL alnum = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
        BOOL extra = (c == '.' || c == '_' || c == '-');
        if (!alnum && !extra) return NO;
        if ((i == 0 || i + 1 == ext.length) && !alnum) return NO;
    }
    return YES;
}

static FLMHPaneKind flmh_pane_kind_for_extension(NSString *ext) {
    if (!flmh_is_valid_pane_extension(ext)) return FLMHPaneNone;
    if ([ext isEqualToString:@"com.apple.Displays-Settings.extension"]) return FLMHPaneDisplays;
    if ([ext isEqualToString:@"com.apple.Appearance-Settings.extension"]) return FLMHPaneAppearance;
    if ([ext isEqualToString:@"com.apple.Network-Settings.extension"]) return FLMHPaneNetwork;
    if ([ext isEqualToString:@"com.apple.Desktop-Settings.extension"]) return FLMHPaneDesktop;
    return FLMHPaneCustomUnsupported;
}

static BOOL flmh_str_contains_ci(NSString *haystack, NSString *needle) {
    if (!haystack || haystack.length == 0 || !needle || needle.length == 0) return NO;
    return [haystack rangeOfString:needle options:NSCaseInsensitiveSearch].location != NSNotFound;
}

static BOOL flmh_is_container_role(NSString *role) {
    if (!role) return NO;
    return [role isEqualToString:@"AXGroup"] ||
           [role isEqualToString:@"AXScrollArea"] ||
           [role isEqualToString:@"AXList"] ||
           [role isEqualToString:@"AXOutline"] ||
           [role isEqualToString:@"AXSplitGroup"] ||
           [role isEqualToString:@"AXToolbar"] ||
           [role isEqualToString:@"AXTabGroup"] ||
           [role isEqualToString:@"AXLayoutArea"];
}

static BOOL flmh_is_interactive_control_role(NSString *role) {
    if (!role) return NO;
    return [role isEqualToString:@"AXButton"] ||
           [role isEqualToString:@"AXCheckBox"] ||
           [role isEqualToString:@"AXSwitch"] ||
           [role isEqualToString:@"AXSlider"] ||
           [role isEqualToString:@"AXPopUpButton"] ||
           [role isEqualToString:@"AXRadioButton"] ||
           [role isEqualToString:@"AXMenuButton"] ||
           [role isEqualToString:@"AXComboBox"] ||
           [role isEqualToString:@"AXIncrementor"] ||
           [role isEqualToString:@"AXSegmentedControl"] ||
           [role isEqualToString:@"AXDisclosureTriangle"];
}

static BOOL flmh_text_marks_nav_container(NSString *text) {
    if (!text || text.length == 0) return NO;
    // Do not misclassify Appearance's "Sidebar icon size" / "边栏图标大小" setting as a sidebar container.
    if (flmh_str_contains_ci(text, @"sidebar icon") ||
        flmh_str_contains_ci(text, @"边栏图标") ||
        flmh_str_contains_ci(text, @"側邊欄圖像")) {
        return NO;
    }
    return flmh_str_contains_ci(text, @"sidebar") ||
           flmh_str_contains_ci(text, @"source list") ||
           flmh_str_contains_ci(text, @"toolbar") ||
           flmh_str_contains_ci(text, @"navigation") ||
           flmh_str_contains_ci(text, @"侧边栏") ||
           flmh_str_contains_ci(text, @"边栏") ||
           flmh_str_contains_ci(text, @"側邊欄") ||
           flmh_str_contains_ci(text, @"工具栏") ||
           flmh_str_contains_ci(text, @"工具列") ||
           flmh_str_contains_ci(text, @"导航") ||
           flmh_str_contains_ci(text, @"導覽");
}

static BOOL flmh_is_excluded_node(FLMHNodeSnapshot *node) {
    if (!node || node.hidden) return YES;
    if (node.hasSize && (node.width <= 0.0 || node.height <= 0.0)) return YES;

    NSString *role = node.role ?: @"";
    NSString *subrole = node.subrole ?: @"";

    if ([role isEqualToString:@"AXToolbar"] ||
        [role isEqualToString:@"AXMenuBar"] ||
        [role isEqualToString:@"AXMenuBarItem"] ||
        [role isEqualToString:@"AXMenu"] ||
        [role isEqualToString:@"AXMenuItem"] ||
        [role isEqualToString:@"AXOutline"] ||
        [role isEqualToString:@"AXSplitter"] ||
        [role isEqualToString:@"AXGrowArea"] ||
        [role isEqualToString:@"AXSheet"] ||
        [role isEqualToString:@"AXPopover"] ||
        [role isEqualToString:@"AXHelpTag"]) {
        return YES;
    }

    if ([subrole isEqualToString:@"AXOutlineRow"] ||
        [subrole isEqualToString:@"AXSourceList"] ||
        [subrole isEqualToString:@"AXSearchField"] ||
        [subrole isEqualToString:@"AXCloseButton"] ||
        [subrole isEqualToString:@"AXMinimizeButton"] ||
        [subrole isEqualToString:@"AXZoomButton"] ||
        [subrole isEqualToString:@"AXFullScreenButton"] ||
        [subrole isEqualToString:@"AXToolbarButton"] ||
        [subrole isEqualToString:@"AXTitleBar"]) {
        return YES;
    }

    if (flmh_is_container_role(role)) {
        if (flmh_text_marks_nav_container(node.identifier) ||
            flmh_text_marks_nav_container(node.roleDescription) ||
            flmh_text_marks_nav_container(node.desc)) {
            return YES;
        }
    }

    return NO;
}

static BOOL flmh_subtree_looks_like_sidebar(FLMHNodeSnapshot *node, int depth) {
    if (!node) return NO;
    NSString *role = node.role ?: @"";
    NSString *subrole = node.subrole ?: @"";

    if ([role isEqualToString:@"AXOutline"] ||
        [subrole isEqualToString:@"AXSourceList"] ||
        [subrole isEqualToString:@"AXOutlineRow"] ||
        [subrole isEqualToString:@"AXSearchField"]) {
        return YES;
    }
    if (flmh_is_container_role(role) &&
        (flmh_text_marks_nav_container(node.identifier) ||
         flmh_text_marks_nav_container(node.roleDescription) ||
         flmh_text_marks_nav_container(node.desc))) {
        return YES;
    }
    if (depth >= 4 || !flmh_is_container_role(role)) return NO;
    for (FLMHNodeSnapshot *child in node.children) {
        if (flmh_subtree_looks_like_sidebar(child, depth + 1)) return YES;
    }
    return NO;
}

static uint64_t flmh_fnv1a_mix_bytes(uint64_t hash, const void *data, size_t len) {
    const uint8_t *p = (const uint8_t *)data;
    for (size_t i = 0; i < len; i++) {
        hash ^= (uint64_t)p[i];
        hash *= 1099511628211ULL;
    }
    return hash;
}

static uint64_t flmh_fnv1a_mix_str(uint64_t hash, NSString *s) {
    if (!s || s.length == 0) return hash;
    const char *utf8 = [s UTF8String];
    if (!utf8) return hash;
    return flmh_fnv1a_mix_bytes(hash, utf8, strlen(utf8));
}

typedef struct {
    uint32_t displaysMask;
    uint32_t appearanceMask;
    uint32_t networkMask;
    uint32_t desktopMask;
    BOOL sawAppearanceLight;
    BOOL sawAppearanceDark;
    int interactiveControls;
    int visitedNodes;
    int contentNodes;
    uint64_t fingerprint;
} FLMHContentAccumulator;

static BOOL flmh_any_needle(NSString *text, const char *const *needles) {
    if (!text || text.length == 0) return NO;
    for (size_t i = 0; needles[i] != NULL; i++) {
        NSString *needle = [NSString stringWithUTF8String:needles[i]];
        if (needle && flmh_str_contains_ci(text, needle)) return YES;
    }
    return NO;
}

static BOOL flmh_exact_ci(NSString *text, const char *const *terms) {
    if (!text || text.length == 0) return NO;
    NSString *trimmed = [text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    for (size_t i = 0; terms[i] != NULL; i++) {
        NSString *term = [NSString stringWithUTF8String:terms[i]];
        if (term && [trimmed caseInsensitiveCompare:term] == NSOrderedSame) return YES;
    }
    return NO;
}

static uint32_t flmh_accumulate_text(FLMHContentAccumulator *acc, NSString *text) {
    if (!text || text.length == 0) return 0;
    uint32_t hitTag = 0;

    // Displays (com.apple.Displays-Settings.extension)
    static const char *const kDispRes[] = {
        "Larger Text", "More Space", "Show all resolutions", "Resolution",
        "更大字体", "更多空间", "显示所有分辨率", "分辨率", "解析度", NULL
    };
    static const char *const kDispRefresh[] = {
        "Refresh rate", "ProMotion", "刷新率", "更新頻率", NULL
    };
    static const char *const kDispBright[] = {
        "Automatically adjust brightness", "True Tone", "Brightness",
        "自动调节亮度", "原彩显示", "亮度", "原彩顯示", NULL
    };
    static const char *const kDispColor[] = {
        "Color profile", "Night Shift", "Preset",
        "颜色描述文件", "颜色配置", "夜览", "预设", "顏色描述檔", "夜覽", NULL
    };
    static const char *const kDispArrange[] = {
        "Arrange", "Rotation", "Main display", "Extended display", "Mirror for",
        "排列", "旋转", "主显示器", "扩展显示器", "旋轉", NULL
    };

    if (flmh_any_needle(text, kDispRes))     { acc->displaysMask |= (1u << 0); hitTag |= (1u << 0); }
    if (flmh_any_needle(text, kDispRefresh)) { acc->displaysMask |= (1u << 1); hitTag |= (1u << 1); }
    if (flmh_any_needle(text, kDispBright))  { acc->displaysMask |= (1u << 2); hitTag |= (1u << 2); }
    if (flmh_any_needle(text, kDispColor))   { acc->displaysMask |= (1u << 3); hitTag |= (1u << 3); }
    if (flmh_any_needle(text, kDispArrange)) { acc->displaysMask |= (1u << 4); hitTag |= (1u << 4); }

    // Appearance (com.apple.Appearance-Settings.extension)
    static const char *const kAppAccent[] = {
        "Accent color", "Highlight color", "Multicolor",
        "强调色", "高亮显示颜色", "多色", "強調色", "重點標示顏色", NULL
    };
    static const char *const kAppScroll[] = {
        "Show scroll bars", "Click in the scroll bar to",
        "Jump to the next page", "Jump to the spot that's clicked",
        "显示滚动条", "在滚动条中点按以", "跳至下一页", "跳至点按的位置",
        "顯示捲軸", "在捲軸中按一下以", NULL
    };
    static const char *const kAppSidebar[] = {
        "Sidebar icon size", "Allow wallpaper tinting in windows",
        "边栏图标大小", "允许窗口使用墙纸色调", "墙纸色调",
        "側邊欄圖像大小", "允許視窗使用背景圖片色調", NULL
    };
    static const char *const kAppStyle[] = {
        "Icon & widget style", "图标和小组件样式", NULL
    };
    static const char *const kAppLight[] = { "Light", "浅色", "淺色", NULL };
    static const char *const kAppDark[]  = { "Dark", "深色", NULL };

    if (flmh_any_needle(text, kAppAccent))  { acc->appearanceMask |= (1u << 0); hitTag |= (1u << 8); }
    if (flmh_any_needle(text, kAppScroll))  { acc->appearanceMask |= (1u << 1); hitTag |= (1u << 9); }
    if (flmh_any_needle(text, kAppSidebar)) { acc->appearanceMask |= (1u << 2); hitTag |= (1u << 10); }
    if (flmh_any_needle(text, kAppStyle))   { acc->appearanceMask |= (1u << 3); hitTag |= (1u << 11); }
    if (flmh_exact_ci(text, kAppLight))     { acc->sawAppearanceLight = YES; }
    if (flmh_exact_ci(text, kAppDark))      { acc->sawAppearanceDark = YES; }
    if (acc->sawAppearanceLight && acc->sawAppearanceDark) {
        acc->appearanceMask |= (1u << 3);
        hitTag |= (1u << 11);
    }

    // Network (com.apple.Network-Settings.extension)
    static const char *const kNetFirewall[] = { "Firewall", "防火墙", "防火牆", NULL };
    static const char *const kNetVpn[] = { "VPN", "Filters", "过滤", "过滤条件", "過濾條件", NULL };
    static const char *const kNetIfaces[] = {
        "Wi-Fi", "Ethernet", "Thunderbolt Bridge",
        "无线局域网", "以太网", "雷雳网桥", "乙太網路", NULL
    };
    static const char *const kNetServices[] = {
        "Other Services", "Set Service Order", "Add Service", "Make Service Inactive",
        "其他服务", "设定服务顺序", "添加服务", "其他服務", "設定服務順序", NULL
    };

    if (flmh_any_needle(text, kNetFirewall)) { acc->networkMask |= (1u << 0); hitTag |= (1u << 16); }
    if (flmh_any_needle(text, kNetVpn))      { acc->networkMask |= (1u << 1); hitTag |= (1u << 17); }
    if (flmh_any_needle(text, kNetIfaces))   { acc->networkMask |= (1u << 2); hitTag |= (1u << 18); }
    if (flmh_any_needle(text, kNetServices)) { acc->networkMask |= (1u << 3); hitTag |= (1u << 19); }

    // Desktop & Dock (com.apple.Desktop-Settings.extension)
    static const char *const kDeskDockGeom[] = {
        "Magnification", "Position on screen", "Minimize windows using",
        "Genie Effect", "Scale Effect",
        "放大", "屏幕上的位置", "最小化窗口时使用", "神奇效果", "缩放效果",
        "螢幕上的位置", "最小化視窗時使用", NULL
    };
    static const char *const kDeskDockBehavior[] = {
        "Automatically hide and show the Dock", "Animate opening applications",
        "Show indicators for open applications", "Show suggested and recent apps in Dock",
        "自动隐藏和显示程序坞", "打开应用程序时显示动画效果",
        "为打开的应用程序显示指示灯", "在程序坞中显示建议和最近使用的 App",
        "自動隱藏和顯示 Dock", NULL
    };
    static const char *const kDeskMission[] = {
        "Stage Manager", "Mission Control", "Hot Corners",
        "台前调度", "调度中心", "触发角", "幕前調度", "指揮中心", "熱點", NULL
    };
    static const char *const kDeskWidgets[] = {
        "Click wallpaper to reveal desktop", "Show Widgets", "Widget style",
        "iPhone Widgets", "Default web browser", "Drag windows to screen edges to tile",
        "点按墙纸以显示桌面", "显示小组件", "小组件样式", "默认网页浏览器",
        "将窗口拖到屏幕边缘以拼贴", "預設網頁瀏覽器", NULL
    };

    if (flmh_any_needle(text, kDeskDockGeom))     { acc->desktopMask |= (1u << 0); hitTag |= (1u << 24); }
    if (flmh_any_needle(text, kDeskDockBehavior)) { acc->desktopMask |= (1u << 1); hitTag |= (1u << 25); }
    if (flmh_any_needle(text, kDeskMission))      { acc->desktopMask |= (1u << 2); hitTag |= (1u << 26); }
    if (flmh_any_needle(text, kDeskWidgets))      { acc->desktopMask |= (1u << 3); hitTag |= (1u << 27); }

    return hitTag;
}

static int flmh_popcount32(uint32_t x) {
    int c = 0;
    while (x) {
        c += (int)(x & 1u);
        x >>= 1;
    }
    return c;
}

static void flmh_walk_content_node(FLMHNodeSnapshot *node, int depth, BOOL isWindowDirectChild, FLMHContentAccumulator *acc) {
    if (!node || depth > kMaxAXDepth || acc->visitedNodes >= kMaxAXNodes) return;
    if (flmh_is_excluded_node(node)) return;

    NSString *role = node.role ?: @"";

    // Ignore direct static text children of AXWindow (window title bar text).
    if (isWindowDirectChild && [role isEqualToString:@"AXStaticText"]) {
        return;
    }

    // For AXSplitGroup with multiple panes, skip any sidebar/navigation branch completely.
    if ([role isEqualToString:@"AXSplitGroup"] && node.children.count >= 2) {
        for (FLMHNodeSnapshot *child in node.children) {
            if (flmh_subtree_looks_like_sidebar(child, 0)) continue;
            flmh_walk_content_node(child, depth + 1, NO, acc);
        }
        return;
    }

    acc->visitedNodes++;
    if (flmh_is_interactive_control_role(role)) {
        acc->interactiveControls++;
    }

    BOOL isMeaningful = !flmh_is_container_role(role) ||
                        node.title.length > 0 ||
                        node.desc.length > 0 ||
                        node.label.length > 0;

    if (isMeaningful) {
        acc->contentNodes++;
        uint32_t hitTag = 0;
        if (![role isEqualToString:@"AXWindow"]) {
            hitTag |= flmh_accumulate_text(acc, node.title);
            hitTag |= flmh_accumulate_text(acc, node.desc);
            hitTag |= flmh_accumulate_text(acc, node.label);
        }

        // Fingerprint combines structural roles and matched allowlist bits only (no private UI text).
        acc->fingerprint = flmh_fnv1a_mix_str(acc->fingerprint, role);
        if (node.subrole.length > 0) {
            acc->fingerprint = flmh_fnv1a_mix_str(acc->fingerprint, node.subrole);
        }
        acc->fingerprint = flmh_fnv1a_mix_bytes(acc->fingerprint, &hitTag, sizeof(hitTag));
    }

    for (FLMHNodeSnapshot *child in node.children) {
        flmh_walk_content_node(child, depth + 1, NO, acc);
    }
}

static BOOL flmh_is_visible_standard_window(FLMHNodeSnapshot *win) {
    if (!win || win.hidden || win.minimized) return NO;
    if (win.hasSize && (win.width <= 0.0 || win.height <= 0.0)) return NO;
    if (win.role.length > 0 && ![win.role isEqualToString:@"AXWindow"]) return NO;
    if (win.subrole.length > 0 && ![win.subrole isEqualToString:@"AXStandardWindow"]) return NO;
    return YES;
}

static FLMHContentObservation flmh_analyze_app_snapshot(FLMHAppSnapshot *snap,
                                                        FLMHPaneKind targetPane,
                                                        BOOL requireFrontmost) {
    FLMHContentObservation obs;
    memset(&obs, 0, sizeof(obs));
    obs.observedPane = FLMHPaneNone;
    obs.axError = snap ? snap.axError : kAXErrorFailure;
    obs.frontmost = snap ? snap.frontmost : NO;

    if (!snap || !snap.running || snap.appHidden) {
        return obs;
    }
    if (snap.axError != kAXErrorSuccess) {
        return obs;
    }
    if (requireFrontmost && !snap.frontmost) {
        return obs;
    }

    NSMutableArray<FLMHNodeSnapshot *> *standardWins = [NSMutableArray array];
    NSMutableArray<FLMHNodeSnapshot *> *activeWins = [NSMutableArray array];
    for (FLMHNodeSnapshot *w in snap.windows) {
        if (!flmh_is_visible_standard_window(w)) continue;
        [standardWins addObject:w];
        if (w.isMain || w.isFocused) {
            [activeWins addObject:w];
        }
    }

    NSArray<FLMHNodeSnapshot *> *chosen = nil;
    if (activeWins.count > 0) {
        chosen = activeWins;
    } else if (!requireFrontmost && standardWins.count > 0) {
        chosen = @[standardWins.firstObject];
    } else if (requireFrontmost && snap.frontmost && standardWins.count == 1) {
        chosen = standardWins;
    }

    obs.visibleWindows = (int)chosen.count;
    if (chosen.count == 0) {
        return obs;
    }

    FLMHContentAccumulator acc;
    memset(&acc, 0, sizeof(acc));
    acc.fingerprint = 14695981039346656037ULL;

    for (FLMHNodeSnapshot *w in chosen) {
        // Deliberately do NOT read w.title / w.desc; inspect content subtree only.
        for (FLMHNodeSnapshot *child in w.children) {
            flmh_walk_content_node(child, 1, YES, &acc);
        }
    }

    obs.interactiveControls = acc.interactiveControls;
    obs.contentFingerprint = (acc.contentNodes > 0) ? acc.fingerprint : 0ULL;

    int counts[4] = {
        flmh_popcount32(acc.displaysMask),
        flmh_popcount32(acc.appearanceMask),
        flmh_popcount32(acc.networkMask),
        flmh_popcount32(acc.desktopMask),
    };
    FLMHPaneKind kinds[4] = {
        FLMHPaneDisplays,
        FLMHPaneAppearance,
        FLMHPaneNetwork,
        FLMHPaneDesktop,
    };

    for (int i = 0; i < 4; i++) {
        if (kinds[i] == targetPane) {
            obs.targetMatchedGroups = counts[i];
        }
    }

    int bestCount = 0;
    int secondCount = 0;
    FLMHPaneKind bestPane = FLMHPaneUnknown;
    for (int i = 0; i < 4; i++) {
        if (counts[i] > bestCount) {
            secondCount = bestCount;
            bestCount = counts[i];
            bestPane = kinds[i];
        } else if (counts[i] > secondCount) {
            secondCount = counts[i];
        }
    }

    if (acc.contentNodes == 0) {
        obs.observedPane = FLMHPaneNone;
    } else if (bestCount >= 2 && bestCount > secondCount && acc.interactiveControls >= 1) {
        obs.observedPane = bestPane;
        obs.observedMatchedGroups = bestCount;
    } else {
        obs.observedPane = FLMHPaneUnknown;
        obs.observedMatchedGroups = bestCount;
    }

    return obs;
}

static BOOL flmh_check_preconditions(BOOL axTrusted,
                                     FLMHPaneKind targetPane,
                                     BOOL baselineRunning,
                                     FLMHContentObservation baselineObs,
                                     FLMHProbeResult *outResult) {
    memset(outResult, 0, sizeof(*outResult));
    outResult->launchWasCold = !baselineRunning;
    outResult->axTrusted = axTrusted;
    outResult->baselinePane = baselineObs.observedPane;
    outResult->observedPane = baselineObs.observedPane;
    outResult->baselineFrontmost = baselineObs.frontmost;
    outResult->visibleWindows = baselineObs.visibleWindows;
    outResult->interactiveControls = baselineObs.interactiveControls;
    outResult->frontmost = baselineObs.frontmost;
    outResult->axError = baselineObs.axError;

    if (!axTrusted) {
        outResult->status = FLMHStatusPermissionDenied;
        outResult->reason = "accessibility_permission_required";
        return NO;
    }
    if (targetPane == FLMHPaneCustomUnsupported || targetPane == FLMHPaneNone || targetPane == FLMHPaneUnknown) {
        outResult->status = FLMHStatusUnobservable;
        outResult->reason = "unsupported_pane";
        return NO;
    }
    if (baselineRunning && baselineObs.observedPane == targetPane) {
        outResult->status = FLMHStatusNoOp;
        outResult->matchedGroups = baselineObs.targetMatchedGroups;
        outResult->reason = "already_on_target_page";
        return NO;
    }
    return YES;
}

static BOOL flmh_check_poll_ready(FLMHPaneKind targetPane,
                                  BOOL launchWasCold,
                                  FLMHContentObservation baselineObs,
                                  FLMHContentObservation currentObs) {
    if (targetPane != FLMHPaneDisplays &&
        targetPane != FLMHPaneAppearance &&
        targetPane != FLMHPaneNetwork &&
        targetPane != FLMHPaneDesktop) {
        return NO;
    }
    if (currentObs.axError != kAXErrorSuccess) return NO;
    if (!currentObs.frontmost) return NO;
    if (currentObs.visibleWindows < 1) return NO;
    if (currentObs.interactiveControls < 1) return NO;
    if (currentObs.observedPane != targetPane) return NO;

    if (!launchWasCold) {
        if (baselineObs.observedPane == targetPane) return NO;
        if (baselineObs.contentFingerprint != 0 &&
            currentObs.contentFingerprint == baselineObs.contentFingerprint) {
            return NO;
        }
    }
    return YES;
}

static void flmh_finalize_unready(FLMHPaneKind targetPane,
                                  BOOL launchWasCold,
                                  FLMHContentObservation baselineObs,
                                  FLMHContentObservation lastObs,
                                  BOOL sawProcessRunning,
                                  BOOL hasProcMs,
                                  double procMs,
                                  uint64_t elapsedNs,
                                  int polls,
                                  FLMHProbeResult *outResult) {
    memset(outResult, 0, sizeof(*outResult));
    outResult->launchWasCold = launchWasCold;
    outResult->axTrusted = YES;
    outResult->hasProcMs = hasProcMs;
    outResult->procMs = procMs;
    outResult->hasReadyMs = NO;
    outResult->hasElapsedMs = YES;
    outResult->elapsedMs = (double)elapsedNs / 1e6;
    outResult->polls = polls;
    outResult->baselinePane = baselineObs.observedPane;
    outResult->observedPane = lastObs.observedPane;
    outResult->matchedGroups = lastObs.targetMatchedGroups;
    outResult->interactiveControls = lastObs.interactiveControls;
    outResult->visibleWindows = lastObs.visibleWindows;
    outResult->frontmost = lastObs.frontmost;
    outResult->axError = lastObs.axError;

    if (!launchWasCold && baselineObs.contentFingerprint != 0) {
        outResult->hasBaselineUnchanged = YES;
        outResult->baselineUnchanged =
            (lastObs.contentFingerprint == baselineObs.contentFingerprint &&
             lastObs.observedPane == baselineObs.observedPane);
    }

    if (!sawProcessRunning) {
        outResult->status = FLMHStatusUnobservable;
        outResult->reason = "process_not_running";
    } else if (lastObs.axError == kAXErrorAPIDisabled) {
        outResult->status = FLMHStatusPermissionDenied;
        outResult->axTrusted = NO;
        outResult->reason = "ax_api_disabled";
    } else if (lastObs.axError != kAXErrorSuccess) {
        outResult->status = FLMHStatusUnobservable;
        outResult->reason = "ax_query_failed";
    } else if (!lastObs.frontmost) {
        outResult->status = FLMHStatusUnobservable;
        outResult->reason = "app_not_frontmost";
    } else if (lastObs.visibleWindows == 0) {
        outResult->status = FLMHStatusUnobservable;
        outResult->reason = "no_visible_standard_window";
    } else if (lastObs.observedPane != FLMHPaneNone &&
               lastObs.observedPane != FLMHPaneUnknown &&
               lastObs.observedPane != targetPane) {
        outResult->status = FLMHStatusWrongPage;
        outResult->reason = "observed_other_pane";
    } else if (lastObs.interactiveControls == 0) {
        outResult->status = FLMHStatusUnobservable;
        outResult->reason = "empty_content_area";
    } else {
        outResult->status = FLMHStatusTimeout;
        outResult->reason = "target_controls_not_ready";
    }
}

static NSString *flmh_format_result(const FLMHProbeResult *r) {
    NSMutableString *out = [NSMutableString stringWithFormat:@"status=%s launch=%s",
                            flmh_status_name(r->status),
                            r->launchWasCold ? "cold" : "existing"];

    if (r->status == FLMHStatusPermissionDenied) {
        [out appendFormat:@" ax_trusted=0 reason=%s", r->reason ?: "accessibility_permission_required"];
        return out;
    }
    if (r->status == FLMHStatusOpenFailed) {
        [out appendFormat:@" open_rc=%d reason=%s", r->openExitCode, r->reason ?: "open_command_failed"];
        return out;
    }
    if (r->status == FLMHStatusNoOp) {
        [out appendFormat:@" baseline_page=%s observed_page=%s baseline_frontmost=%d reason=%s",
                          flmh_pane_name(r->baselinePane),
                          flmh_pane_name(r->observedPane),
                          r->baselineFrontmost ? 1 : 0,
                          r->reason ?: "already_on_target_page"];
        return out;
    }
    if (r->status == FLMHStatusReady) {
        if (r->hasProcMs) {
            [out appendFormat:@" proc_ms=%.1f", r->procMs];
        }
        [out appendFormat:@" ready_ms=%.1f baseline_page=%s observed_page=%s matched_groups=%d controls=%d windows=%d frontmost=%d polls=%d observation=ax_content_controls_not_scanout",
                          r->readyMs,
                          flmh_pane_name(r->baselinePane),
                          flmh_pane_name(r->observedPane),
                          r->matchedGroups,
                          r->interactiveControls,
                          r->visibleWindows,
                          r->frontmost ? 1 : 0,
                          r->polls];
        return out;
    }

    // Unobservable / wrong_page / timeout: never emit ready_ms.
    if (r->hasProcMs) {
        [out appendFormat:@" proc_ms=%.1f", r->procMs];
    }
    [out appendFormat:@" baseline_page=%s observed_page=%s",
                      flmh_pane_name(r->baselinePane),
                      flmh_pane_name(r->observedPane)];
    if (r->hasBaselineUnchanged) {
        [out appendFormat:@" baseline_unchanged=%d", r->baselineUnchanged ? 1 : 0];
    }
    if (r->axError != kAXErrorSuccess) {
        [out appendFormat:@" ax_err=%d", (int)r->axError];
    }
    [out appendFormat:@" matched_groups=%d controls=%d windows=%d frontmost=%d polls=%d",
                      r->matchedGroups,
                      r->interactiveControls,
                      r->visibleWindows,
                      r->frontmost ? 1 : 0,
                      r->polls];
    if (r->hasElapsedMs) {
        [out appendFormat:@" elapsed_ms=%.1f", r->elapsedMs];
    }
    [out appendFormat:@" reason=%s", r->reason ?: "unknown"];
    return out;
}

#ifndef FLMH_DESKTOP_READY_NO_MAIN

static NSString *const kSystemSettingsBundleID = @"com.apple.systempreferences";
static const int kDefaultTimeoutMs = 15000;
static const int kDefaultPollMs = 50;

static uint64_t flmh_now_ns(void) {
    return clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
}

static BOOL flmh_ax_is_trusted_no_prompt(void) {
    NSDictionary *options = @{ (__bridge id)kAXTrustedCheckOptionPrompt : @NO };
    return AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)options) ? YES : NO;
}

static id flmh_ax_copy_attr(AXUIElementRef elem, CFStringRef attr, AXError *outErr) {
    CFTypeRef val = NULL;
    AXError err = AXUIElementCopyAttributeValue(elem, attr, &val);
    if (outErr) *outErr = err;
    if (err != kAXErrorSuccess || !val) {
        if (val) CFRelease(val);
        return nil;
    }
    return CFBridgingRelease(val);
}

static NSString *flmh_ax_copy_string(AXUIElementRef elem, CFStringRef attr) {
    id val = flmh_ax_copy_attr(elem, attr, NULL);
    if (![val isKindOfClass:[NSString class]]) return nil;
    NSString *s = (NSString *)val;
    return (s.length > 256) ? [s substringToIndex:256] : s;
}

static BOOL flmh_ax_copy_bool(AXUIElementRef elem, CFStringRef attr) {
    id val = flmh_ax_copy_attr(elem, attr, NULL);
    return [val isKindOfClass:[NSNumber class]] ? [(NSNumber *)val boolValue] : NO;
}

static BOOL flmh_ax_copy_size(AXUIElementRef elem, CGSize *outSize) {
    CFTypeRef val = NULL;
    AXError err = AXUIElementCopyAttributeValue(elem, kAXSizeAttribute, &val);
    if (err != kAXErrorSuccess || !val) {
        if (val) CFRelease(val);
        return NO;
    }
    BOOL ok = NO;
    if (CFGetTypeID(val) == AXValueGetTypeID() &&
        AXValueGetType((AXValueRef)val) == kAXValueTypeCGSize) {
        ok = AXValueGetValue((AXValueRef)val, kAXValueTypeCGSize, outSize) ? YES : NO;
    }
    CFRelease(val);
    return ok;
}

static BOOL flmh_role_allows_value_text(NSString *role) {
    if (!role) return NO;
    return [role isEqualToString:@"AXStaticText"] ||
           [role isEqualToString:@"AXButton"] ||
           [role isEqualToString:@"AXPopUpButton"] ||
           [role isEqualToString:@"AXRadioButton"] ||
           [role isEqualToString:@"AXCheckBox"] ||
           [role isEqualToString:@"AXSwitch"] ||
           [role isEqualToString:@"AXMenuButton"] ||
           [role isEqualToString:@"AXComboBox"];
}

static FLMHNodeSnapshot *flmh_snapshot_ax_node(AXUIElementRef elem, int depth, int *visited) {
    if (!elem || depth > kMaxAXDepth || *visited >= kMaxAXNodes) return nil;
    (*visited)++;

    FLMHNodeSnapshot *node = [[FLMHNodeSnapshot alloc] init];
    node.role = flmh_ax_copy_string(elem, kAXRoleAttribute);
    node.subrole = flmh_ax_copy_string(elem, kAXSubroleAttribute);
    node.identifier = flmh_ax_copy_string(elem, CFSTR("AXIdentifier"));
    node.roleDescription = flmh_ax_copy_string(elem, kAXRoleDescriptionAttribute);
    node.hidden = flmh_ax_copy_bool(elem, CFSTR("AXHidden"));

    CGSize sz = CGSizeZero;
    if (flmh_ax_copy_size(elem, &sz)) {
        node.hasSize = YES;
        node.width = sz.width;
        node.height = sz.height;
    }

    if ([node.role isEqualToString:@"AXWindow"]) {
        node.minimized = flmh_ax_copy_bool(elem, kAXMinimizedAttribute);
        node.isMain = flmh_ax_copy_bool(elem, kAXMainAttribute);
        node.isFocused = flmh_ax_copy_bool(elem, kAXFocusedAttribute);
    } else {
        node.desc = flmh_ax_copy_string(elem, kAXDescriptionAttribute);
    }

    // Prune excluded containers early to avoid walking sidebar/toolbar trees.
    if (flmh_is_excluded_node(node)) {
        return node;
    }

    if (![node.role isEqualToString:@"AXWindow"]) {
        node.title = flmh_ax_copy_string(elem, kAXTitleAttribute);
        if (flmh_role_allows_value_text(node.role)) {
            node.label = flmh_ax_copy_string(elem, kAXValueAttribute);
        }
    }

    id rawChildren = flmh_ax_copy_attr(elem, kAXChildrenAttribute, NULL);
    if ([rawChildren isKindOfClass:[NSArray class]]) {
        NSArray *arr = (NSArray *)rawChildren;
        NSMutableArray<FLMHNodeSnapshot *> *kids = [NSMutableArray arrayWithCapacity:arr.count];
        for (id childObj in arr) {
            if (*visited >= kMaxAXNodes) break;
            FLMHNodeSnapshot *childSnap = flmh_snapshot_ax_node((__bridge AXUIElementRef)childObj, depth + 1, visited);
            if (childSnap) [kids addObject:childSnap];
        }
        node.children = kids;
    }
    return node;
}

static NSRunningApplication *flmh_find_system_settings_app(void) {
    NSArray<NSRunningApplication *> *apps =
        [NSRunningApplication runningApplicationsWithBundleIdentifier:kSystemSettingsBundleID];
    for (NSRunningApplication *app in apps) {
        if (!app.isTerminated) return app;
    }
    return nil;
}

static FLMHAppSnapshot *flmh_capture_live_snapshot(void) {
    FLMHAppSnapshot *snap = [[FLMHAppSnapshot alloc] init];
    NSRunningApplication *app = flmh_find_system_settings_app();
    if (!app) {
        snap.running = NO;
        snap.axError = kAXErrorSuccess;
        snap.windows = @[];
        return snap;
    }

    snap.processSeenNs = flmh_now_ns();
    snap.running = YES;
    snap.pid = app.processIdentifier;
    snap.appHidden = app.isHidden;
    NSRunningApplication *front = [NSWorkspace sharedWorkspace].frontmostApplication;
    snap.frontmost = (front != nil && front.processIdentifier == app.processIdentifier);

    AXUIElementRef appElem = AXUIElementCreateApplication(app.processIdentifier);
    if (!appElem) {
        snap.axError = kAXErrorCannotComplete;
        snap.windows = @[];
        return snap;
    }
    AXUIElementSetMessagingTimeout(appElem, 0.25f);

    if (flmh_ax_copy_bool(appElem, CFSTR("AXHidden"))) {
        snap.appHidden = YES;
    }

    AXError err = kAXErrorSuccess;
    id rawWins = flmh_ax_copy_attr(appElem, kAXWindowsAttribute, &err);
    CFRelease(appElem);

    if (err == kAXErrorNoValue || err == kAXErrorAttributeUnsupported) {
        snap.axError = kAXErrorSuccess;
        snap.windows = @[];
        return snap;
    }
    if (err != kAXErrorSuccess) {
        snap.axError = err;
        snap.windows = @[];
        return snap;
    }

    snap.axError = kAXErrorSuccess;
    NSMutableArray<FLMHNodeSnapshot *> *wins = [NSMutableArray array];
    int visited = 0;
    if ([rawWins isKindOfClass:[NSArray class]]) {
        for (id winObj in (NSArray *)rawWins) {
            if (visited >= kMaxAXNodes) break;
            FLMHNodeSnapshot *w = flmh_snapshot_ax_node((__bridge AXUIElementRef)winObj, 0, &visited);
            if (w) [wins addObject:w];
        }
    }
    snap.windows = wins;
    return snap;
}

static int flmh_launch_open_url(NSString *url, uint64_t maxWaitNs, BOOL *outTimedOut) {
    if (outTimedOut) *outTimedOut = NO;
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/open"];
    task.arguments = @[url];
    task.standardOutput = [NSFileHandle fileHandleWithNullDevice];
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
    NSError *err = nil;
    if (![task launchAndReturnError:&err]) {
        return -1;
    }
    uint64_t start = flmh_now_ns();
    while (task.isRunning) {
        if ((flmh_now_ns() - start) >= maxWaitNs) {
            [task terminate];
            if (outTimedOut) *outTimedOut = YES;
            return -2;
        }
        usleep(10000);
    }
    return task.terminationStatus;
}

static void flmh_print_usage(FILE *fp, const char *prog) {
    fprintf(fp,
            "Usage: %s --pane <extension> [--timeout-ms <ms>] [--poll-ms <ms>]\n"
            "\n"
            "  --pane EXT        System Settings extension identifier\n"
            "  --timeout-ms MS   Observation timeout in milliseconds (default: %d)\n"
            "  --poll-ms MS      Poll interval in milliseconds (default: %d)\n",
            prog, kDefaultTimeoutMs, kDefaultPollMs);
}

static BOOL flmh_parse_int_range(const char *s, int lo, int hi, int *outVal) {
    if (!s || !*s) return NO;
    char *end = NULL;
    long v = strtol(s, &end, 10);
    if (!end || *end != '\0' || v < lo || v > hi) return NO;
    *outVal = (int)v;
    return YES;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        NSString *paneExt = nil;
        int timeoutMs = kDefaultTimeoutMs;
        int pollMs = kDefaultPollMs;
        BOOL checkAccessOnly = NO;

        for (int i = 1; i < argc; i++) {
            const char *arg = argv[i];
            if (strcmp(arg, "-h") == 0 || strcmp(arg, "--help") == 0) {
                flmh_print_usage(stdout, argv[0]);
                return 0;
            } else if (strcmp(arg, "--pane") == 0) {
                if (i + 1 >= argc) {
                    fprintf(stderr, "Missing value for --pane\n");
                    return 2;
                }
                paneExt = [NSString stringWithUTF8String:argv[++i]];
            } else if (strcmp(arg, "--timeout-ms") == 0) {
                if (i + 1 >= argc || !flmh_parse_int_range(argv[++i], 50, 120000, &timeoutMs)) {
                    fprintf(stderr, "Invalid --timeout-ms (expected integer 50..120000)\n");
                    return 2;
                }
            } else if (strcmp(arg, "--poll-ms") == 0) {
                if (i + 1 >= argc || !flmh_parse_int_range(argv[++i], 10, 1000, &pollMs)) {
                    fprintf(stderr, "Invalid --poll-ms (expected integer 10..1000)\n");
                    return 2;
                }
            } else if (strcmp(arg, "--check-access") == 0) {
                checkAccessOnly = YES;
            } else {
                fprintf(stderr, "Unknown option: %s\n", arg);
                flmh_print_usage(stderr, argv[0]);
                return 2;
            }
        }

        if (!paneExt || !flmh_is_valid_pane_extension(paneExt)) {
            fprintf(stderr, "Invalid or missing --pane extension\n");
            return 2;
        }

        FLMHPaneKind targetPane = flmh_pane_kind_for_extension(paneExt);
        BOOL axTrusted = flmh_ax_is_trusted_no_prompt();

        if (checkAccessOnly) {
            if (!axTrusted) {
                printf("status=permission_denied ax_trusted=0 reason=accessibility_permission_required\n");
                return flmh_exit_code_for_status(FLMHStatusPermissionDenied);
            }
            if (targetPane == FLMHPaneCustomUnsupported ||
                targetPane == FLMHPaneNone ||
                targetPane == FLMHPaneUnknown) {
                printf("status=unobservable ax_trusted=1 pane=%s reason=unsupported_pane\n",
                       flmh_pane_name(targetPane));
                return flmh_exit_code_for_status(FLMHStatusUnobservable);
            }
            printf("status=access_ok ax_trusted=1 pane=%s\n", flmh_pane_name(targetPane));
            return 0;
        }

        // Capture pre-open baseline without requiring frontmost, so an already-open
        // target pane in the background is still detected as no_op instead of fresh ready_ms.
        FLMHAppSnapshot *baselineSnap = axTrusted ? flmh_capture_live_snapshot() : nil;
        BOOL baselineRunning = baselineSnap ? baselineSnap.running : (flmh_find_system_settings_app() != nil);
        FLMHContentObservation baselineObs;
        memset(&baselineObs, 0, sizeof(baselineObs));
        baselineObs.observedPane = FLMHPaneNone;
        baselineObs.axError = kAXErrorSuccess;
        if (baselineSnap) {
            baselineObs = flmh_analyze_app_snapshot(baselineSnap, targetPane, NO);
        }

        FLMHProbeResult result;
        if (!flmh_check_preconditions(axTrusted, targetPane, baselineRunning, baselineObs, &result)) {
            printf("%s\n", [flmh_format_result(&result) UTF8String]);
            return flmh_exit_code_for_status(result.status);
        }

        BOOL launchWasCold = !baselineRunning;
        NSString *url = [NSString stringWithFormat:@"x-apple.systempreferences:%@", paneExt];
        uint64_t timeoutNs = (uint64_t)timeoutMs * 1000000ULL;
        uint64_t openBudgetNs = (timeoutNs < 5000000000ULL) ? timeoutNs : 5000000000ULL;

        uint64_t t0 = flmh_now_ns();
        BOOL openTimedOut = NO;
        int openRc = flmh_launch_open_url(url, openBudgetNs, &openTimedOut);
        if (openRc != 0) {
            memset(&result, 0, sizeof(result));
            result.status = FLMHStatusOpenFailed;
            result.launchWasCold = launchWasCold;
            result.axTrusted = YES;
            result.openExitCode = openRc;
            result.reason = openTimedOut ? "open_command_timeout" : "open_command_failed";
            printf("%s\n", [flmh_format_result(&result) UTF8String]);
            return flmh_exit_code_for_status(result.status);
        }

        int maxPolls = (timeoutMs / pollMs) + 4;
        if (maxPolls < 2) maxPolls = 2;

        BOOL sawRunning = !launchWasCold;
        BOOL hasProcMs = NO;
        double procMs = 0.0;
        int polls = 0;
        FLMHContentObservation lastObs;
        memset(&lastObs, 0, sizeof(lastObs));
        lastObs.observedPane = FLMHPaneNone;
        lastObs.axError = kAXErrorSuccess;

        while (polls < maxPolls) {
            BOOL timedOut = NO;
            @autoreleasepool {
                polls++;
                FLMHAppSnapshot *curSnap = flmh_capture_live_snapshot();
                uint64_t now = flmh_now_ns();
                if (curSnap.running) {
                    sawRunning = YES;
                    if (launchWasCold && !hasProcMs) {
                        hasProcMs = YES;
                        uint64_t procNs = (curSnap.processSeenNs >= t0) ? curSnap.processSeenNs : t0;
                        procMs = (double)(procNs - t0) / 1e6;
                    }
                }
                lastObs = flmh_analyze_app_snapshot(curSnap, targetPane, YES);
                if ((now - t0) >= timeoutNs) {
                    timedOut = YES;
                } else if (flmh_check_poll_ready(targetPane, launchWasCold, baselineObs, lastObs)) {
                    memset(&result, 0, sizeof(result));
                    result.status = FLMHStatusReady;
                    result.launchWasCold = launchWasCold;
                    result.axTrusted = YES;
                    result.hasProcMs = hasProcMs;
                    result.procMs = procMs;
                    result.hasReadyMs = YES;
                    result.readyMs = (double)(now - t0) / 1e6;
                    result.polls = polls;
                    result.baselinePane = baselineObs.observedPane;
                    result.observedPane = lastObs.observedPane;
                    result.matchedGroups = lastObs.targetMatchedGroups;
                    result.interactiveControls = lastObs.interactiveControls;
                    result.visibleWindows = lastObs.visibleWindows;
                    result.frontmost = lastObs.frontmost;
                    result.axError = lastObs.axError;
                    printf("%s\n", [flmh_format_result(&result) UTF8String]);
                    return flmh_exit_code_for_status(result.status);
                }
            }
            if (timedOut) {
                break;
            }
            usleep((useconds_t)pollMs * 1000u);
        }

        uint64_t elapsedNs = flmh_now_ns() - t0;
        flmh_finalize_unready(targetPane, launchWasCold, baselineObs, lastObs,
                              sawRunning, hasProcMs, procMs, elapsedNs, polls, &result);
        printf("%s\n", [flmh_format_result(&result) UTF8String]);
        return flmh_exit_code_for_status(result.status);
    }
}

#endif // FLMH_DESKTOP_READY_NO_MAIN
