#!/usr/bin/env python3
"""
macOS idle black-screen suppressor.
No tkinter, no pip dependencies. Uses only Python stdlib + system frameworks
(Cocoa via objc runtime, CoreGraphics) that ship with macOS.
"""

import ctypes
import ctypes.util
import datetime
import subprocess
import sys
import time

# --- Configuration ---
IDLE_TIMEOUT_SECONDS = 600
TARGET_PROCESS_BASE = "Jean-Paul_Software_Screen_Explosion"
STARTUP_TEST_SECONDS = 2.0

# Pause the idle timer when macOS reports another process is holding a
# PreventUserIdleDisplaySleep assertion (e.g. a video player)?
#
# OFF by default: on modern macOS the pmset summary almost always shows a
# non-zero count because system daemons (WindowServer, coreaudiod, Bluetooth
# stack, HDMI audio, etc.) hold these assertions for unrelated reasons, which
# causes false "System Blocked" reports. If you turn this on, the script will
# dump the raw `pmset -g assertions` output at startup so you can debug.
ENABLE_DISPLAY_BLOCK_CHECK = False

# ---------------------------------------------------------------------------
# Load frameworks
# ---------------------------------------------------------------------------
_libobjc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
_AppKit = ctypes.cdll.LoadLibrary(ctypes.util.find_library("AppKit"))
_Foundation = ctypes.cdll.LoadLibrary(ctypes.util.find_library("Foundation"))
_CoreGraphics = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))

_libobjc.objc_getClass.restype = ctypes.c_void_p
_libobjc.objc_getClass.argtypes = [ctypes.c_char_p]
_libobjc.sel_registerName.restype = ctypes.c_void_p
_libobjc.sel_registerName.argtypes = [ctypes.c_char_p]


def _cls(name):
    return _libobjc.objc_getClass(name)


def _sel(name):
    return _libobjc.sel_registerName(name)


def _msgsend(restype, *argtypes):
    proto = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)
    return proto(("objc_msgSend", _libobjc))


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


_CoreGraphics.CGGetActiveDisplayList.restype = ctypes.c_int32
_CoreGraphics.CGGetActiveDisplayList.argtypes = [
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint32),
    ctypes.POINTER(ctypes.c_uint32),
]
_CoreGraphics.CGDisplayBounds.restype = CGRect
_CoreGraphics.CGDisplayBounds.argtypes = [ctypes.c_uint32]
_CoreGraphics.CGMainDisplayID.restype = ctypes.c_uint32
_CoreGraphics.CGMainDisplayID.argtypes = []

_CoreGraphics.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
_CoreGraphics.CGEventSourceSecondsSinceLastEventType.argtypes = [
    ctypes.c_int32,
    ctypes.c_uint32,
]


# ---------------------------------------------------------------------------
# Idle time / display-blocked detection
# ---------------------------------------------------------------------------
def get_idle_time():
    """Return seconds since last HID input across the combined session."""
    try:
        return float(
            _CoreGraphics.CGEventSourceSecondsSinceLastEventType(0, 0xFFFFFFFF)
        )
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["ioreg", "-c", "IOHIDSystem", "-d", "1"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        for line in out.splitlines():
            if "HIDIdleTime" in line:
                val = line.rsplit("=", 1)[-1].strip()
                return int(val) / 1_000_000_000.0
    except Exception:
        pass
    return 0.0


def dump_pmset_assertions():
    """Log the raw pmset assertions output for debugging."""
    try:
        out = subprocess.check_output(
            ["pmset", "-g", "assertions"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except Exception as e:
        log(f"pmset dump failed: {e}")
        return
    log("pmset -g assertions (raw):")
    for line in out.splitlines():
        if line.strip():
            sys.stdout.write(f"  | {line}\n")
    sys.stdout.flush()


def is_display_sleep_blocked():
    """Only meaningful when ENABLE_DISPLAY_BLOCK_CHECK is True.

    Returns True only when a *non-Apple-daemon* process holds
    PreventUserIdleDisplaySleep in the per-process listing.
    """
    try:
        out = subprocess.check_output(
            ["pmset", "-g", "assertions"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except Exception:
        return False

    # Only consider lines in the "Listed by owning process:" section.
    in_listing = False
    for raw_line in out.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("Listed by owning process:"):
            in_listing = True
            continue
        if not in_listing:
            continue
        if "PreventUserIdleDisplaySleep" not in raw_line:
            continue
        # Skip things that look like Apple system daemons.
        lower = raw_line.lower()
        if any(
            skip in lower
            for skip in (
                "powerd",
                "kernel_task",
                "windowserver",
                "loginwindow",
                "coreaudiod",
                "com.apple.",
            )
        ):
            continue
        return True
    return False


# ---------------------------------------------------------------------------
# Process / sound helpers
# ---------------------------------------------------------------------------
def _run_quiet(cmd):
    try:
        subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3
        )
    except Exception:
        pass


def kill_screensavers_hybrid():
    _run_quiet(["pkill", "-f", TARGET_PROCESS_BASE])
    _run_quiet(["pkill", "-x", "ScreenSaverEngine"])
    _run_quiet(["pkill", "-x", "legacyScreenSaver"])
    _run_quiet(["pkill", "-x", "ScreenSaverAgent"])
    _run_quiet(["pkill", "-f", r"\.saver"])


def beep():
    try:
        subprocess.Popen(
            ["afplay", "/System/Library/Sounds/Ping.aiff"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        sys.stdout.write("\a")
        sys.stdout.flush()


def log(msg):
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    sys.stdout.write(f"\r[{ts}] {msg}".ljust(80) + "\n")
    sys.stdout.flush()


def print_status(val, state, active=False):
    if active:
        line = f"\r[State: {state}] Black Screen Active For: {val:.1f}s"
    else:
        line = (
            f"\r[State: {state}] Effective Idle: {val:.1f}s / {IDLE_TIMEOUT_SECONDS}s"
        )
    sys.stdout.write(line.ljust(79))
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Cocoa black window
# ---------------------------------------------------------------------------
_send_id = _msgsend(ctypes.c_void_p)
_send_id_id = _msgsend(ctypes.c_void_p, ctypes.c_void_p)
_send_id_double = _msgsend(ctypes.c_void_p, ctypes.c_double)
_send_void = _msgsend(None)
_send_void_id = _msgsend(None, ctypes.c_void_p)
_send_void_bool = _msgsend(None, ctypes.c_bool)
_send_void_long = _msgsend(None, ctypes.c_long)
_send_id_rect_ulong_ulong_bool = _msgsend(
    ctypes.c_void_p, CGRect, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool
)


def _screen_union_rect_cocoa():
    """Union of all active displays, converted to Cocoa (bottom-left) coords."""
    max_d = 32
    ids = (ctypes.c_uint32 * max_d)()
    count = ctypes.c_uint32(0)
    err = _CoreGraphics.CGGetActiveDisplayList(max_d, ids, ctypes.byref(count))

    if err != 0 or count.value == 0:
        mid = _CoreGraphics.CGMainDisplayID()
        r = _CoreGraphics.CGDisplayBounds(mid)
        h = r.size.height
        return CGRect(
            CGPoint(r.origin.x, h - r.origin.y - r.size.height),
            CGSize(r.size.width, r.size.height),
        )

    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    for i in range(count.value):
        r = _CoreGraphics.CGDisplayBounds(ids[i])
        min_x = min(min_x, r.origin.x)
        min_y = min(min_y, r.origin.y)
        max_x = max(max_x, r.origin.x + r.size.width)
        max_y = max(max_y, r.origin.y + r.size.height)

    mid = _CoreGraphics.CGMainDisplayID()
    main_r = _CoreGraphics.CGDisplayBounds(mid)
    h_main = main_r.size.height

    return CGRect(
        CGPoint(min_x, h_main - max_y),
        CGSize(max_x - min_x, max_y - min_y),
    )


class CocoaBlackWindow:
    def __init__(self):
        self.window = None
        self.app = None
        self._create()

    def _create(self):
        NSApplication = _cls(b"NSApplication")
        NSWindow = _cls(b"NSWindow")
        NSColor = _cls(b"NSColor")

        self.app = _send_id(NSApplication, _sel(b"sharedApplication"))
        _send_void_long(self.app, _sel(b"setActivationPolicy:"), 1)
        _send_void_bool(self.app, _sel(b"activateIgnoringOtherApps:"), True)
        try:
            _send_void(self.app, _sel(b"finishLaunching"))
        except Exception:
            pass

        rect = _screen_union_rect_cocoa()
        win_alloc = _send_id(NSWindow, _sel(b"alloc"))
        self.window = _send_id_rect_ulong_ulong_bool(
            win_alloc,
            _sel(b"initWithContentRect:styleMask:backing:defer:"),
            rect,
            0,      # NSWindowStyleMaskBorderless
            2,      # NSBackingStoreBuffered
            False,
        )
        if not self.window:
            raise RuntimeError("NSWindow initWithContentRect returned nil")

        _send_void_bool(self.window, _sel(b"setReleasedWhenClosed:"), False)
        black = _send_id(NSColor, _sel(b"blackColor"))
        _send_void_id(self.window, _sel(b"setBackgroundColor:"), black)
        _send_void_bool(self.window, _sel(b"setOpaque:"), True)
        _send_void_bool(self.window, _sel(b"setHasShadow:"), False)
        _send_void_long(self.window, _sel(b"setLevel:"), 2147483628)
        _send_void_long(
            self.window,
            _sel(b"setCollectionBehavior:"),
            (1 << 0) | (1 << 4) | (1 << 8),
        )

    def show(self):
        if not self.window:
            return
        _send_void_id(self.window, _sel(b"makeKeyAndOrderFront:"), None)
        self.pump(0.08)

    def hide(self):
        if not self.window:
            return
        _send_void_id(self.window, _sel(b"orderOut:"), None)
        self.pump(0.08)

    def pump(self, seconds):
        try:
            NSRunLoop = _cls(b"NSRunLoop")
            NSDate = _cls(b"NSDate")
            rl = _send_id(NSRunLoop, _sel(b"currentRunLoop"))
            end = _send_id_double(
                NSDate, _sel(b"dateWithTimeIntervalSinceNow:"), float(seconds)
            )
            _send_void_id(rl, _sel(b"runUntilDate:"), end)
        except Exception:
            time.sleep(seconds)

    def close(self):
        if self.window:
            try:
                _send_void_id(self.window, _sel(b"orderOut:"), None)
            except Exception:
                pass
            self.window = None


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------
def main():
    log("macOS idle black-screen suppressor initialized.")
    log(f"Idle timeout: {IDLE_TIMEOUT_SECONDS}s | Target: {TARGET_PROCESS_BASE}")
    if ENABLE_DISPLAY_BLOCK_CHECK:
        log("Display block check: ENABLED")
        dump_pmset_assertions()
    else:
        log("Display block check: DISABLED (pure idle-time based)")

    # Clean up strays from earlier runs of this script
    _run_quiet(["pkill", "-x", "caffeinate"])

    # --- Startup test ---
    win = None
    log(f"Startup test: showing black window for {STARTUP_TEST_SECONDS:.0f}s...")
    try:
        win = CocoaBlackWindow()
        win.show()
        deadline = time.time() + STARTUP_TEST_SECONDS
        while time.time() < deadline:
            win.pump(0.1)
        win.hide()
        log("Startup test OK. Black window displayed and dismissed.")
    except Exception as e:
        log(f"Startup test FAILED: {e}")
        log("Black window unavailable; falling back to pmset displaysleepnow.")
        win = None

    effective_idle_start = time.time()
    display_off = False
    display_off_start = 0.0

    while True:
        try:
            raw_idle = get_idle_time()

            blocked = False
            if ENABLE_DISPLAY_BLOCK_CHECK:
                blocked = is_display_sleep_blocked()

            # --- Black-screen state ---
            if display_off:
                if win is not None:
                    win.pump(0.15)

                if raw_idle < 1.5:
                    display_off = False
                    effective_idle_start = time.time()
                    if win is not None:
                        win.hide()
                    log("User returned. Black screen dismissed.")
                    print_status(0, "User Active")
                    continue

                kill_screensavers_hybrid()
                print_status(
                    time.time() - display_off_start,
                    "Black Screen Active",
                    active=True,
                )
                time.sleep(0.15)
                continue

            # --- Normal monitoring ---
            if raw_idle < 1.0:
                effective_idle_start = time.time()
                print_status(0, "User Active")

            elif blocked:
                effective_idle_start = time.time()
                print_status(0, "System Blocked")

            else:
                effective_idle = time.time() - effective_idle_start
                print_status(effective_idle, "Idling")

                if effective_idle >= IDLE_TIMEOUT_SECONDS:
                    beep()
                    log(
                        "Idle timeout reached! Killing screensavers and "
                        "engaging black screen."
                    )
                    kill_screensavers_hybrid()

                    if win is not None:
                        win.show()
                        log("Black screen engaged (Cocoa window).")
                    else:
                        _run_quiet(["pmset", "displaysleepnow"])
                        log("Display sleep triggered via pmset fallback.")

                    display_off = True
                    display_off_start = time.time()
                    effective_idle_start = time.time()

            time.sleep(0.2)

        except KeyboardInterrupt:
            log("Exiting (Ctrl+C).")
            if win is not None:
                win.close()
            break
        except Exception as e:
            log(f"Error: {e}")
            time.sleep(0.5)


if __name__ == "__main__":
    main()