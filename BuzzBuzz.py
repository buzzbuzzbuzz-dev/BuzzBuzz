# BuzzBuzz - lightweight, low-latency autoclicker for Windows
# Python 3, standard library only.
#   Run:        python BuzzBuzz.py
#   Build exe:  see build.bat (uses PyInstaller)

import base64
import ctypes
import gc
import json
import math
import os
import random
import sys
import threading
import time
import tkinter as tk
import zlib
from collections import deque
from ctypes import wintypes
from fractions import Fraction
from tkinter import font as tkfont

APP = "BuzzBuzz"
VERSION = "2.0.0"
_EXE_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))


def _config_dir():
    """Settings live in %APPDATA%\\BuzzBuzz (always writable, even when the exe
    sits in a protected folder). Falls back to the exe folder."""
    base = os.environ.get("APPDATA")
    if base:
        d = os.path.join(base, APP)
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except OSError:
            pass
    return _EXE_DIR


CONFIG_PATH = os.path.join(_config_dir(), "buzzbuzz_config.json")
OLD_CONFIG_PATH = os.path.join(_EXE_DIR, "lilfalls_config.json")   # one-time import

user32 = ctypes.WinDLL("user32")
kernel32 = ctypes.WinDLL("kernel32")
winmm = ctypes.WinDLL("winmm")

# ------------------------------------------------------------------ settings
DEFAULTS = {                      # everything here is stored in presets
    "cps": 12.0, "jitter": 0.0, "delay": 0.0,
    "double": False, "max_clicks": 0.0, "max_secs": 0.0,
    "target": "Mouse", "button": "Left", "send_key": 0x20,
    "mode": "Toggle",
    "toggle_key": [0x75], "stop_key": [0x76],  # F6 / F7 (each is a combo: a list of 1-3 keys)
    "roblox_only": True,
}
PRESET_KEYS = list(DEFAULTS)
HOLD_S = 0.008                    # fixed click hold time
TAP_S = 0.25                      # Both mode: press shorter than this = tap (latches on)

# Share codes carry everything except keybinds (everyone's mouse/keyboard differs)
CODE_PREFIX = "BB1-"
LEGACY_PREFIXES = ("LF1-",)      # codes made by the old lilfalls name still work
SHARE_KEYS = ["cps", "jitter", "delay", "double", "max_clicks", "max_secs",
              "target", "button", "send_key", "mode", "roblox_only"]
RANGES = {"cps": (0.5, 500), "jitter": (0, 100), "delay": (0, 5000),
          "max_clicks": (0, 10000000), "max_secs": (0, 86400)}
CHOICES = {"target": ("Mouse", "Keyboard"), "button": ("Left", "Right", "Middle"),
           "mode": ("Toggle", "Hold", "Both")}


def clean_value(k, v):
    """Validate one imported value. Raises ValueError on anything unexpected."""
    if k in RANGES:
        # NaN/Infinity are valid JSON to Python but would freeze the click loop
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError
        lo, hi = RANGES[k]
        return float(min(max(v, lo), hi))
    if k in CHOICES:
        if v not in CHOICES[k]:
            raise ValueError
        return v
    if k in ("double", "roblox_only"):
        if not isinstance(v, bool):
            raise ValueError
        return v
    if k == "send_key":              # keyboard keys only (VK 1-6 are mouse buttons)
        if isinstance(v, bool) or not isinstance(v, int) or not 8 <= v <= 254:
            raise ValueError
        return v
    if k in ("toggle_key", "stop_key"):
        return norm_combo(v)
    raise ValueError


MAX_COMBO = 3


def norm_combo(v):
    """A keybind is a list of 1-3 virtual-key codes held together, e.g. Ctrl + D.
    Old single-number keybinds still load (int -> [int], 0 -> none)."""
    if isinstance(v, bool):
        raise ValueError
    if isinstance(v, int):
        v = [v] if v else []
    if not isinstance(v, (list, tuple)) or len(v) > MAX_COMBO:
        raise ValueError
    out = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, int) or not 2 <= x <= 254:
            raise ValueError
        if x not in out:
            out.append(x)
    return out


def sanitize(d, base):
    """Copy of `base` with every valid value from `d` applied; junk is ignored."""
    out = dict(base)
    if isinstance(d, dict):
        for k in PRESET_KEYS:
            if k in d:
                try:
                    out[k] = clean_value(k, d[k])
                except ValueError:
                    pass
    return out


APP_DEFAULTS = {"on_top": True, "theme": "dark", "simple": False,
                "autostart": False, "total_clicks": 0,
                "preset": "Default", "presets": {}}

MOUSE_NAMES = {2: "Right Click", 4: "Middle Click", 5: "Mouse Back", 6: "Mouse Forward"}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
            0x2D, 0x2E, 0x5B, 0x5C, 0x6F, 0x90}
SCAN_RANGE = [v for v in range(2, 255) if v not in (3, 0x10, 0x11, 0x12)]
# Combos use the generic Shift/Ctrl/Alt codes (either side counts), not Left/Right ones
COMBO_RANGE = [v for v in range(2, 255) if v not in (3, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5)]
MOD_ORDER = {0x11: 0, 0x10: 1, 0x12: 2, 0x5B: 3, 0x5C: 3}     # modifiers first in a combo
MOD_NAMES = {0x10: "Shift", 0x11: "Ctrl", 0x12: "Alt"}
GENERIC = {0xA0: 0x10, 0xA1: 0x10, 0xA2: 0x11, 0xA3: 0x11, 0xA4: 0x12, 0xA5: 0x12}
KEY_ONLY_RANGE = [v for v in SCAN_RANGE if v > 6]      # no mouse buttons
BTN_VK = {"Left": 1, "Right": 2, "Middle": 4}
HINTS = {"Toggle": "Press once to start, press again to stop.",
         "Hold": "Clicks only while you hold the key. Stops the instant you let go.",
         "Both": "Quick tap latches clicking on; tap again to stop. "
                 "Hold the key longer than a quarter second and it stops when you let go. "
                 "Use Hold mode if you never want it to latch."}

PALETTES = {
    "dark": dict(bg="#0c0e14", side="#10131b", card="#161a25", card2="#1e2332", track="#2b3146",
                 border="#242a3b", fg="#eef0f6", muted="#8a91a6",
                 accent="#ffb21e", accent_h="#ffc552", on_accent="#1c1300",
                 good="#3ddc97", bad="#ff6b81"),
    "light": dict(bg="#f4f1ea", side="#ffffff", card="#ffffff", card2="#f3efe6", track="#ddd7c9",
                  border="#e8e3d6", fg="#1d1a14", muted="#7a7466",
                  accent="#f59e0b", accent_h="#d98906", on_accent="#2a1a00",
                  good="#12a36a", bad="#e0425a"),
}


def load_config():
    cfg = dict(DEFAULTS)
    cfg.update(APP_DEFAULTS)
    data = None
    for path in (CONFIG_PATH, OLD_CONFIG_PATH):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            break
        except Exception:
            continue
    if not isinstance(data, dict):
        data = {}
    cfg.update(sanitize(data, DEFAULTS))          # a damaged file can't crash the clicker
    if data.get("theme") in PALETTES:
        cfg["theme"] = data["theme"]
    for k in ("on_top", "simple", "autostart"):
        if isinstance(data.get(k), bool):
            cfg[k] = data[k]
    tc = data.get("total_clicks")
    if isinstance(tc, int) and not isinstance(tc, bool) and tc >= 0:
        cfg["total_clicks"] = tc
    cfg["presets"] = {}
    if isinstance(data.get("presets"), dict):
        for name, p in data["presets"].items():
            if isinstance(name, str) and isinstance(p, dict):
                cfg["presets"][name[:30]] = sanitize(p, DEFAULTS)
    cfg["presets"].setdefault("Default", dict(DEFAULTS))
    cfg["preset"] = data["preset"] if data.get("preset") in cfg["presets"] else "Default"
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    try:                                   # write-then-replace: a crash can't corrupt it
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        pass


# ------------------------------------------------------------- win32 helpers
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _IU(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _IU)]


user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowTextW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
kernel32.GetCurrentProcess.restype = ctypes.c_void_p
kernel32.GetCurrentThread.restype = ctypes.c_void_p
kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, wintypes.DWORD]
kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
kernel32.CreateWaitableTimerExW.restype = ctypes.c_void_p
kernel32.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR,
                                            wintypes.DWORD, wintypes.DWORD]
kernel32.SetWaitableTimer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_longlong),
                                      wintypes.LONG, ctypes.c_void_p, ctypes.c_void_p,
                                      wintypes.BOOL]
kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                           ctypes.c_void_p, wintypes.DWORD]

INPUT_SIZE = ctypes.sizeof(INPUT)


def mouse_input(flag):
    i = INPUT()
    i.type = 0
    i.u.mi.dwFlags = flag
    return i


MOUSE_INPUTS = {"Left": (mouse_input(0x2), mouse_input(0x4)),
                "Right": (mouse_input(0x8), mouse_input(0x10)),
                "Middle": (mouse_input(0x20), mouse_input(0x40))}
_key_cache = {}


def key_inputs(vk):
    if vk not in _key_cache:
        sc = user32.MapVirtualKeyW(vk, 0)

        def mk(up):
            i = INPUT()
            i.type = 1
            if sc:
                i.u.ki.wScan = sc
                i.u.ki.dwFlags = 0x8 | (1 if vk in EXTENDED else 0) | (2 if up else 0)
            else:
                i.u.ki.wVk = vk
                i.u.ki.dwFlags = 2 if up else 0
            return i
        _key_cache[vk] = (mk(False), mk(True))
    return _key_cache[vk]


def send(inp):
    user32.SendInput(1, ctypes.byref(inp), INPUT_SIZE)


def is_down(vk):
    return bool(vk) and bool(user32.GetAsyncKeyState(int(vk)) & 0x8000)


def combo_down(combo):
    """True only while EVERY key of the combo is held at the same time."""
    return bool(combo) and all(is_down(v) for v in combo)


def combo_sorted(keys):
    return sorted(keys, key=lambda v: (MOD_ORDER.get(v, 9), v))


def key_name(vk):
    vk = int(vk)
    if vk == 0:
        return "None"
    if vk in MOD_NAMES:
        return MOD_NAMES[vk]
    if vk in MOUSE_NAMES:
        return MOUSE_NAMES[vk]
    sc = user32.MapVirtualKeyW(vk, 0)
    if sc:
        buf = ctypes.create_unicode_buffer(64)
        if user32.GetKeyNameTextW((sc << 16) | ((1 << 24) if vk in EXTENDED else 0), buf, 64):
            return buf.value
    return "Key 0x%02X" % vk


def combo_text(combo):
    return " + ".join(key_name(v) for v in combo) if combo else "None"


def conflict_text(c):
    """Our own injected clicks/keys look like a real key press to GetAsyncKeyState,
    so a keybind that matches what we send would re-trigger itself."""
    t, st = list(c["toggle_key"]), list(c["stop_key"])
    used = set(t) | set(st)
    if t and st and (set(t) <= set(st) or set(st) <= set(t)):
        return "The start/stop keybind and the emergency stop keybind overlap, so they would fire together. Make them different."
    if c["target"] == "Mouse" and BTN_VK.get(c["button"], 1) in used:
        return "Your keybind includes the mouse button being clicked, so it would trigger itself. Pick another key."
    sk = int(c["send_key"])
    if c["target"] == "Keyboard" and ({sk, GENERIC.get(sk, sk)} & used):
        return "Your keybind includes the key being sent, so it would trigger itself. Pick another key."
    return ""


def roblox_focused():
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(user32.GetForegroundWindow(), buf, 256)
    return "roblox" in buf.value.lower()


def boost_process():
    """Stop Windows from throttling timers / CPU when the window is in the
    background, which is the main cause of random click stutter."""
    try:
        class PPT(ctypes.Structure):
            _fields_ = [("Version", wintypes.DWORD), ("ControlMask", wintypes.DWORD),
                        ("StateMask", wintypes.DWORD)]
        s = PPT(1, 0x1 | 0x4, 0)   # opt out of execution-speed + timer-resolution throttling
        kernel32.SetProcessInformation(kernel32.GetCurrentProcess(), 4,
                                       ctypes.byref(s), ctypes.sizeof(s))
    except Exception:
        pass
    try:
        kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x8000)  # above normal
        winmm.timeBeginPeriod(1)
    except Exception:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(1)
    except Exception:
        pass


class Timer:
    """High-resolution sleep (falls back to time.sleep on old Windows)."""

    def __init__(self):
        self.h = None
        self.due = ctypes.c_longlong()
        try:
            self.h = kernel32.CreateWaitableTimerExW(None, None, 0x2, 0x1F0003) or None
        except Exception:
            self.h = None

    def sleep(self, sec):
        if sec <= 0:
            return
        if self.h:
            self.due.value = -int(sec * 1e7)
            if kernel32.SetWaitableTimer(self.h, ctypes.byref(self.due), 0, None, None, False):
                kernel32.WaitForSingleObject(self.h, 1000)
                return
        time.sleep(sec)

    def wait(self, sec):             # accurate short wait: sleep, then spin the tail
        end = time.perf_counter() + sec
        if sec > 0.0015:
            self.sleep(sec - 0.001)
        while time.perf_counter() < end:
            pass


def set_autostart(on):
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                         r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                         winreg.KEY_SET_VALUE)
    if on:
        if getattr(sys, "frozen", False):
            cmd = '"%s"' % sys.executable
        else:
            cmd = '"%s" "%s"' % (sys.executable.replace("python.exe", "pythonw.exe"),
                                 os.path.abspath(sys.argv[0]))
        winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, cmd)
    else:
        for name in (APP, "lilfalls"):
            try:
                winreg.DeleteValue(key, name)
            except OSError:
                pass
    winreg.CloseKey(key)


# -------------------------------------------------------------------- engine
class Engine(threading.Thread):
    """Hotkeys + clicking live on one dedicated high-priority thread, so the
    GUI and the game's FPS can never delay a click."""

    def __init__(self, cfg):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.running = True
        self.paused = False        # True while a keybind is being captured
        self.active = False
        self.error = ""            # shown in the window if the loop ever hits a problem
        self.cmd = None            # "toggle" request from the GUI button
        self.src = "key"
        self.latched = False       # True = toggled on, False = only while key is held
        self.clicks = 0            # clicks in the current run (for limits)
        self.total = 0             # clicks since launch (for stats)
        self.ring = [0.0] * 256    # timestamps of the latest clicks (for the live CPS readout)
        self.ridx = 0
        self._next = 0.0
        self.t0 = 0.0

    def begin(self, src):
        now = time.perf_counter()
        self.src = src
        self.latched = src == "gui"
        self.clicks = 0
        self.t0 = now
        self._next = now + max(self.cfg["delay"], 0) / 1000.0
        self.active = True

    def click_once(self, c, tm):
        iv = 1.0 / min(max(c["cps"], 0.5), 500.0)
        hold = min(HOLD_S, iv * 0.45)
        if c["target"] == "Keyboard":
            down, up = key_inputs(int(c["send_key"]))
        else:
            down, up = MOUSE_INPUTS.get(c["button"], MOUSE_INPUTS["Left"])
        reps = 2 if c["double"] else 1
        t_click = time.perf_counter()
        for i in range(reps):
            send(down)
            try:
                if hold > 0:
                    tm.wait(hold)
            finally:
                send(up)
            if i + 1 < reps:
                tm.wait(min(0.02, iv * 0.2))
                if self.src == "key" and not self.latched and not combo_down(c["toggle_key"]):
                    break
        self.clicks += 1
        self.total += 1
        self.ring[self.ridx & 255] = t_click
        self.ridx += 1
        mc = int(c["max_clicks"])
        if mc > 0 and self.clicks >= mc:
            self.active = False
        j = max(c["jitter"], 0.0) / 100.0
        self._next += iv * (1 + random.uniform(-j, j))
        t = time.perf_counter()
        if self._next < t - iv * 2:          # lag spike: resync, never burst
            self._next = t + iv * 0.5

    def run(self):
        try:
            kernel32.SetThreadPriority(kernel32.GetCurrentThread(), 2)  # highest
        except Exception:
            pass
        tm = Timer()
        perf = time.perf_counter
        prev_t = prev_s = False
        ignore_release, press_t = False, 0.0
        fg_ok, fg_check = True, 0.0
        while self.running:
            try:
                c = self.cfg
                t_now = combo_down(c["toggle_key"])
                s_now = combo_down(c["stop_key"])
                if conflict_text(c):                 # our own clicks would read as a key press
                    t_now = s_now = False

                cmd = self.cmd
                if cmd:
                    self.cmd = None
                    if self.active:
                        self.active = False
                    else:
                        self.begin("gui")

                if self.paused:
                    self.active = False
                    prev_t, prev_s = t_now, s_now
                    tm.sleep(0.02)
                    continue

                if t_now != prev_t:
                    mode = c["mode"]
                    if t_now:                                    # key pressed
                        if mode == "Hold":
                            if not self.active:
                                self.begin("key")
                        elif mode == "Toggle":
                            if self.active:
                                self.active = False
                            else:
                                self.begin("key")
                                self.latched = True
                        else:                                    # Both
                            if self.active:
                                self.active = False
                                ignore_release = True
                            else:
                                self.begin("key")
                                ignore_release = False
                                press_t = perf()
                    else:                                        # key released
                        if self.active and self.src == "key":
                            if mode == "Hold":
                                self.active = False
                            elif mode == "Both" and not ignore_release:
                                if perf() - press_t >= TAP_S:
                                    self.active = False
                                else:
                                    self.latched = True
                if s_now and not prev_s:
                    self.active = False
                prev_t, prev_s = t_now, s_now

                if not self.active:
                    tm.sleep(0.004)          # idle: ~250 wakeups/s keeps CPU use minimal
                    continue

                now = perf()
                ms = c["max_secs"]
                if ms > 0 and now - self.t0 >= ms:
                    self.active = False
                    continue
                if c["roblox_only"]:
                    if now - fg_check > 0.1:
                        fg_ok, fg_check = roblox_focused(), now
                    if not fg_ok:
                        self._next = now + 0.05
                        tm.sleep(0.01)
                        continue

                if now >= self._next:
                    if c["mode"] == "Hold" and self.src == "key" and not combo_down(c["toggle_key"]):
                        self.active = False          # released: never send one more click
                        continue
                    self.click_once(c, tm)
                else:
                    rem = self._next - now
                    if rem > 0.0015:                 # sleep in short slices so hotkeys
                        tm.sleep(min(rem - 0.001, 0.002))   # stay instant; spin the tail
            except Exception as ex:      # never die silently: stop clicking, report, keep going
                self.active = False
                self.error = "Internal error: %r" % (ex,)
                tm.sleep(0.1)


# ----------------------------------------------------------------------- GUI
# The whole window is one canvas: rounded cards, switches, a slider and keycaps
# are drawn by hand, so it looks modern but still uses only the standard library
# (small exe, low RAM). Layout numbers are "logical" pixels; App.u scales them.
LW, LH = 900, 640            # logical window size
SIDE_W = 220                 # sidebar width
CX, CW = 248, 624            # content column: left edge and width
FAMILY = "Segoe UI"
HIST = 100                   # points in the live CPS graph (about 15 s)


def mix(a, b, t):
    """Blend two #rrggbb colours: t=0 gives a, t=1 gives b."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(round(x * (1 - t) + y * t)) for x, y in zip(ca, cb))


class Btn:
    """Rounded canvas button with a hover colour."""

    def __init__(self, app, x, y, w, h, text, cmd=None, kind="ghost", size=12,
                 radius=None, release=None):
        self.app, self.cmd, self.kind, self.hover = app, cmd, kind, False
        self.tag = app.uid()
        bg, _, fg = self.colors()
        self.bg = app.rr(x, y, w, h, h / 2 if radius is None else radius, bg,
                         outline=self.outline(), tags=(self.tag,))
        self.label = app.txt(x + w / 2, y + h / 2, text, size, True, fg, "center",
                             tags=(self.tag,))
        app.hot(self.tag, self.click, self.enter, self.leave, release)

    def outline(self):
        return self.app.P["border"] if self.kind == "ghost" else ""

    def colors(self):
        P = self.app.P
        if self.kind == "accent":
            base, hov, fg = P["accent"], P["accent_h"], P["on_accent"]
        elif self.kind == "danger":
            base, hov, fg = P["bad"], mix(P["bad"], "#ffffff", 0.18), "#ffffff"
        else:
            base, hov, fg = P["card2"], P["track"], P["fg"]
        return (hov if self.hover else base), hov, fg

    def paint(self):
        bg, _, fg = self.colors()
        self.app.cv.itemconfigure(self.bg, fill=bg, outline=self.outline())
        self.app.cv.itemconfigure(self.label, fill=fg)

    def set(self, text=None, kind=None):
        if kind is not None:
            self.kind = kind
        if text is not None:
            self.app.cv.itemconfigure(self.label, text=text)
        self.paint()

    def click(self):
        if self.cmd:
            self.cmd()

    def enter(self):
        self.hover = True
        self.paint()

    def leave(self):
        self.hover = False
        self.paint()


class App:
    NAV = (("clicker", "Clicker"), ("options", "Click options"),
           ("presets", "Presets"), ("settings", "Settings"))

    def __init__(self):
        self.cfg = load_config()
        self.base_total = int(self.cfg["total_clicks"])
        self.engine = Engine(self.cfg)
        self.capturing = self.wait_release = False
        self.cap_key, self.cap_best = None, []
        self.save_job = self.repeat_job = None
        self.page = "clicker"
        self.tags = ("page",)
        self.live, self.slive, self.kb, self.fonts, self.msgs = {}, {}, {}, {}, {}
        self.opt_cache = {}
        self.widgets, self.imgs = [], []
        self.samples = deque()
        self.history = deque([0.0] * HIST, maxlen=HIST)
        self.cps_val, self.was_active, self.pulse = 0.0, False, 0
        self.preset_scroll = 0
        self._uid = 0
        self.spark = None

        self.root = tk.Tk()
        self.root.title(APP)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", bool(self.cfg["on_top"]))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        dpi = self.root.winfo_fpixels("1i")
        # scale with the display, but never let the window be bigger than the screen
        self.u = max(0.6, min(dpi / 96.0, (sh - 90) / LH, (sw - 30) / LW))
        self.W, self.H = int(LW * self.u), int(LH * self.u)
        self.root.geometry("%dx%d+%d+%d" % (self.W, self.H, max(0, (sw - self.W) // 2),
                                            max(0, (sh - self.H) // 3)))
        self.logo = None
        try:
            self.logo = tk.PhotoImage(data=AVATAR_B64)             # 96 px cat
            self.root.iconphoto(True, self.logo)                   # window + taskbar icon
        except Exception:
            pass
        self.cv = tk.Canvas(self.root, width=self.W, height=self.H, bd=0,
                            highlightthickness=0)
        self.cv.pack()
        self.cv.bind("<Button-1>", lambda e: self.cv.focus_set(), add="+")
        self.cv.bind("<MouseWheel>", self.wheel)
        self.name_var = tk.StringVar()
        self.draw_all()
        self.engine.start()
        self.tick()

    # ------------------------------------------------------------ drawing kit
    @property
    def P(self):
        return PALETTES[self.cfg["theme"]]

    def uid(self):
        self._uid += 1
        return "w%d" % self._uid

    def font(self, size, bold=False):
        k = (size, bold)
        if k not in self.fonts:
            self.fonts[k] = tkfont.Font(family=FAMILY, size=-max(6, int(round(size * self.u))),
                                        weight="bold" if bold else "normal")
        return self.fonts[k]

    def tw(self, text, size, bold=False):
        return self.font(size, bold).measure(text) / self.u

    def rr(self, x, y, w, h, r, fill, outline="", tags=()):
        """Rounded rectangle: corners are computed arcs, so the radius is exact."""
        u = self.u
        x1, y1, x2, y2 = x * u, y * u, (x + w) * u, (y + h) * u
        r = min(r * u, (x2 - x1) / 2, (y2 - y1) / 2)
        n = 5 if r < 9 else 8                       # segments per corner
        pts = []
        for cx, cy, a0 in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0),
                           (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
            for i in range(n + 1):
                a = math.radians(a0 + 90.0 * i / n)
                pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
        return self.cv.create_polygon(pts, fill=fill, outline=outline, width=1,
                                      tags=self.tags + tuple(tags))

    def rect(self, x, y, w, h, fill, tags=()):
        u = self.u
        return self.cv.create_rectangle(x * u, y * u, (x + w) * u, (y + h) * u, fill=fill,
                                        outline="", width=0, tags=self.tags + tuple(tags))

    def oval(self, cx, cy, r, fill, outline="", width=1, tags=()):
        u = self.u
        return self.cv.create_oval((cx - r) * u, (cy - r) * u, (cx + r) * u, (cy + r) * u,
                                   fill=fill, outline=outline, width=width * u,
                                   tags=self.tags + tuple(tags))

    def txt(self, x, y, text, size=13, bold=False, color=None, anchor="w", tags=(), wrap=None):
        kw = {"width": wrap * self.u} if wrap else {}
        return self.cv.create_text(x * self.u, y * self.u, text=text, anchor=anchor,
                                   font=self.font(size, bold), fill=color or self.P["fg"],
                                   tags=self.tags + tuple(tags), **kw)

    def hot(self, tag, cmd=None, enter=None, leave=None, release=None):
        """Make everything with `tag` clickable, with a hand cursor and hover callbacks."""
        cv = self.cv
        if cmd:
            cv.tag_bind(tag, "<Button-1>", lambda e: cmd())
        if release:
            cv.tag_bind(tag, "<ButtonRelease-1>", lambda e: release())

        def on_enter(e):
            cv.config(cursor="hand2")
            if enter:
                enter()

        def on_leave(e):
            cv.config(cursor="")
            if leave:
                leave()
        cv.tag_bind(tag, "<Enter>", on_enter)
        cv.tag_bind(tag, "<Leave>", on_leave)

    def setit(self, item, **opts):
        """itemconfigure only when something actually changed (cheap 150 ms refresh)."""
        if self.opt_cache.get(item) != opts:
            self.opt_cache[item] = opts
            self.cv.itemconfigure(item, **opts)

    def clear_widgets(self):
        self.stop_repeat()
        for w in self.widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self.widgets = []

    def scaled_logo(self, logical_px):
        if not self.logo:
            return None
        target = max(8, int(round(logical_px * self.u)))
        f = Fraction(target, 96).limit_denominator(4)
        img = self.logo
        if f.numerator != 1:
            img = img.zoom(f.numerator)
        if f.denominator != 1:
            img = img.subsample(f.denominator)
        self.imgs.append(img)
        return img

    # --------------------------------------------------------- reusable pieces
    def card(self, x, y, w, h, title=None):
        P = self.P
        self.rr(x, y, w, h, 14, P["card"], outline=P["border"])
        if title:
            self.txt(x + 20, y + 20, title.upper(), 11, True, P["muted"])

    def header(self, title, sub):
        self.txt(CX, 44, title, 24, True)
        self.txt(CX, 72, sub, 12, False, self.P["muted"])

    def entry(self, x, y, w, h, var, readonly=False, size=12, justify="left"):
        P = self.P
        self.rr(x, y, w, h, 9, P["card2"], outline=P["border"])
        e = tk.Entry(self.cv, textvariable=var, relief="flat", bd=0, highlightthickness=0,
                     bg=P["card2"], fg=P["fg"], insertbackground=P["fg"],
                     font=self.font(size), justify=justify,
                     selectbackground=P["accent"], selectforeground=P["on_accent"])
        if readonly:
            e.config(state="readonly", readonlybackground=P["card2"])
        self.cv.create_window((x + 10) * self.u, (y + h / 2) * self.u, window=e, anchor="w",
                              width=(w - 20) * self.u, height=(h - 10) * self.u,
                              tags=self.tags)
        self.widgets.append(e)
        return e

    def switch(self, x, y, key):
        P, on = self.P, bool(self.cfg[key])
        tag = self.uid()
        self.rr(x, y, 46, 26, 13, P["accent"] if on else P["track"], tags=(tag,))
        self.oval(x + (33 if on else 13), y + 13, 9, P["on_accent"] if on else P["fg"],
                  tags=(tag,))

        def toggle():
            self.set(key, not self.cfg[key])
            self.draw_page()
        self.hot(tag, toggle)

    def seg_width(self, values, size=12, pad=18):
        return sum(self.tw(v, size, True) + 2 * pad for v in values) + 8

    def segmented(self, x, y, values, key, on_change=None, size=12, h=34, pad=18, right=None,
                  labels=None):
        P = self.P
        shown = [(labels or {}).get(v, v) for v in values]
        widths = [self.tw(v, size, True) + 2 * pad for v in shown]
        total = sum(widths) + 8
        if right is not None:
            x = right - total
        self.rr(x, y, total, h, h / 2, P["card2"], outline=P["border"])
        cx = x + 4
        for v, shown_v, wv in zip(values, shown, widths):
            sel = self.cfg[key] == v
            tag = self.uid()
            self.rr(cx, y + 4, wv, h - 8, (h - 8) / 2, P["accent"] if sel else P["card2"],
                    tags=(tag,))
            self.txt(cx + wv / 2, y + h / 2, shown_v, size, True,
                     P["on_accent"] if sel else P["muted"], "center", tags=(tag,))

            def pick(v=v):
                self.set(key, v)
                if on_change:
                    on_change()
                else:
                    self.draw_page()
            self.hot(tag, pick)
            cx += wv

    @staticmethod
    def fmt(v):
        return ("%.2f" % float(v)).rstrip("0").rstrip(".")

    def stepper(self, x, y, w, key, lo, hi, step, var=None, on_change=None, h=34):
        var = var or tk.StringVar()
        var.set(self.fmt(self.cfg[key]))
        bw = 30

        def apply(val):
            self.set(key, min(max(val, lo), hi))
            var.set(self.fmt(self.cfg[key]))
            if on_change:
                on_change(float(self.cfg[key]))

        def commit(event=None):
            try:
                apply(float(var.get().replace(",", ".")))
            except ValueError:
                var.set(self.fmt(self.cfg[key]))

        def bump(d):
            apply(float(self.cfg[key]) + d * step)

        Btn(self, x, y, bw, h, "-", lambda: self.start_repeat(lambda: bump(-1)), "ghost", 16,
            radius=9, release=self.stop_repeat)
        Btn(self, x + w - bw, y, bw, h, "+", lambda: self.start_repeat(lambda: bump(1)),
            "ghost", 16, radius=9, release=self.stop_repeat)
        e = self.entry(x + bw + 4, y, w - 2 * bw - 8, h, var, justify="center")
        e.bind("<Return>", lambda ev: (commit(), self.cv.focus_set()))
        e.bind("<FocusOut>", commit)
        e.bind("<Escape>", lambda ev: (var.set(self.fmt(self.cfg[key])), self.cv.focus_set()))
        return var

    def start_repeat(self, fn):
        self.stop_repeat()
        fn()
        self.repeat_job = self.root.after(400, lambda: self.repeat(fn))

    def repeat(self, fn):
        fn()
        self.repeat_job = self.root.after(70, lambda: self.repeat(fn))

    def stop_repeat(self, *_):
        if self.repeat_job:
            try:
                self.root.after_cancel(self.repeat_job)
            except Exception:
                pass
            self.repeat_job = None

    def slider(self, x, y, w, key, lo, hi, step, var=None):
        """Speed slider. Finer control at low speeds (square-root scale)."""
        P, u, tag = self.P, self.u, self.uid()
        self.rr(x - 12, y - 16, w + 24, 32, 10, P["card"], tags=(tag,))        # bigger hit area
        self.cv.create_line(x * u, y * u, (x + w) * u, y * u, width=6 * u, fill=P["track"],
                            capstyle="round", tags=self.tags + (tag,))
        bar = self.cv.create_line(x * u, y * u, x * u, y * u, width=6 * u, fill=P["accent"],
                                  capstyle="round", tags=self.tags + (tag,))
        knob = self.oval(x, y, 10, P["accent"], outline=P["card"], width=3, tags=(tag,))

        def draw(v):
            t = min(max((float(v) - lo) / (hi - lo), 0.0), 1.0) ** 0.5
            px = x + t * w
            self.cv.coords(bar, x * u, y * u, px * u, y * u)
            self.cv.coords(knob, (px - 10) * u, (y - 10) * u, (px + 10) * u, (y + 10) * u)

        def drag(e):
            t = min(max((e.x / u - x) / w, 0.0), 1.0)
            v = round((lo + t * t * (hi - lo)) / step) * step
            v = min(max(v, lo), hi)
            self.set(key, v)
            draw(self.cfg[key])
            if var is not None:
                var.set(self.fmt(self.cfg[key]))
        self.cv.tag_bind(tag, "<Button-1>", drag)
        self.cv.tag_bind(tag, "<B1-Motion>", drag)
        self.hot(tag)
        draw(self.cfg[key])
        return draw

    # ------------------------------------------------------------ keybinds
    def key_texts(self, key):
        v = self.cfg[key]
        if key in ("toggle_key", "stop_key"):
            return [key_name(k) for k in v] or ["None"]
        return [key_name(v)]

    def keybind(self, x, y, w, h, key):
        P = self.P
        tag = "kbf_" + key
        self.kb[key] = {"x": x, "y": y, "w": w, "h": h,
                        "field": self.rr(x, y, w, h, 10, P["card2"], outline=P["border"],
                                         tags=(tag,))}
        self.hot(tag, lambda: self.capture(key))
        self.kb_show(key)

    def kb_show(self, key, texts=None, prompt=None):
        kb = self.kb.get(key)
        if not kb:
            return
        P = self.P
        self.cv.delete("kbc_" + key)
        busy = self.capturing and self.cap_key == key
        self.cv.itemconfigure(kb["field"], outline=P["accent"] if busy else P["border"])
        cy, x0, t = kb["y"] + kb["h"] / 2, kb["x"] + 12, ("kbc_" + key,)
        if prompt:
            self.txt(x0, cy, prompt, 12, False, P["accent"], "w", tags=t)
            return
        texts = texts if texts is not None else self.key_texts(key)
        size = 12
        need = sum(self.tw(s, size, True) + 16 for s in texts) + 16 * (len(texts) - 1)
        if need > kb["w"] - 24:
            size = 10
        for i, s in enumerate(texts):
            cw = self.tw(s, size, True) + 16
            self.rr(x0, cy - 12, cw, 24, 6, P["track"], outline=P["border"], tags=t)
            self.txt(x0 + cw / 2, cy, s, size, True, P["fg"], "center", tags=t)
            x0 += cw
            if i < len(texts) - 1:
                self.txt(x0 + 8, cy, "+", size, True, P["muted"], "center", tags=t)
                x0 += 16

    def capture(self, key):
        if self.capturing:
            return
        self.capturing = self.wait_release = True
        self.cap_key, self.cap_best = key, []
        self.engine.paused = True
        self.kb_show(key, prompt="Press a key or combo...")
        self.poll_capture(key)

    def poll_capture(self, key):
        single = key == "send_key"            # the key we SEND is always one plain key
        rng = KEY_ONLY_RANGE if single else COMBO_RANGE
        down = [vk for vk in rng if user32.GetAsyncKeyState(vk) & 0x8000]
        finished = False
        if self.wait_release:
            if not down:
                self.wait_release = False
        elif single:
            if down:
                if down[0] != 0x1B:
                    self.cfg[key] = down[0]
                    self.queue_save()
                finished = True
        else:
            if len(down) > len(self.cap_best):          # biggest set held together wins
                self.cap_best = combo_sorted(down)[:MAX_COMBO]
                self.kb_show(key, texts=[key_name(v) for v in self.cap_best])
            elif not down and self.cap_best:            # everything released: done
                if self.cap_best != [0x1B]:
                    self.cfg[key] = list(self.cap_best)
                    self.queue_save()
                finished = True
        if finished:
            self.capturing = False
            self.engine.paused = False
            self.kb_show(key)
            return
        self.root.after(15, lambda: self.poll_capture(key))

    # ----------------------------------------------------------------- state
    def set(self, key, v):
        if key in RANGES:
            lo, hi = RANGES[key]
            v = float(min(max(v, lo), hi))
        self.cfg[key] = v
        if key == "on_top":
            self.root.attributes("-topmost", bool(v))
        elif key == "autostart":
            try:
                set_autostart(bool(v))
            except Exception:
                pass
        self.queue_save()

    def queue_save(self):
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(600, self.save)

    def save(self):
        self.save_job = None
        self.cfg["total_clicks"] = self.base_total + self.engine.total
        save_config(self.cfg)

    def say(self, text, good=True, slot="msg"):
        self.msgs[slot] = (text, good)
        self.show_msg()

    def show_msg(self):
        P = self.P
        for slot, (text, good) in self.msgs.items():
            item = self.live.get(slot)
            if item:
                self.cv.itemconfigure(item, text=text, fill=P["good"] if good else P["bad"])

    # ---------------------------------------------------------------- presets
    def preset_names(self):
        names = sorted(n for n in self.cfg["presets"] if n != "Default")
        return ["Default"] + names

    def snapshot(self):
        return {k: (list(self.cfg[k]) if isinstance(self.cfg[k], list) else self.cfg[k])
                for k in PRESET_KEYS}

    def load_preset(self, name):
        data = sanitize(self.cfg["presets"].get(name), DEFAULTS)
        for k in PRESET_KEYS:
            self.cfg[k] = list(data[k]) if isinstance(data[k], list) else data[k]
        self.cfg["preset"] = name
        self.queue_save()

    def pick_preset(self, name):
        self.load_preset(name)
        self.msgs.clear()
        self.draw_page()

    def save_as_new(self):
        name = self.name_var.get().strip()[:30]
        if not name:
            return self.say("Type a name first.", False)
        if name == "Default":
            return self.say("Pick a different name. Default is built in.", False)
        self.cfg["presets"][name] = self.snapshot()
        self.cfg["preset"] = name
        self.name_var.set("")
        self.queue_save()
        self.msgs = {"msg": ("Saved \"%s\"." % name, True)}
        self.draw_page()

    def update_selected(self):
        name = self.cfg["preset"]
        self.cfg["presets"][name] = self.snapshot()
        self.queue_save()
        self.say("Updated \"%s\" with your current settings." % name, True)

    def delete_selected(self):
        name = self.cfg["preset"]
        if name == "Default":
            return self.say("The Default preset can't be deleted.", False)
        self.cfg["presets"].pop(name, None)
        self.load_preset("Default")
        self.msgs = {"msg": ("Deleted \"%s\"." % name, True)}
        self.draw_page()

    def wheel(self, e):
        if self.page == "presets" and len(self.cfg["presets"]) > 5:
            self.preset_scroll += -1 if e.delta > 0 else 1
            self.draw_page()

    def make_code(self):
        vals = [self.cfg[k] for k in SHARE_KEYS]
        raw = json.dumps({"n": self.cfg["preset"], "v": vals}, separators=(",", ":")).encode()
        return CODE_PREFIX + base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode().rstrip("=")

    def parse_code(self, text):
        """Returns (name, settings). Only validated data is read, nothing is executed."""
        text = "".join(text.split())
        prefix = next((p for p in (CODE_PREFIX,) + LEGACY_PREFIXES if text.startswith(p)), None)
        if prefix is None or len(text) > 2000:
            raise ValueError("That doesn't look like a BuzzBuzz code.")
        body = text[len(prefix):]
        try:
            raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
            d = zlib.decompressobj()
            data = d.decompress(raw, 4096)
            if d.unconsumed_tail or not d.eof:
                raise ValueError
            obj = json.loads(data.decode())
            name = (str(obj["n"]).strip() or "Imported")[:30]
            vals = obj["v"]
            if len(vals) != len(SHARE_KEYS):
                raise ValueError
            return name, {k: clean_value(k, v) for k, v in zip(SHARE_KEYS, vals)}
        except Exception:
            raise ValueError("This code is damaged or incomplete. Copy it again.")

    def copy_code(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.make_code())
        self.say("Copied! Send it to a friend.", True, "msg2")

    def paste_code(self, var):
        try:
            var.set(self.root.clipboard_get().strip())
        except Exception:
            self.say("Nothing to paste.", False, "msg2")

    def do_import(self, text):
        try:
            name, vals = self.parse_code(text)
        except ValueError as err:
            return self.say(str(err), False, "msg2")
        base, n = name, 2
        while name in self.cfg["presets"] or name == "Default":
            name, n = "%s (%d)" % (base, n), n + 1
        data = self.snapshot()
        data.update(vals)
        self.cfg["presets"][name] = data
        self.load_preset(name)
        self.msgs = {"msg2": ("Imported as \"%s\". Your keybinds were kept." % name, True)}
        self.draw_page()

    # ------------------------------------------------------------------ pages
    def draw_all(self):
        self.cv.delete("all")
        self.clear_widgets()
        self.cv.configure(bg=self.P["bg"])
        self.opt_cache.clear()
        self.imgs = []
        self.draw_sidebar()
        self.draw_page()
        self.titlebar()

    def go(self, page):
        if page == self.page:
            return
        self.page = page
        self.msgs.clear()
        self.preset_scroll = 0
        self.draw_sidebar()
        self.draw_page()

    def draw_page(self):
        self.stop_repeat()
        self.cv.delete("page")
        self.clear_widgets()
        self.live, self.kb = {}, {}
        self.tags = ("page",)
        getattr(self, "page_" + self.page)()
        self.refresh_live()
        self.show_msg()

    def icon(self, kind, cx, cy, color):
        u, cv, t = self.u, self.cv, self.tags
        if kind == "clicker":
            pts = [(-5, -7), (-5, 6), (-1.5, 2.5), (1.5, 8), (3.5, 7), (0.5, 1.5), (5.5, 1.5)]
            flat = [c for px, py in pts for c in ((cx + px) * u, (cy + py) * u)]
            cv.create_polygon(flat, fill=color, outline=color, width=1, tags=t)
        elif kind == "options":
            for i, kx in zip((-5, 0, 5), (-3, 3, -1)):
                cv.create_line((cx - 7) * u, (cy + i) * u, (cx + 7) * u, (cy + i) * u,
                               width=1.6 * u, fill=color, tags=t)
                self.oval(cx + kx, cy + i, 2.4, color, tags=())
        elif kind == "presets":
            for i, ln in zip((-5, 0, 5), (7, 4, 6)):
                cv.create_line((cx - 7) * u, (cy + i) * u, (cx - 7 + 2 * ln) * u, (cy + i) * u,
                               width=2 * u, fill=color, capstyle="round", tags=t)
        else:
            self.oval(cx, cy, 6.5, "", outline=color, width=2)
            self.oval(cx, cy, 2, color)

    def draw_sidebar(self):
        P, cv = self.P, self.cv
        cv.delete("side")
        self.tags = ("side",)
        self.slive = {}
        self.rect(0, 0, SIDE_W, LH, P["side"])
        self.rect(SIDE_W - 1, 0, 1, LH, P["border"])
        cx, cy = SIDE_W / 2, 84
        self.oval(cx, cy, 49, "", outline=P["accent"], width=3)
        img = self.scaled_logo(88)
        if img:
            cv.create_image(cx * self.u, cy * self.u, image=img, tags=self.tags)
        self.txt(cx, 152, APP, 22, True, P["fg"], "center")
        self.txt(cx, 176, "autoclicker  \u00b7  v" + VERSION, 11, False, P["muted"], "center")
        y = 214
        for pid, label in self.NAV:
            tag, sel = self.uid(), pid == self.page
            bg = self.rr(14, y, SIDE_W - 28, 42, 11, P["card2"] if sel else P["side"], tags=(tag,))
            if sel:
                self.rr(14, y + 10, 4, 22, 2, P["accent"], tags=(tag,))
            col = P["accent"] if sel else P["muted"]
            self.icon(pid, 42, y + 21, col)
            self.txt(62, y + 21, label, 13, sel, P["fg"] if sel else P["muted"], tags=(tag,))
            self.hot(tag, lambda p=pid: self.go(p),
                     (lambda b=bg, s=sel: None if s else cv.itemconfigure(b, fill=P["card"])),
                     (lambda b=bg, s=sel: None if s else cv.itemconfigure(b, fill=P["side"])))
            y += 48
        # live status at the bottom
        self.rr(14, LH - 92, SIDE_W - 28, 72, 14, P["card"], outline=P["border"])
        self.slive["dot"] = self.oval(34, LH - 70, 5, P["muted"])
        self.slive["state"] = self.txt(48, LH - 70, "Idle", 13, True, P["fg"])
        self.slive["cps"] = self.txt(34, LH - 44, "0.0 clicks/s", 12, False, P["muted"])
        self.tags = ("page",)

    def page_clicker(self):
        P, c = self.P, self.cfg
        self.header("Clicker", "Pick your speed and keybinds, then switch to your game.")
        hy = 96
        self.card(CX, hy, CW, 176)
        self.live["pill"] = self.rr(CX + 20, hy + 18, 150, 26, 13, P["card2"])
        self.live["pdot"] = self.oval(CX + 35, hy + 31, 4, P["muted"])
        self.live["ptxt"] = self.txt(CX + 47, hy + 31, "IDLE", 11, True, P["muted"])
        self.live["stats"] = self.txt(CX + CW - 20, hy + 31, "", 11, False, P["muted"], "e")
        self.live["cps"] = self.txt(CX + 20, hy + 80, "0.0", 58, True, P["fg"])
        self.txt(CX + 22, hy + 122, "clicks per second", 12, False, P["muted"])
        self.live["btn"] = Btn(self, CX + CW - 190, hy + 60, 170, 52, "Start",
                               lambda: setattr(self.engine, "cmd", "toggle"), "accent", 16)
        sx, sy, sw, sh = CX + 20, hy + 134, CW - 40, 34
        self.cv.create_line(sx * self.u, (sy + sh) * self.u, (sx + sw) * self.u,
                            (sy + sh) * self.u, width=1, fill=P["border"], tags=self.tags)
        self.live["area"] = self.cv.create_polygon(0, 0, 0, 0, 0, 0, fill=mix(P["accent"], P["card"], 0.82),
                                                   outline="", tags=self.tags)
        self.live["line"] = self.cv.create_line(0, 0, 0, 0, fill=P["accent"], width=2 * self.u,
                                                smooth=True, tags=self.tags)
        self.spark = (sx, sy, sw, sh)
        self.draw_spark()

        sy2 = hy + 176 + 14
        self.card(CX, sy2, CW, 84, "Speed  (clicks per second)")
        var = tk.StringVar()
        draw = self.slider(CX + 36, sy2 + 56, 430, "cps", 1, 100, 0.5, var)
        self.stepper(CX + CW - 20 - 124, sy2 + 39, 124, "cps", 0.5, 500, 0.5, var, draw)

        ay = sy2 + 84 + 14
        self.card(CX, ay, CW, 232, "Activation")
        self.segmented(CX + 20, ay + 38, ("Toggle", "Hold", "Both"), "mode")
        self.txt(CX + 20, ay + 96, HINTS[c["mode"]], 12, False, P["muted"], wrap=CW - 40)
        for i, (key, label) in enumerate((("toggle_key", "START / STOP KEY"),
                                          ("stop_key", "EMERGENCY STOP KEY"))):
            tx = CX + 20 + i * 300
            self.txt(tx, ay + 138, label, 10, True, P["muted"])
            self.keybind(tx, ay + 152, 284, 40, key)
        self.txt(CX + 20, ay + 205, "Click a keybind, then press a key, a mouse button or a combo "
                 "like Shift + T. Esc cancels.", 11, False, P["muted"], wrap=CW - 40)
        self.live["warn"] = self.txt(CX + 20, ay + 222, "", 11, True, P["bad"], wrap=CW - 40)

    def row(self, x, w, cy, label, sub=None):
        self.txt(x, cy - (8 if sub else 0), label, 13, False)
        if sub:
            self.txt(x, cy + 10, sub, 11, False, self.P["muted"])

    def page_options(self):
        P, c = self.P, self.cfg
        self.header("Click options", "What gets clicked, and how.")
        y = 96
        self.card(CX, y, CW, 190, "Click")
        right = CX + CW - 20
        self.row(CX + 20, CW, y + 66, "Target")
        self.segmented(0, y + 49, ("Mouse", "Keyboard"), "target", right=right)
        if c["target"] == "Mouse":
            self.row(CX + 20, CW, y + 112, "Mouse button")
            self.segmented(0, y + 95, ("Left", "Right", "Middle"), "button", right=right)
        else:
            self.row(CX + 20, CW, y + 112, "Key to press")
            self.keybind(right - 220, y + 94, 220, 36, "send_key")
        self.row(CX + 20, CW, y + 158, "Double click", "Sends two clicks each time")
        self.switch(right - 46, y + 145, "double")

        y2 = y + 190 + 14
        half = (CW - 16) // 2
        self.card(CX, y2, half, 146, "Timing")
        self.card(CX + half + 16, y2, half, 146, "Limits  (0 = off)")
        for bx, rows in ((CX, (("Variation (%)", "jitter", 0, 100, 1),
                               ("Start delay (ms)", "delay", 0, 5000, 10))),
                         (CX + half + 16, (("Stop after clicks", "max_clicks", 0, 1000000, 10),
                                           ("Stop after seconds", "max_secs", 0, 100000, 1)))):
            for i, (label, key, lo, hi, step) in enumerate(rows):
                cy = y2 + 62 + i * 48
                self.txt(bx + 20, cy, label, 13)
                self.stepper(bx + half - 20 - 118, cy - 17, 118, key, lo, hi, step)
        self.card(CX, y2 + 146 + 14, CW, 78)
        self.txt(CX + 20, y2 + 146 + 14 + 24, "Variation changes the timing a little on every click.",
                 12, False, P["muted"])
        self.txt(CX + 20, y2 + 146 + 14 + 48, "Start delay waits before the first click. Limits stop "
                 "clicking by themselves.", 12, False, P["muted"])

    def page_presets(self):
        P = self.P
        self.header("Presets", "Save setups and share them with friends.")
        y = 96
        self.card(CX, y, CW, 262, "Your presets")
        names, rows, rh = self.preset_names(), 5, 36
        self.preset_scroll = min(max(self.preset_scroll, 0), max(0, len(names) - rows))
        lx, lw = CX + 20, 290
        for i in range(rows):
            idx = self.preset_scroll + i
            if idx >= len(names):
                break
            name, ry, tag = names[idx], y + 46 + i * (rh + 6), self.uid()
            sel = name == self.cfg["preset"]
            self.rr(lx, ry, lw, rh, 10, mix(P["accent"], P["card"], 0.84) if sel else P["card2"],
                    outline=P["accent"] if sel else P["border"], tags=(tag,))
            self.txt(lx + 14, ry + rh / 2, name, 13, sel, P["fg"], tags=(tag,))
            self.hot(tag, lambda n=name: self.pick_preset(n))
        if len(names) > rows:
            th = 5 * (rh + 6) - 6
            self.rr(lx + lw + 6, y + 46, 4, th, 2, P["track"])
            span = len(names) - rows
            bar = max(24, th * rows / len(names))
            self.rr(lx + lw + 6, y + 46 + (th - bar) * self.preset_scroll / span, 4, bar, 2, P["muted"])
        rx = CX + 340
        self.txt(rx, y + 56, "NAME FOR A NEW PRESET", 10, True, P["muted"])
        self.entry(rx, y + 72, 264, 36, self.name_var)
        Btn(self, rx, y + 120, 128, 36, "Save as new", self.save_as_new, "accent", 12, radius=10)
        Btn(self, rx + 136, y + 120, 128, 36, "Update", self.update_selected, "ghost", 12, radius=10)
        Btn(self, rx, y + 164, 264, 36, "Delete selected", self.delete_selected, "ghost", 12, radius=10)
        self.live["msg"] = self.txt(rx, y + 218, "", 11, True, P["good"], wrap=264)

        y2 = y + 262 + 14
        self.card(CX, y2, CW, 190, "Share your setup")
        self.txt(CX + 20, y2 + 46, "Codes hold your speed and click settings. Keybinds stay yours.",
                 12, False, P["muted"])
        code_var = tk.StringVar(value=self.make_code())
        self.entry(CX + 20, y2 + 70, 452, 36, code_var, readonly=True, size=11)
        Btn(self, CX + 20 + 464, y2 + 70, 120, 36, "Copy my code", self.copy_code, "ghost", 12, radius=10)
        imp = tk.StringVar()
        self.entry(CX + 20, y2 + 118, 352, 36, imp, size=11)
        Btn(self, CX + 20 + 364, y2 + 118, 90, 36, "Paste", lambda: self.paste_code(imp), "ghost", 12, radius=10)
        Btn(self, CX + 20 + 464, y2 + 118, 120, 36, "Import", lambda: self.do_import(imp.get()),
            "accent", 12, radius=10)
        self.live["msg2"] = self.txt(CX + 20, y2 + 170, "", 11, True, P["good"], wrap=CW - 40)

    def page_settings(self):
        P = self.P
        self.header("Settings", "Make BuzzBuzz behave the way you like.")
        y, right = 96, CX + CW - 20
        self.card(CX, y, CW, 212, "Options")
        for i, (key, label, sub) in enumerate((
                ("roblox_only", "Only click while Roblox is focused",
                 "Pauses clicking when another window is in front"),
                ("on_top", "Keep window on top", "Stays visible above your game"),
                ("autostart", "Start with Windows", "Launches BuzzBuzz when you sign in"))):
            cy = y + 62 + i * 58
            self.row(CX + 20, CW, cy, label, sub)
            self.switch(right - 46, cy - 13, key)
        y2 = y + 212 + 14
        self.card(CX, y2, CW, 84, "Appearance")
        self.txt(CX + 20, y2 + 56, "Theme", 13)
        self.segmented(0, y2 + 39, ("dark", "light"), "theme", on_change=self.draw_all, right=right,
                       labels={"dark": "Dark", "light": "Light"})
        y3 = y2 + 84 + 14
        self.card(CX, y3, CW, 140, "About")
        img = self.scaled_logo(64)
        if img:
            self.cv.create_image((CX + 20 + 32) * self.u, (y3 + 78) * self.u, image=img,
                                 tags=self.tags)
        self.oval(CX + 52, y3 + 78, 35, "", outline=P["accent"], width=2)
        self.txt(CX + 104, y3 + 52, "%s  v%s" % (APP, VERSION), 15, True)
        self.txt(CX + 104, y3 + 76, "A lightweight autoclicker for Windows.", 12, False, P["muted"])
        self.txt(CX + 104, y3 + 98, "Not affiliated with Roblox. Use at your own risk.", 12, False, P["muted"])
        self.txt(CX + 104, y3 + 120, "Settings are saved in %APPDATA%\\" + APP, 11, False, P["muted"])

    # ------------------------------------------------------------- live parts
    def draw_spark(self):
        if not self.spark or "line" not in self.live:
            return
        sx, sy, sw, sh = self.spark
        hist, u = list(self.history), self.u
        top = max(max(hist), 5.0, float(self.cfg["cps"]) * 1.15)
        n = len(hist)
        pts = [((sx + sw * i / (n - 1)), sy + sh - (v / top) * (sh - 3)) for i, v in enumerate(hist)]
        line = [c * u for p in pts for c in p]
        area = [sx * u, (sy + sh) * u] + line + [(sx + sw) * u, (sy + sh) * u]
        self.cv.coords(self.live["line"], *line)
        self.cv.coords(self.live["area"], *area)

    def refresh_live(self):
        e, P = self.engine, self.P
        act = e.active
        state = ("Clicking" if act else "Idle")
        col = P["good"] if act else P["muted"]
        if act:
            self.pulse ^= 1
        dot = col if (not act or self.pulse) else mix(P["good"], P["card"], 0.5)
        if "dot" in self.slive:
            self.setit(self.slive["dot"], fill=dot)
            self.setit(self.slive["state"], text=state)
            self.setit(self.slive["cps"], text="%.1f clicks/s" % self.cps_val)
        if self.page != "clicker" or "cps" not in self.live:
            return
        L = self.live
        self.setit(L["cps"], text="%.1f" % self.cps_val)
        self.setit(L["stats"], text="Session %s   \u00b7   All time %s" %
                   (format(e.total, ","), format(self.base_total + e.total, ",")))
        label = "IDLE"
        if act:
            label = "CLICKING \u00b7 " + ("ON" if e.latched else "HELD")
        self.setit(L["ptxt"], text=label, fill=col)
        self.setit(L["pdot"], fill=dot)
        self.setit(L["pill"], fill=mix(P["good"], P["card"], 0.86) if act else P["card2"])
        want = ("Stop", "danger") if act else ("Start", "accent")
        if getattr(self, "_btn_state", None) != want or self.opt_cache.get("btn_id") != L["btn"].bg:
            self._btn_state = want
            self.opt_cache["btn_id"] = L["btn"].bg
            L["btn"].set(*want)
        self.setit(L["warn"], text=conflict_text(self.cfg) or e.error)
        if act or any(self.history):
            self.draw_spark()

    def measure_cps(self):
        """Speed from the engine's own click timestamps (not from screen-refresh timing),
        averaged over a window and smoothed, so the number stays steady."""
        e, now = self.engine, time.perf_counter()
        cps = max(float(self.cfg["cps"]), 0.5)
        window, stale = max(2.5, 8.0 / cps), max(0.6, 2.5 / cps)
        ring, idx, stamps = e.ring, e.ridx, []
        for i in range(min(idx, len(ring))):
            t = ring[(idx - 1 - i) % len(ring)]
            if now - t > window:
                break
            stamps.append(t)
        if not stamps or now - stamps[0] > stale:          # nothing clicked lately
            return 0.0
        span = stamps[0] - stamps[-1]
        if len(stamps) < 3 or span <= 0:
            return self.cps_val
        raw = (len(stamps) - 1) / span
        return raw if self.cps_val == 0 else self.cps_val * 0.8 + raw * 0.2

    def tick(self):
        self.cps_val = self.measure_cps() if self.engine.active else 0.0
        self.history.append(self.cps_val)
        self.refresh_live()
        self.root.after(150, self.tick)

    def titlebar(self):
        """Match the Windows title bar to the theme (Windows 10 20H1+ / 11)."""
        try:
            self.root.update_idletasks()
            user32.GetParent.restype = ctypes.c_void_p
            user32.GetParent.argtypes = [ctypes.c_void_p]
            hwnd = user32.GetParent(self.root.winfo_id())
            dwm = ctypes.WinDLL("dwmapi")
            dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                                  ctypes.c_void_p, ctypes.c_uint]
            val = ctypes.c_int(1 if self.cfg["theme"] == "dark" else 0)
            for attr in (20, 19):
                if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), 4) == 0:
                    break
        except Exception:
            pass

    def close(self):
        self.stop_repeat()
        self.engine.active = False
        self.engine.running = False
        self.engine.join(timeout=0.5)       # let an in-flight click finish its "button up"
        self.save()
        try:
            winmm.timeEndPeriod(1)
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        gc.collect()
        gc.freeze()
        gc.set_threshold(50000, 20, 20)       # avoid GC pauses mid-clicking
        self.root.mainloop()


AVATAR_B64 = (
    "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"
)


if __name__ == "__main__":
    sys.setswitchinterval(0.0005)             # GUI thread yields to the click thread fast
    boost_process()
    App().run()
