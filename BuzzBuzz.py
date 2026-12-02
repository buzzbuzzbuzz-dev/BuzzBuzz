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
from tkinter import ttk, simpledialog

APP = "BuzzBuzz"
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
    "toggle_key": 0x75, "stop_key": 0x76,      # F6 / F7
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
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 254:
            raise ValueError
        return v
    raise ValueError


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

MOUSE_NAMES = {2: "Right Mouse", 4: "Middle Mouse",
               5: "Mouse Side Button 1 (Back)",
               6: "Mouse Side Button 2 (Forward)"}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
            0x2D, 0x2E, 0x5B, 0x5C, 0x6F, 0x90}
SCAN_RANGE = [v for v in range(2, 255) if v not in (3, 0x10, 0x11, 0x12)]
KEY_ONLY_RANGE = [v for v in SCAN_RANGE if v > 6]      # no mouse buttons
BTN_VK = {"Left": 1, "Right": 2, "Middle": 4}
HINTS = {"Toggle": "Press once to start, press again to stop.",
         "Hold": "Clicks only while you hold the key. Stops the instant you let go.",
         "Both": "Quick tap latches clicking on; tap again to stop. "
                 "Hold the key longer than a quarter second and it stops when you let go. "
                 "Use Hold mode if you never want it to latch."}

PALETTES = {
    "dark": dict(bg="#0f1117", card="#181b24", card2="#222636", track="#2d3246",
                 border="#262b3a", fg="#e8eaf2", muted="#8b91a7",
                 accent="#8b7cff", accent_h="#a095ff", good="#3ddc97", bad="#ff6b81"),
    "light": dict(bg="#f1f2f8", card="#ffffff", card2="#eceef6", track="#d9dcea",
                  border="#dfe2ee", fg="#1a1d29", muted="#6b7088",
                  accent="#6c5ce7", accent_h="#5a49d6", good="#12a36a", bad="#e0425a"),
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


def key_name(vk):
    vk = int(vk)
    if vk == 0:
        return "None"
    if vk in MOUSE_NAMES:
        return MOUSE_NAMES[vk]
    sc = user32.MapVirtualKeyW(vk, 0)
    if sc:
        buf = ctypes.create_unicode_buffer(64)
        if user32.GetKeyNameTextW((sc << 16) | ((1 << 24) if vk in EXTENDED else 0), buf, 64):
            return buf.value
    return "Key 0x%02X" % vk


def conflict_text(c):
    """Our own injected clicks/keys look like a real key press to GetAsyncKeyState,
    so a keybind that matches what we send would re-trigger itself."""
    keys = (c["toggle_key"], c["stop_key"])
    if c["toggle_key"] and c["toggle_key"] == c["stop_key"]:
        return "Start/stop key and emergency stop key are the same. Pick two different keys."
    if c["target"] == "Mouse" and BTN_VK.get(c["button"], 1) in keys:
        return "Your keybind is the mouse button being clicked, so it would trigger itself. Pick another key."
    if c["target"] == "Keyboard" and int(c["send_key"]) in keys:
        return "Your keybind is the key being sent, so it would trigger itself. Pick another key."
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
        for i in range(reps):
            send(down)
            try:
                if hold > 0:
                    tm.wait(hold)
            finally:
                send(up)
            if i + 1 < reps:
                tm.wait(min(0.02, iv * 0.2))
                if self.src == "key" and not self.latched and not is_down(c["toggle_key"]):
                    break
        self.clicks += 1
        self.total += 1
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
                t_now = is_down(c["toggle_key"])
                s_now = is_down(c["stop_key"])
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
                    if c["mode"] == "Hold" and self.src == "key" and not is_down(c["toggle_key"]):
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
class App:
    def __init__(self):
        self.cfg = load_config()
        self.base_total = int(self.cfg["total_clicks"])
        self.engine = Engine(self.cfg)
        self.vars, self.key_buttons = {}, {}
        self.capturing = self.wait_release = False
        self.save_job = None
        self.shown_active = None

        self.root = tk.Tk()
        self.root.title(APP)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", bool(self.cfg["on_top"]))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.style = ttk.Style(self.root)
        self.build()
        self.apply_theme()
        self.engine.start()
        self.samples = deque()
        self.was_active = False
        self.tick()

    # ---- theme
    def apply_theme(self):
        P = self.P = PALETTES[self.cfg["theme"]]
        st, F = self.style, "Segoe UI"
        st.theme_use("clam")
        self.root.configure(bg=P["bg"])
        st.configure(".", background=P["bg"], foreground=P["fg"], font=(F, 10),
                     bordercolor=P["border"], lightcolor=P["card2"], darkcolor=P["card2"],
                     troughcolor=P["track"], focuscolor=P["card"], insertcolor=P["fg"])
        st.configure("TFrame", background=P["bg"])
        st.configure("Card.TFrame", background=P["card"])
        st.configure("TLabel", background=P["bg"], foreground=P["fg"])
        st.configure("Card.TLabel", background=P["card"], foreground=P["fg"])
        st.configure("Muted.TLabel", background=P["card"], foreground=P["muted"], font=(F, 9))
        st.configure("Sect.TLabel", background=P["card"], foreground=P["muted"], font=(F, 8, "bold"))
        st.configure("Title.TLabel", background=P["bg"], foreground=P["accent"], font=(F, 20, "bold"))
        st.configure("Big.TLabel", background=P["card"], foreground=P["fg"], font=(F, 34, "bold"))
        st.configure("On.TLabel", background=P["card"], foreground=P["good"], font=(F, 11, "bold"))
        st.configure("Off.TLabel", background=P["card"], foreground=P["muted"], font=(F, 11, "bold"))
        st.configure("Bad.TLabel", background=P["card"], foreground=P["bad"], font=(F, 9))
        st.configure("TButton", background=P["card2"], foreground=P["fg"], borderwidth=0,
                     relief="flat", padding=(12, 7))
        st.map("TButton", background=[("active", P["track"])])
        for name, col in (("Accent", "accent"), ("Danger", "bad")):
            st.configure(name + ".TButton", background=P[col], foreground="#ffffff",
                         font=(F, 11, "bold"), padding=(20, 10))
            st.map(name + ".TButton", background=[("active", P["accent_h"] if col == "accent" else P[col])])
        st.configure("Seg.Toolbutton", background=P["card2"], foreground=P["muted"], borderwidth=0,
                     padding=(14, 6), relief="flat", anchor="center")
        st.map("Seg.Toolbutton", background=[("selected", P["accent"]), ("active", P["track"])],
               foreground=[("selected", "#ffffff")])
        st.configure("Card.TCheckbutton", background=P["card"], foreground=P["fg"])
        st.map("Card.TCheckbutton", background=[("active", P["card"])],
               indicatorcolor=[("selected", P["accent"]), ("!selected", P["card2"])])
        for w in ("TSpinbox", "TCombobox", "TEntry"):
            st.configure(w, fieldbackground=P["card2"], background=P["card2"], foreground=P["fg"],
                         arrowcolor=P["muted"], bordercolor=P["card2"], padding=4)
        st.map("TCombobox", fieldbackground=[("readonly", P["card2"])],
               foreground=[("readonly", P["fg"])], selectbackground=[("readonly", P["card2"])],
               selectforeground=[("readonly", P["fg"])])
        st.configure("Card.Horizontal.TScale", background=P["accent"], troughcolor=P["track"],
                     bordercolor=P["card"], lightcolor=P["accent"], darkcolor=P["accent"])
        for opt, val in (("background", P["card2"]), ("foreground", P["fg"]),
                         ("selectBackground", P["accent"]), ("selectForeground", "#ffffff")):
            self.root.option_add("*TCombobox*Listbox." + opt, val)

    # ---- builders
    def bind(self, key, kind, lo=None, hi=None):
        var = {"d": tk.DoubleVar, "s": tk.StringVar, "b": tk.BooleanVar}[kind](value=self.cfg[key])

        def changed(*_):
            try:
                v = var.get()
                if lo is not None:
                    v = min(max(float(v), lo), hi)
            except (tk.TclError, ValueError):
                return
            self.cfg[key] = v
            if key == "mode":
                self.update_hint()
            elif key == "on_top":
                self.root.attributes("-topmost", bool(v))
            elif key == "autostart":
                try:
                    set_autostart(bool(v))
                except Exception:
                    pass
            self.queue_save()
        var.trace_add("write", changed)
        self.vars[key] = var
        return var

    def card(self, parent, title):
        outer = ttk.Frame(parent, style="Card.TFrame", padding=(14, 10))
        outer.pack(fill="x", pady=5)
        outer.columnconfigure(0, weight=1)
        ttk.Label(outer, text=title.upper(), style="Sect.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        return outer

    def num_row(self, card, r, label, key, lo, hi, step):
        ttk.Label(card, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
        ttk.Spinbox(card, from_=lo, to=hi, increment=step, width=9,
                    textvariable=self.bind(key, "d", lo, hi)).grid(row=r, column=1, sticky="e")

    def seg(self, parent, key, values, row, col=0, span=2):
        f = ttk.Frame(parent, style="Card.TFrame")
        f.grid(row=row, column=col, columnspan=span, sticky="w", pady=3)
        var = self.bind(key, "s")
        for v in values:
            ttk.Radiobutton(f, text=v, value=v, variable=var, style="Seg.Toolbutton").pack(
                side="left", padx=(0, 4))

    def check(self, card, r, label, key):
        ttk.Checkbutton(card, text=label, style="Card.TCheckbutton",
                        variable=self.bind(key, "b")).grid(row=r, column=0, columnspan=2,
                                                           sticky="w", pady=2)

    def key_row(self, card, r, label, key):
        ttk.Label(card, text=label, style="Card.TLabel").grid(row=r, column=0, sticky="w", pady=3)
        b = ttk.Button(card, text=key_name(self.cfg[key]), width=26)
        b.grid(row=r, column=1, sticky="e")
        b.config(command=lambda: self.capture(key, b))
        self.key_buttons[key] = b

    def build(self):
        root = ttk.Frame(self.root, padding=14)
        root.pack()
        head = ttk.Frame(root)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ttk.Label(head, text=APP, style="Title.TLabel").pack(side="left")
        self.theme_btn = ttk.Button(head, command=self.toggle_theme)
        self.theme_btn.pack(side="right", padx=(6, 0))
        self.mode_btn = ttk.Button(head, command=self.toggle_simple)
        self.mode_btn.pack(side="right")

        left = ttk.Frame(root)
        left.grid(row=1, column=0, sticky="n")
        self.right = ttk.Frame(root)
        self.right.grid(row=1, column=1, sticky="n", padx=(14, 0))

        # status
        s = self.card(left, "Status")
        self.status = ttk.Label(s, text="●  IDLE", style="Off.TLabel", width=24)
        self.status.grid(row=1, column=0, sticky="w")
        self.cps_lbl = ttk.Label(s, text="0.0", style="Big.TLabel", width=6)
        self.cps_lbl.grid(row=2, column=0, sticky="w")
        ttk.Label(s, text="live clicks per second", style="Muted.TLabel").grid(row=3, column=0, sticky="w")
        self.btn = ttk.Button(s, text="Start", style="Accent.TButton",
                              command=lambda: setattr(self.engine, "cmd", "toggle"))
        self.btn.grid(row=1, column=1, rowspan=3, sticky="e")
        self.count_lbl = ttk.Label(s, text="", style="Muted.TLabel", width=44)
        self.count_lbl.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        # speed
        sp = self.card(left, "Speed")
        var = self.bind("cps", "d", 0.5, 500)
        ttk.Scale(sp, from_=1, to=100, variable=var, length=250, style="Card.Horizontal.TScale",
                  command=lambda v: var.set(round(float(v) * 2) / 2)).grid(row=1, column=0, sticky="w")
        ttk.Spinbox(sp, from_=0.5, to=500, increment=0.5, width=7, textvariable=var).grid(
            row=1, column=1, sticky="e")

        # activation
        a = self.card(left, "Activation")
        self.seg(a, "mode", ["Toggle", "Hold", "Both"], 1)
        self.hint = ttk.Label(a, style="Muted.TLabel", wraplength=330)
        self.hint.grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.key_row(a, 3, "Start / stop key", "toggle_key")
        self.key_row(a, 4, "Emergency stop key", "stop_key")
        ttk.Label(a, text="Click a key button, then press any key or mouse button (Esc cancels).",
                  style="Muted.TLabel", wraplength=330).grid(row=5, column=0, columnspan=2,
                                                             sticky="w", pady=(6, 0))
        self.warn = ttk.Label(a, style="Bad.TLabel", wraplength=330)
        self.warn.grid(row=6, column=0, columnspan=2, sticky="w")
        self.update_hint()

        # presets
        p = self.card(left, "Presets")
        self.preset_var = tk.StringVar(value=self.cfg["preset"])
        self.preset_box = ttk.Combobox(p, textvariable=self.preset_var, state="readonly",
                                       values=self.preset_names(), width=16)
        self.preset_box.grid(row=1, column=0, sticky="w")
        self.preset_box.bind("<<ComboboxSelected>>", lambda e: self.load_preset(self.preset_var.get()))
        bf = ttk.Frame(p, style="Card.TFrame")
        bf.grid(row=1, column=1, sticky="e")
        for text, cmd in (("Save", self.save_preset), ("New", self.new_preset),
                          ("Delete", self.delete_preset)):
            ttk.Button(bf, text=text, command=cmd, padding=(8, 5)).pack(side="left", padx=2)
        sf = ttk.Frame(p, style="Card.TFrame")
        sf.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(sf, text="Export code", command=self.export_code,
                   padding=(8, 5)).pack(side="left", padx=(0, 4))
        ttk.Button(sf, text="Import code", command=self.import_code,
                   padding=(8, 5)).pack(side="left")
        ttk.Label(sf, text="Share your setup with friends", style="Muted.TLabel").pack(
            side="left", padx=10)

        # advanced column
        c = self.card(self.right, "Click")
        ttk.Label(c, text="Target", style="Card.TLabel").grid(row=1, column=0, sticky="w")
        self.seg(c, "target", ["Mouse", "Keyboard"], 1, col=1, span=1)
        ttk.Label(c, text="Mouse button", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Combobox(c, values=["Left", "Right", "Middle"], state="readonly", width=9,
                     textvariable=self.bind("button", "s")).grid(row=2, column=1, sticky="e")
        self.key_row(c, 3, "Keyboard key", "send_key")
        self.check(c, 4, "Double click", "double")

        t = self.card(self.right, "Timing")
        self.num_row(t, 1, "Speed variation (%)", "jitter", 0, 100, 1)
        self.num_row(t, 2, "Start delay (ms)", "delay", 0, 5000, 50)

        l = self.card(self.right, "Limits (0 = off)")
        self.num_row(l, 1, "Stop after clicks", "max_clicks", 0, 10000000, 10)
        self.num_row(l, 2, "Stop after seconds", "max_secs", 0, 86400, 5)

        o = self.card(self.right, "Options")
        self.check(o, 1, "Only click while Roblox is focused", "roblox_only")
        self.check(o, 2, "Keep window on top", "on_top")
        self.check(o, 3, "Start with Windows", "autostart")

        self.refresh_chrome()

    def refresh_chrome(self):
        simple = bool(self.cfg["simple"])
        self.mode_btn.config(text="Advanced" if simple else "Simple")
        self.theme_btn.config(text="Light" if self.cfg["theme"] == "dark" else "Dark")
        if simple:
            self.right.grid_remove()
        else:
            self.right.grid()

    def toggle_theme(self):
        self.cfg["theme"] = "light" if self.cfg["theme"] == "dark" else "dark"
        self.apply_theme()
        self.refresh_chrome()
        self.queue_save()

    def toggle_simple(self):
        self.cfg["simple"] = not self.cfg["simple"]
        self.refresh_chrome()
        self.queue_save()

    def update_hint(self):
        if hasattr(self, "hint"):
            self.hint.config(text=HINTS.get(self.cfg["mode"], ""))

    # ---- keybind capture (polls only while waiting, no hooks)
    def capture(self, key, btn):
        if self.capturing:
            return
        self.capturing = self.wait_release = True
        self.engine.paused = True
        btn.config(text="Press a key / mouse button...")
        self.poll_capture(key, btn)

    def poll_capture(self, key, btn):
        rng = KEY_ONLY_RANGE if key == "send_key" else SCAN_RANGE
        down = [vk for vk in rng if user32.GetAsyncKeyState(vk) & 0x8000]
        if self.wait_release:
            if not down:
                self.wait_release = False
        elif down:
            if down[0] != 0x1B:
                self.cfg[key] = down[0]
                self.queue_save()
            btn.config(text=key_name(self.cfg[key]))
            self.capturing = False
            self.engine.paused = False
            return
        self.root.after(15, lambda: self.poll_capture(key, btn))

    # ---- presets
    def preset_names(self):
        return ["Default"] + sorted(n for n in self.cfg["presets"] if n != "Default")

    def load_preset(self, name):
        data = self.cfg["presets"].get(name)
        if data is None:
            return
        self.cfg["preset"] = name
        for k in PRESET_KEYS:
            if k in data:
                self.cfg[k] = data[k]
                if k in self.vars:
                    self.vars[k].set(data[k])
                if k in self.key_buttons:
                    self.key_buttons[k].config(text=key_name(data[k]))
        self.preset_var.set(name)
        self.queue_save()

    def save_preset(self, name=None):
        name = name or self.cfg["preset"]
        self.cfg["presets"][name] = {k: self.cfg[k] for k in PRESET_KEYS}
        self.cfg["preset"] = name
        self.preset_box.config(values=self.preset_names())
        self.preset_var.set(name)
        self.queue_save()

    def new_preset(self):
        name = simpledialog.askstring("New preset", "Preset name:", parent=self.root)
        if name and name.strip():
            self.save_preset(name.strip()[:30])

    def delete_preset(self):
        name = self.preset_var.get()
        if name == "Default":
            return
        self.cfg["presets"].pop(name, None)
        self.preset_box.config(values=self.preset_names())
        self.load_preset("Default")

    # ---- share codes
    def make_code(self):
        payload = json.dumps({"n": self.cfg["preset"],
                              "v": [self.cfg[k] for k in SHARE_KEYS]},
                             separators=(",", ":")).encode()
        body = base64.urlsafe_b64encode(zlib.compress(payload, 9)).decode().rstrip("=")
        return CODE_PREFIX + body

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

    def dialog(self, title):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=self.P["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.attributes("-topmost", True)
        body = ttk.Frame(win, style="Card.TFrame", padding=14)
        body.pack(padx=12, pady=12)
        return win, body

    def export_code(self):
        code = self.make_code()
        self.root.clipboard_clear()
        self.root.clipboard_append(code)
        win, body = self.dialog("Export code")
        ttk.Label(body, text="Your code is copied. Send it to a friend:",
                  style="Card.TLabel").pack(anchor="w")
        e = ttk.Entry(body, width=56)
        e.insert(0, code)
        e.config(state="readonly")
        e.pack(pady=8)
        ttk.Label(body, text="They click Import code and paste it. Keybinds are not included.",
                  style="Muted.TLabel").pack(anchor="w")

        def copy_again():
            self.root.clipboard_clear()
            self.root.clipboard_append(code)
        ttk.Button(body, text="Copy again", command=copy_again).pack(anchor="e", pady=(8, 0))

    def import_code(self):
        win, body = self.dialog("Import code")
        ttk.Label(body, text="Paste a BuzzBuzz code:", style="Card.TLabel").pack(anchor="w")
        e = ttk.Entry(body, width=56)
        e.pack(pady=8)
        e.focus_set()
        msg = ttk.Label(body, text="", style="Bad.TLabel", wraplength=380)
        msg.pack(anchor="w")

        def paste():
            try:
                e.delete(0, "end")
                e.insert(0, self.root.clipboard_get())
            except tk.TclError:
                pass

        def do_import():
            try:
                name, vals = self.parse_code(e.get())
            except ValueError as err:
                msg.config(text=str(err))
                return
            base, n = name, 2
            while name in self.cfg["presets"]:
                name = "%s (%d)" % (base, n)
                n += 1
            data = {k: self.cfg[k] for k in PRESET_KEYS}   # keeps your own keybinds
            data.update(vals)
            self.cfg["presets"][name] = data
            self.preset_box.config(values=self.preset_names())
            self.load_preset(name)
            win.destroy()

        row = ttk.Frame(body, style="Card.TFrame")
        row.pack(anchor="e", pady=(8, 0))
        ttk.Button(row, text="Paste", command=paste).pack(side="left", padx=4)
        ttk.Button(row, text="Import", style="Accent.TButton", command=do_import).pack(side="left")

    # ---- runtime
    def tick(self):
        e = self.engine
        now = time.perf_counter()
        if e.active:
            if not self.was_active:
                self.samples.clear()          # new run: don't average in idle time
            self.samples.append((now, e.total))
            while len(self.samples) > 2 and now - self.samples[0][0] > 2.0:
                self.samples.popleft()
            t0, n0 = self.samples[0]
            if now - t0 >= 0.4:
                self.cps_lbl.config(text="%.1f" % ((e.total - n0) / (now - t0)))
        else:
            self.cps_lbl.config(text="0.0")
        self.was_active = e.active
        self.count_lbl.config(text="Session %s   •   All time %s" % (
            format(e.total, ","), format(self.base_total + e.total, ",")))
        act = e.active
        self.warn.config(text=conflict_text(self.cfg) or e.error)
        state = (act, e.latched if act else False)
        if state != self.shown_active:
            self.shown_active = state
            label = "●  IDLE"
            if act:
                label = "●  CLICKING (toggled on)" if e.latched else "●  CLICKING (held)"
            self.status.config(text=label, style="On.TLabel" if act else "Off.TLabel")
            self.btn.config(text="Stop" if act else "Start",
                            style="Danger.TButton" if act else "Accent.TButton")
        self.root.after(150, self.tick)

    def queue_save(self):
        if self.save_job:
            self.root.after_cancel(self.save_job)
        self.save_job = self.root.after(500, self.save)

    def save(self):
        self.cfg["total_clicks"] = self.base_total + self.engine.total
        save_config(self.cfg)

    def close(self):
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


if __name__ == "__main__":
    sys.setswitchinterval(0.0005)             # GUI thread yields to the click thread fast
    boost_process()
    App().run()
