"""Desktop window helpers: always-on-top, hide-from-screen-share, show/hide."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from .config import config

TITLE = "Ultimator Meeting Companion"
WDA_NONE = 0x0
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+: window is invisible in screen shares/recordings

_window = None
_visible = True


def set_window(w) -> None:
    global _window
    _window = w


def _hwnd() -> int | None:
    # Only use our own native handle: FindWindow by title can match Explorer's
    # taskbar/preview windows that copy the title.
    if sys.platform != "win32" or _window is None:
        return None
    try:
        return int(_window.native.Handle.ToInt64())  # pywebview WinForms backend
    except Exception:
        return None


ICON_PATH = Path(__file__).parent / "static" / "icon.ico"


MUTEX_NAME = "UltimatorMeetingCompanion"  # also used by the installer to detect a running app
_mutex = None


def claim_single_instance() -> bool:
    """True if this is the only running copy. Otherwise bring the running copy's window
    to the front and return False (two copies would both listen and answer)."""
    global _mutex
    if sys.platform != "win32":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    _mutex = k32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
        return True
    focus_existing()
    return False


def focus_existing() -> None:
    import os
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value != os.getpid():
            t = ctypes.create_unicode_buffer(256)
            c = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(h, t, 256)
            u32.GetClassNameW(h, c, 256)
            # our window only: Explorer windows can share the title but not this class
            if t.value == TITLE and c.value.startswith("WindowsForms10.Window"):
                found.append(h)
                return False
        return True

    u32.EnumWindows(cb, 0)
    if found:
        h = found[0]
        if u32.IsIconic(h):
            u32.ShowWindow(h, 9)  # SW_RESTORE
        u32.ShowWindow(h, 5)      # SW_SHOW
        u32.SetForegroundWindow(h)


def set_app_id() -> None:
    """Own taskbar identity, so Windows doesn't group/brand the window as Python."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Afzal.UltimatorMeetingCompanion")
    except Exception:
        pass


def _apply_icon(h: int) -> None:
    """Black/red app icon on the title bar and taskbar (WM_SETICON is thread-safe)."""
    if not ICON_PATH.exists():
        return
    u32 = ctypes.windll.user32
    u32.LoadImageW.restype = ctypes.c_void_p
    u32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    for which, size in ((0, 16), (1, 32)):  # ICON_SMALL, ICON_BIG
        hicon = u32.LoadImageW(None, str(ICON_PATH), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if hicon:
            u32.SendMessageW(ctypes.c_void_p(h), 0x80, ctypes.c_void_p(which), ctypes.c_void_p(hicon))


def _taskbar_api():
    """Windows' ITaskbarList (raw COM through ctypes): removes/re-adds a window's taskbar
    button while the window stays a normal window (minimize/maximize keep working)."""
    from ctypes import wintypes
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0x2)  # apartment-threaded, on the calling (guard) thread

    class GUID(ctypes.Structure):
        _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]

    clsid, iid = GUID(), GUID()
    ole32.CLSIDFromString("{56FDF344-FD6D-11d0-958A-006097C9A090}", ctypes.byref(clsid))  # CLSID_TaskbarList
    ole32.CLSIDFromString("{56FDF342-FD6D-11d0-958A-006097C9A090}", ctypes.byref(iid))    # IID_ITaskbarList
    obj = ctypes.c_void_p()
    if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(obj)) != 0:
        raise OSError("TaskbarList unavailable")
    vtbl = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND)
    ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[3])(obj)  # HrInit
    add, delete = proto(vtbl[4]), proto(vtbl[5])
    return (lambda h: add(obj, h)), (lambda h: delete(obj, h))


def _taskbar_guard() -> None:
    """Screen-share hiding removes the window from captures, but the taskbar is part of a
    full-screen share - so also keep the window's taskbar button off while hiding is on.
    Windows re-adds the button in some cases (e.g. after the window is shown again), so this
    re-checks every second. Minimize/maximize still work; while minimized, bring the window
    back with the show/hide hotkey or the Desktop shortcut."""
    import time
    try:
        add, delete = _taskbar_api()
    except Exception as e:
        print(f"[window] taskbar control unavailable: {e}", flush=True)
        return
    hidden_on = None
    while True:
        try:
            h = _hwnd()
            want = bool(config.get("hide_from_screen_share", True) and config.get("hide_taskbar_icon", True))
            if h:
                if want:
                    delete(h)
                elif hidden_on == h:
                    add(h)  # setting turned off: give the button back once
                if want != (hidden_on == h):
                    print(f"[window] taskbar icon {'hidden' if want else 'shown'}", flush=True)
                hidden_on = h if want else None
        except Exception as e:
            print(f"[window] taskbar guard: {e}", flush=True)
        time.sleep(1.0)


_guard_started = False


def _apply_taskbar(h: int, hide: bool) -> None:
    global _guard_started
    if not _guard_started:
        _guard_started = True
        import threading
        threading.Thread(target=_taskbar_guard, name="taskbar-guard", daemon=True).start()
        threading.Thread(target=_edge_tab, name="edge-tab", daemon=True).start()


# ---------- minimize to an edge tab (like Wispr Flow) ----------
# With no taskbar button, a minimized window would vanish. Instead, minimizing tucks the app
# into a thin red strip on the nearest screen edge; hovering slides it out to show the icon,
# clicking brings the window back. The strip is hidden from screen sharing like the window.

def _edge_tab() -> None:
    from ctypes import wintypes as W
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    g32 = ctypes.windll.gdi32
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
    u32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u32.DefWindowProcW.restype = LRESULT
    u32.LoadImageW.restype = ctypes.c_void_p
    u32.LoadCursorW.restype = ctypes.c_void_p
    u32.CreateWindowExW.restype = W.HWND
    g32.CreateSolidBrush.restype = ctypes.c_void_p
    g32.CreateRoundRectRgn.restype = ctypes.c_void_p

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", W.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                    ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                    ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR)]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [("hdc", ctypes.c_void_p), ("fErase", W.BOOL), ("rcPaint", W.RECT), ("fRestore", W.BOOL),
                    ("fIncUpdate", W.BOOL), ("rgbReserved", ctypes.c_byte * 32)]

    class TRACKMOUSEEVENT(ctypes.Structure):
        _fields_ = [("cbSize", W.DWORD), ("dwFlags", W.DWORD), ("hwndTrack", W.HWND), ("dwHoverTime", W.DWORD)]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD)]

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [("length", W.UINT), ("flags", W.UINT), ("showCmd", W.UINT), ("ptMin", W.POINT),
                    ("ptMax", W.POINT), ("rc", W.RECT)]

    COLLAPSED, EXPANDED, HEIGHT, ICON = 6, 44, 64, 28   # logical pixels
    st = {"tab": None, "expanded": False, "docked": False, "aff": None}
    hicon = u32.LoadImageW(None, str(ICON_PATH), 1, 64, 64, 0x10) if ICON_PATH.exists() else None
    red = g32.CreateSolidBrush(0x3D26D7)    # #D7263D (COLORREF is BGR)
    dark = g32.CreateSolidBrush(0x161412)   # #121416

    def scale(main):
        try:
            return max(1.0, u32.GetDpiForWindow(main) / 96.0)
        except Exception:
            return 1.0

    def place(expanded):
        main, tab = _hwnd(), st["tab"]
        if not main or not tab:
            return
        s = scale(main)
        mi = MONITORINFO(); mi.cbSize = ctypes.sizeof(MONITORINFO)
        u32.GetMonitorInfoW(u32.MonitorFromWindow(main, 2), ctypes.byref(mi))
        wa = mi.rcWork
        wp = WINDOWPLACEMENT(); wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        u32.GetWindowPlacement(main, ctypes.byref(wp))
        right = (wp.rc.left + wp.rc.right) / 2 >= (wa.left + wa.right) / 2   # nearest screen edge
        w, h, r = int((EXPANDED if expanded else COLLAPSED) * s), int(HEIGHT * s), int(14 * s)
        y = min(max(wp.rc.top + int(120 * s), wa.top), wa.bottom - h)
        x = wa.right - w if right else wa.left
        # round only the corners facing into the screen
        rgn = g32.CreateRoundRectRgn(0 if right else -r, 0, w + (r if right else 0) + 1, h + 1, r, r)
        u32.SetWindowRgn(tab, ctypes.c_void_p(rgn), True)
        u32.SetLayeredWindowAttributes(tab, 0, 255 if expanded else 215, 0x2)  # LWA_ALPHA
        # HWND_TOPMOST; SWP_NOACTIVATE | SWP_SHOWWINDOW
        u32.SetWindowPos(tab, W.HWND(-1), x, y, w, h, 0x10 | 0x40)
        u32.InvalidateRect(tab, None, True)

    def set_affinity():
        want = WDA_EXCLUDEFROMCAPTURE if config.get("hide_from_screen_share", True) else WDA_NONE
        if os.environ.get("UMC_DEV_CAPTURE_TAB") == "1":
            want = WDA_NONE  # developer-only: lets a screenshot show the tab's look
        if st["tab"] and want != st["aff"]:
            u32.SetWindowDisplayAffinity(st["tab"], want)
            st["aff"] = want

    def dock():
        main = _hwnd()
        set_affinity()                      # hidden from capture before it is ever shown
        u32.ShowWindowAsync(main, 0)        # SW_HIDE: the minimized window leaves the screen entirely
        st["docked"], st["expanded"] = True, False
        place(False)
        print("[window] minimized to edge tab", flush=True)

    def hide_tab():
        st["docked"], st["expanded"] = False, False
        u32.ShowWindow(st["tab"], 0)

    def undock():
        main = _hwnd()
        hide_tab()
        if main:
            u32.ShowWindowAsync(main, 9)    # SW_RESTORE: back where it was
            u32.SetForegroundWindow(main)

    def tick():
        main = _hwnd()
        if not main:
            return
        set_affinity()
        want = bool(config.get("hide_from_screen_share", True) and config.get("hide_taskbar_icon", True))
        iconic = bool(u32.IsIconic(main))
        if not st["docked"]:
            if want and iconic:
                dock()
        elif not iconic and u32.IsWindowVisible(main):
            hide_tab()                      # brought back another way (hotkey / Desktop shortcut)
        elif not want:
            undock()                        # setting turned off while docked

    def wndproc(hwnd, msg, wp, lp):
        if msg == 0x000F:                   # WM_PAINT
            ps = PAINTSTRUCT()
            hdc = u32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = W.RECT(); u32.GetClientRect(hwnd, ctypes.byref(rc))
            if st["expanded"]:
                u32.FillRect(ctypes.c_void_p(hdc), ctypes.byref(rc), ctypes.c_void_p(dark))
                if hicon:
                    s = scale(_hwnd()) if _hwnd() else 1.0
                    sz = int(ICON * s)
                    u32.DrawIconEx(ctypes.c_void_p(hdc), (rc.right - sz) // 2, (rc.bottom - sz) // 2,
                                   ctypes.c_void_p(hicon), sz, sz, 0, None, 3)
            else:
                u32.FillRect(ctypes.c_void_p(hdc), ctypes.byref(rc), ctypes.c_void_p(red))
            u32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == 0x0200:                   # WM_MOUSEMOVE: slide out
            if st["docked"] and not st["expanded"]:
                st["expanded"] = True
                place(True)
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), 0x2, hwnd, 0)  # TME_LEAVE
                u32.TrackMouseEvent(ctypes.byref(tme))
            return 0
        if msg == 0x02A3:                   # WM_MOUSELEAVE: tuck back in
            if st["docked"]:
                st["expanded"] = False
                place(False)
            return 0
        if msg == 0x0202:                   # WM_LBUTTONUP: bring the window back
            undock()
            return 0
        if msg == 0x0021:                   # WM_MOUSEACTIVATE: don't steal focus
            return 3                        # MA_NOACTIVATE
        if msg == 0x0020:                   # WM_SETCURSOR: hand pointer
            u32.SetCursor(ctypes.c_void_p(u32.LoadCursorW(None, 32649)))
            return 1
        if msg == 0x0113:                   # WM_TIMER
            try:
                tick()
            except Exception as e:
                print(f"[window] edge tab: {e}", flush=True)
            return 0
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    proc = WNDPROC(wndproc)                 # keep a reference for the window's lifetime
    hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW(0, proc, 0, 0, hinst, None, u32.LoadCursorW(None, 32512), None, None, "UltimatorEdgeTab")
    u32.RegisterClassW(ctypes.byref(wc))
    # WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_NOACTIVATE ; WS_POPUP
    st["tab"] = u32.CreateWindowExW(0x80 | 0x8 | 0x80000 | 0x08000000, "UltimatorEdgeTab",
                                    "Ultimator Meeting Companion - restore", 0x80000000,
                                    0, 0, 1, 1, None, None, hinst, None)
    if not st["tab"]:
        print(f"[window] edge tab unavailable: {ctypes.get_last_error()}", flush=True)
        return
    set_affinity()
    u32.SetTimer(st["tab"], 1, 200, None)  # watch for minimize every 0.2 s
    msg = W.MSG()
    while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u32.TranslateMessage(ctypes.byref(msg))
        u32.DispatchMessageW(ctypes.byref(msg))


def apply_window_prefs() -> bool:
    if _window is None:
        return False
    try:
        _window.on_top = bool(config.get("always_on_top", True))
    except Exception:
        pass
    h = _hwnd()
    if not h:
        return False
    try:
        _apply_icon(h)
    except Exception as e:
        print(f"[window] icon failed: {e}", flush=True)
    hide = bool(config.get("hide_from_screen_share", True))
    try:
        _apply_taskbar(h, hide and bool(config.get("hide_taskbar_icon", True)))
    except Exception as e:
        print(f"[window] taskbar setting failed: {e}", flush=True)
    flag = WDA_EXCLUDEFROMCAPTURE if hide else WDA_NONE
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.SetWindowDisplayAffinity(ctypes.c_void_p(h), flag)
    cur = ctypes.c_uint32()
    u32.GetWindowDisplayAffinity(ctypes.c_void_p(h), ctypes.byref(cur))
    return cur.value == flag


WIDTH, HEIGHT = 460, 820


def default_geometry() -> tuple[int, int, int, int]:
    """Right edge of the primary screen's work area (logical pixels): x, y, w, h."""
    try:
        from ctypes import wintypes
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
        try:
            scale = ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:
            scale = 1.0
        left, top, right, bottom = (int(v / scale) for v in (r.left, r.top, r.right, r.bottom))
        h = min(HEIGHT, bottom - top - 24)
        return right - WIDTH - 12, top + 12, WIDTH, h
    except Exception:
        return 100, 100, WIDTH, HEIGHT


def _ensure_geometry() -> None:
    """Fix a window that came up collapsed / tiny / off-screen."""
    h = _hwnd()
    if not h or _window is None:
        return
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    started_minimized = bool(u32.IsIconic(ctypes.c_void_p(h)))
    if started_minimized:  # launched minimized/hidden: the embedded browser would stay blank
        _window.restore()
        import time
        time.sleep(0.3)
    r = wintypes.RECT()
    u32.GetWindowRect(ctypes.c_void_p(h), ctypes.byref(r))
    sw = u32.GetSystemMetrics(78)  # virtual screen width
    sh = u32.GetSystemMetrics(79)
    if (started_minimized or (r.right - r.left) < 300 or (r.bottom - r.top) < 300
            or r.left > sw - 50 or r.top > sh - 50 or r.right < 50):
        x, y, w, hh = default_geometry()
        print(f"[window] fixing geometry {r.left},{r.top},{r.right},{r.bottom} -> {x},{y},{w}x{hh}", flush=True)
        _window.resize(w, hh)
        _window.move(x, y)


def _rect() -> str:
    h = _hwnd()
    if not h:
        return "no hwnd"
    from ctypes import wintypes
    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(ctypes.c_void_p(h), ctypes.byref(r))
    return f"{r.left},{r.top} {r.right - r.left}x{r.bottom - r.top}"


def apply_with_retry() -> None:
    """The native window isn't always ready when 'shown' fires; verify and retry."""
    import time
    for delay in (0.3, 0.7, 1.5, 3.0, 5.0):
        time.sleep(delay)
        try:
            _ensure_geometry()
            if apply_window_prefs():
                time.sleep(1.0)
                _ensure_geometry()
                return
        except Exception as e:  # keep trying
            print(f"[window] apply failed: {e}", flush=True)
    print("[window] could not apply screen-share hiding", flush=True)


def toggle() -> None:
    """Show/hide hotkey. Uses the window's real state (it can also be brought back by the
    Desktop shortcut), and brings it to the front when showing."""
    global _visible
    if _window is None:
        return
    h = _hwnd()
    u32 = ctypes.windll.user32
    visible = bool(u32.IsWindowVisible(ctypes.c_void_p(h))) if h else _visible
    if visible and h and u32.IsIconic(ctypes.c_void_p(h)):
        visible = False  # minimized counts as hidden: restore it
    if visible:
        _window.hide()
    else:
        _window.show()
        if h:
            if u32.IsIconic(ctypes.c_void_p(h)):
                u32.ShowWindow(ctypes.c_void_p(h), 9)  # SW_RESTORE
            u32.SetForegroundWindow(ctypes.c_void_p(h))
    _visible = not visible
