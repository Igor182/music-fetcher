import subprocess
import sys

# Patch global em subprocess.Popen no Windows ANTES de importar qualquer outro modulo
# Garante execucao 100% silenciosa em bibliotecas externas (pywebview, pythonnet, rclone, yt-dlp, spotdl, ffmpeg)
if sys.platform == "win32" and not getattr(subprocess.Popen, "_music_fetcher_silent", False):
    _ORIG_POPEN = subprocess.Popen

    class _SilentPopen(_ORIG_POPEN):
        _music_fetcher_silent = True

        def __init__(self, *args, **kwargs):
            creationflags = int(kwargs.get("creationflags", 0) or 0)
            detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            if not (creationflags & detached):
                creationflags |= subprocess.CREATE_NO_WINDOW
            kwargs["creationflags"] = creationflags

            si = kwargs.get("startupinfo")
            if si is None:
                si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0
            kwargs["startupinfo"] = si

            super().__init__(*args, **kwargs)

    subprocess.Popen = _SilentPopen

import argparse
import ctypes
import inspect
import json
import os
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from core.catalog import BASE_DIR, BUNDLE_DIR
from web_server import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    create_app,
    get_lan_ip,
    set_fullscreen_callback,
    set_shutdown_callback,
)

WINDOW_TITLE = "Music Fetcher Studio"
APP_USER_MODEL_ID = "IgorMelo.MusicFetcher.Studio.2"
WINDOW_STATE_FILE = BASE_DIR / "window_state.json"
WEBVIEW_STORAGE_DIR = BASE_DIR / "webview_profile"
DEFAULT_WINDOW_WIDTH = 1320
DEFAULT_WINDOW_HEIGHT = 860
MIN_WINDOW_WIDTH = 900
MIN_WINDOW_HEIGHT = 620


def _screen_to_rect(screen) -> tuple[int, int, int, int] | None:
    try:
        x = int(getattr(screen, "x", 0))
        y = int(getattr(screen, "y", 0))
        w = int(getattr(screen, "width", 0))
        h = int(getattr(screen, "height", 0))
        if w > 0 and h > 0:
            return (x, y, w, h)
    except (TypeError, ValueError):
        pass
    return None


def _get_windows_primary_work_area() -> tuple[int, int, int, int] | None:
    if os.name != "nt":
        return None
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        SPI_GETWORKAREA = 0x0030
        rect = _RECT()
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w > 0 and h > 0:
                return (int(rect.left), int(rect.top), int(w), int(h))
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0))
        h = int(user32.GetSystemMetrics(1))
        if w > 0 and h > 0:
            return (0, 0, w, h)
    except Exception:
        pass
    return None


def _get_windows_all_monitors() -> list[tuple[int, int, int, int, bool]]:
    """Lista todos os monitores ativos no Windows via Win32 EnumDisplayMonitors: (x, y, w, h, is_primary)."""
    if os.name != "nt":
        return []
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", ctypes.c_ulong),
            ]

        MONITORINFOF_PRIMARY = 0x00000001
        monitors: list[tuple[int, int, int, int, bool]] = []
        user32 = ctypes.windll.user32

        MONITORENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(_RECT),
            ctypes.c_ssize_t,
        )

        def _cb(hmonitor, hdc, lprect, lparam):
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                r = info.rcWork
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                if w > 0 and h > 0:
                    monitors.append(
                        (int(r.left), int(r.top), w, h, bool(info.dwFlags & MONITORINFOF_PRIMARY))
                    )
            return 1

        enum_proc = MONITORENUMPROC(_cb)
        user32.EnumDisplayMonitors(0, 0, enum_proc, 0)
        return monitors
    except Exception:
        return []


def get_all_screen_rects(screens=None) -> list[tuple[int, int, int, int]]:
    """Retorna lista de (x, y, width, height) de todos os monitores ativos."""
    rects: list[tuple[int, int, int, int]] = []
    if screens:
        for s in screens:
            r = _screen_to_rect(s)
            if r is not None:
                rects.append(r)
    if rects:
        return rects

    win_monitors = _get_windows_all_monitors()
    if win_monitors:
        return [(x, y, w, h) for (x, y, w, h, _) in win_monitors]

    win_primary = _get_windows_primary_work_area()
    if win_primary is not None:
        return [win_primary]

    return [(0, 0, 1920, 1080)]


def get_primary_screen_rect(screens=None) -> tuple[int, int, int, int]:
    """Retorna (x, y, width, height) do monitor principal em pixels logicos."""
    rects: list[tuple[int, int, int, int]] = []
    if screens:
        for s in screens:
            r = _screen_to_rect(s)
            if r is not None:
                rects.append(r)

    for r in rects:
        if r[0] == 0 and r[1] == 0:
            return r
    if rects:
        return rects[0]

    win_monitors = _get_windows_all_monitors()
    for x, y, w, h, is_primary in win_monitors:
        if is_primary:
            return (x, y, w, h)
    if win_monitors:
        x, y, w, h, _ = win_monitors[0]
        return (x, y, w, h)

    win_rect = _get_windows_primary_work_area()
    if win_rect is not None:
        return win_rect

    return (0, 0, 1920, 1080)


def compute_centered_window_state(screens=None) -> dict:
    """Calcula posicao e tamanho padrao centralizados no monitor principal."""
    mon_x, mon_y, mon_w, mon_h = get_primary_screen_rect(screens)
    width = min(DEFAULT_WINDOW_WIDTH, max(MIN_WINDOW_WIDTH, mon_w - 40)) if mon_w > MIN_WINDOW_WIDTH else min(DEFAULT_WINDOW_WIDTH, mon_w)
    height = min(DEFAULT_WINDOW_HEIGHT, max(MIN_WINDOW_HEIGHT, mon_h - 80)) if mon_h > MIN_WINDOW_HEIGHT else min(DEFAULT_WINDOW_HEIGHT, mon_h)
    width = max(MIN_WINDOW_WIDTH, int(width))
    height = max(MIN_WINDOW_HEIGHT, int(height))
    x = int(mon_x + max(0, (mon_w - width) // 2))
    y = int(mon_y + max(0, (mon_h - height) // 2))
    return {
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "maximized": False,
    }


def is_rect_visible_on_screens(x: int, y: int, width: int, height: int, screens=None) -> bool:
    """Garante que a barra de titulo da janela esteja visivel em algum monitor conectado."""
    rects = get_all_screen_rects(screens)
    for sx, sy, sw, sh in rects:
        overlap_x = min(x + width, sx + sw) - max(x, sx)
        overlap_y = min(y + min(height, 80), sy + sh) - max(y, sy)
        if overlap_x >= 100 and overlap_y >= 24:
            return True
    return False


def load_window_state(state_path: Path = WINDOW_STATE_FILE, screens=None) -> dict:
    """Carrega estado salvo da janela ou centraliza no monitor principal na primeira execucao."""
    centered = compute_centered_window_state(screens)
    if not state_path.is_file():
        return centered

    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return centered

        width = max(MIN_WINDOW_WIDTH, int(raw["width"]))
        height = max(MIN_WINDOW_HEIGHT, int(raw["height"]))
        x = int(raw["x"])
        y = int(raw["y"])
        maximized = bool(raw.get("maximized", False))

        if not is_rect_visible_on_screens(x, y, width, height, screens):
            mon_x, mon_y, mon_w, mon_h = get_primary_screen_rect(screens)
            width = min(width, max(MIN_WINDOW_WIDTH, mon_w - 40)) if mon_w > MIN_WINDOW_WIDTH else min(width, mon_w)
            height = min(height, max(MIN_WINDOW_HEIGHT, mon_h - 60)) if mon_h > MIN_WINDOW_HEIGHT else min(height, mon_h)
            x = int(mon_x + max(0, (mon_w - width) // 2))
            y = int(mon_y + max(0, (mon_h - height) // 2))

        return {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "maximized": maximized,
        }
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return centered


def save_window_state(state: dict, state_path: Path = WINDOW_STATE_FILE) -> None:
    """Persiste x, y, width, height e maximized de forma atomica em window_state.json."""
    payload = {
        "x": int(state["x"]),
        "y": int(state["y"]),
        "width": max(MIN_WINDOW_WIDTH, int(state["width"])),
        "height": max(MIN_WINDOW_HEIGHT, int(state["height"])),
        "maximized": bool(state.get("maximized", False)),
    }
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = state_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, state_path)
    except OSError:
        pass


def _is_native_window_state(window, state_name: str) -> bool | None:
    """Consulta WindowState nativo no Windows (WinForms) quando disponivel."""
    try:
        native = getattr(window, "native", None)
        if native is None:
            return None
        ws = getattr(native, "WindowState", None)
        if ws is None:
            return None
        return str(ws).lower() == state_name.lower()
    except Exception:
        return None


def _read_native_restore_bounds(window) -> tuple[int, int, int, int] | None:
    """Le RestoreBounds nativo no Windows (WinForms) para capturar monitor/posicao exata mesmo maximizado."""
    try:
        native = getattr(window, "native", None)
        if native is None:
            return None
        rb = getattr(native, "RestoreBounds", None)
        if rb is None:
            return None
        rx, ry = int(rb.X), int(rb.Y)
        rw, rh = int(rb.Width), int(rb.Height)
        if rx > -10000 and ry > -10000 and rw >= MIN_WINDOW_WIDTH and rh >= MIN_WINDOW_HEIGHT:
            return (rx, ry, rw, rh)
    except Exception:
        pass
    return None


def _read_native_current_monitor_rect(window) -> tuple[int, int, int, int] | None:
    """Retorna (x, y, width, height) do monitor onde a janela nativa esta atualmente."""
    try:
        native = getattr(window, "native", None)
        if native is None:
            return None
        loc = getattr(native, "Location", None)
        size = getattr(native, "Size", None)
        if loc is None or size is None:
            return None
        cx = int(loc.X) + max(1, int(size.Width) // 2)
        cy = int(loc.Y) + max(1, int(size.Height) // 2)
        for sx, sy, sw, sh in get_all_screen_rects(None):
            if sx <= cx < sx + sw and sy <= cy < sy + sh:
                return (sx, sy, sw, sh)
    except Exception:
        pass
    return None


def _sync_tracked_from_window_before_save(window, tracked: dict, flags: dict) -> None:
    """Sincroniza tracked com bounds reais (inclusive em outro monitor quando maximizado)."""
    native_max = _is_native_window_state(window, "Maximized")
    native_min = _is_native_window_state(window, "Minimized")
    if native_max is True:
        tracked["maximized"] = True
    elif native_max is False and native_min is not True:
        tracked["maximized"] = False

    if tracked["maximized"]:
        rb = _read_native_restore_bounds(window)
        if rb is not None:
            tracked["x"], tracked["y"], tracked["width"], tracked["height"] = rb
        # Garante que se a janela maximizada foi movida para outro monitor (ex: Win+Shift+Seta),
        # as coordenadas salvas pertencam ao monitor atual.
        cur_mon = _read_native_current_monitor_rect(window)
        if cur_mon is not None:
            sx, sy, sw, sh = cur_mon
            if not (sx <= tracked["x"] + 100 <= sx + sw and sy <= tracked["y"] + 40 <= sy + sh):
                tracked["x"] = int(sx + max(0, (sw - tracked["width"]) // 2))
                tracked["y"] = int(sy + max(0, (sh - tracked["height"]) // 2))
    elif not flags["minimized"] and native_min is not True:
        try:
            wx, wy = int(window.x), int(window.y)
            ww, wh = int(window.width), int(window.height)
            if wx > -10000 and wy > -10000 and ww >= MIN_WINDOW_WIDTH and wh >= MIN_WINDOW_HEIGHT:
                tracked["x"] = wx
                tracked["y"] = wy
                tracked["width"] = ww
                tracked["height"] = wh
        except Exception:
            pass


def attach_window_state_persistence(
    window,
    initial_state: dict,
    state_path: Path = WINDOW_STATE_FILE,
    debounce_seconds: float = 0.3,
    state_flags: dict | None = None,
) -> dict:
    """Conecta eventos de mover, redimensionar, maximizar e fechar para salvar window_state.json."""
    lock = threading.Lock()
    tracked = {
        "x": int(initial_state["x"]),
        "y": int(initial_state["y"]),
        "width": max(MIN_WINDOW_WIDTH, int(initial_state["width"])),
        "height": max(MIN_WINDOW_HEIGHT, int(initial_state["height"])),
        "maximized": bool(initial_state.get("maximized", False)),
    }
    flags = state_flags if state_flags is not None else {"minimized": False, "fullscreen": False}
    flags.setdefault("minimized", False)
    flags.setdefault("fullscreen", False)
    timer_ref: list[threading.Timer | None] = [None]

    def _flush_now() -> None:
        with lock:
            t = timer_ref[0]
            if t is not None:
                t.cancel()
                timer_ref[0] = None
            snapshot = dict(tracked)
        save_window_state(snapshot, state_path)

    def _schedule_save() -> None:
        with lock:
            t = timer_ref[0]
            if t is not None:
                t.cancel()
            if debounce_seconds <= 0:
                snapshot = dict(tracked)
                timer_ref[0] = None
            else:
                new_timer = threading.Timer(debounce_seconds, _flush_now)
                new_timer.daemon = True
                timer_ref[0] = new_timer
                new_timer.start()
                return
        save_window_state(snapshot, state_path)

    def _on_moved(x, y):
        if getattr(window, "_music_fetcher_fullscreen", False):
            return
        try:
            ix, iy = int(x), int(y)
        except (TypeError, ValueError):
            return
        if ix <= -10000 or iy <= -10000:
            return
        native_max = _is_native_window_state(window, "Maximized")
        native_min = _is_native_window_state(window, "Minimized")
        with lock:
            if (
                native_max is True
                or native_min is True
                or tracked["maximized"]
                or flags["minimized"]
                or flags["fullscreen"]
            ):
                return
            tracked["x"] = ix
            tracked["y"] = iy
        _schedule_save()

    def _on_resized(width, height):
        if getattr(window, "_music_fetcher_fullscreen", False):
            return
        try:
            iw, ih = int(width), int(height)
        except (TypeError, ValueError):
            return
        if iw < MIN_WINDOW_WIDTH or ih < MIN_WINDOW_HEIGHT:
            return
        native_max = _is_native_window_state(window, "Maximized")
        native_min = _is_native_window_state(window, "Minimized")
        with lock:
            if (
                native_max is True
                or native_min is True
                or tracked["maximized"]
                or flags["minimized"]
                or flags["fullscreen"]
            ):
                return
            tracked["width"] = iw
            tracked["height"] = ih
        _schedule_save()

    def _on_maximized():
        if getattr(window, "_music_fetcher_fullscreen", False):
            return
        with lock:
            tracked["maximized"] = True
            flags["minimized"] = False
            _sync_tracked_from_window_before_save(window, tracked, flags)
        _flush_now()

    def _on_minimized():
        with lock:
            flags["minimized"] = True

    def _on_restored():
        if getattr(window, "_music_fetcher_fullscreen", False):
            return
        with lock:
            if flags["fullscreen"]:
                return
            tracked["maximized"] = False
            flags["minimized"] = False
            _sync_tracked_from_window_before_save(window, tracked, flags)
        _flush_now()

    def _on_closing():
        if not getattr(window, "_music_fetcher_fullscreen", False):
            with lock:
                _sync_tracked_from_window_before_save(window, tracked, flags)
        _flush_now()

    events = getattr(window, "events", None)
    if events is not None:
        for ev_name, handler in (
            ("moved", _on_moved),
            ("resized", _on_resized),
            ("maximized", _on_maximized),
            ("minimized", _on_minimized),
            ("restored", _on_restored),
            ("closing", _on_closing),
            ("closed", _on_closing),
        ):
            try:
                ev = getattr(events, ev_name, None)
                if ev is not None:
                    ev += handler
            except Exception:
                pass

    return tracked


class DesktopWindowApi:
    """Ponte JS <-> Python (pywebview js_api) para controlar tela cheia nativa da janela."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._window = None
        self._tracked: dict | None = None
        self._flags: dict = {"minimized": False, "fullscreen": False}
        self._was_maximized = False

    def bind(self, window, tracked: dict, flags: dict) -> None:
        with self._lock:
            self._window = window
            self._tracked = tracked
            self._flags = flags

    def set_fullscreen(self, enabled: bool) -> bool:
        want = bool(enabled)
        with self._lock:
            win = self._window
            if win is None:
                return False
            currently_fs = bool(self._flags.get("fullscreen", False))
            if want == currently_fs:
                return currently_fs

            if want:
                self._was_maximized = bool((self._tracked or {}).get("maximized", False))
                self._flags["fullscreen"] = True
                try:
                    win.toggle_fullscreen()
                except Exception:
                    self._flags["fullscreen"] = False
                    return False
                return True

            restore_max = self._was_maximized
            try:
                win.toggle_fullscreen()
            except Exception:
                self._flags["fullscreen"] = False
                return False

            if restore_max:
                def _re_maximize():
                    try:
                        win.maximize()
                    except Exception:
                        pass
                    finally:
                        with self._lock:
                            self._flags["fullscreen"] = False

                t = threading.Timer(0.08, _re_maximize)
                t.daemon = True
                t.start()
            else:
                self._flags["fullscreen"] = False
            return False


def resolve_icon_path() -> Path | None:
    for candidate in (
        BUNDLE_DIR / "assets" / "app_icon.ico",
        BASE_DIR / "assets" / "app_icon.ico",
    ):
        if candidate.is_file():
            return candidate
    return None


def set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def apply_windows_window_icon(window_title: str, icon_path: Path) -> None:
    """Aplica o .ico na barra de titulo, Alt+Tab e barra de tarefas no Windows (Win32)."""
    if os.name != "nt" or not icon_path.is_file():
        return
    try:
        user32 = ctypes.windll.user32
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        LR_DEFAULTSIZE = 0x00000040
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        hwnd = 0
        for _ in range(30):
            hwnd = user32.FindWindowW(None, window_title)
            if hwnd:
                break
            time.sleep(0.1)

        if not hwnd:
            return

        hicon_small = user32.LoadImageW(
            None, str(icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE
        )
        hicon_big = user32.LoadImageW(
            None, str(icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
        )
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
    except Exception:
        pass


def _find_window_hwnd(window=None, window_title: str = WINDOW_TITLE) -> int:
    if os.name != "nt":
        return 0
    if window is not None:
        try:
            native = getattr(window, "native", None)
            if native is not None and hasattr(native, "Handle"):
                h = int(native.Handle.ToInt64())
                if h:
                    return h
        except Exception:
            pass
    try:
        return int(ctypes.windll.user32.FindWindowW(None, window_title) or 0)
    except Exception:
        return 0


def _apply_windows_borderless_fullscreen(
    hwnd: int,
    want_fs: bool,
    saved_state: dict,
) -> bool:
    """Alterna tela cheia real (sem barra de titulo e cobrindo a barra de tarefas) via Win32.

    Funciona de forma confiavel mesmo quando a janela ja estava Maximizada (caso em que
    WinForms FormBorderStyle=None + WindowState=Maximized falha em recalcular os limites).
    """
    if os.name != "nt" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32

        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint),
                ("flags", ctypes.c_uint),
                ("showCmd", ctypes.c_uint),
                ("ptMinPosition", _POINT),
                ("ptMaxPosition", _POINT),
                ("rcNormalPosition", _RECT),
            ]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", ctypes.c_ulong),
            ]

        GWL_STYLE = -16
        GWL_EXSTYLE = -20
        WS_CAPTION = 0x00C00000
        WS_THICKFRAME = 0x00040000
        WS_MINIMIZEBOX = 0x00020000
        WS_MAXIMIZEBOX = 0x00010000
        WS_SYSMENU = 0x00080000
        WS_EX_DLGMODALFRAME = 0x00000001
        WS_EX_WINDOWEDGE = 0x00000100
        WS_EX_CLIENTEDGE = 0x00000200
        WS_EX_STATICEDGE = 0x00020000
        MONITOR_DEFAULTTONEAREST = 2
        HWND_TOP = 0
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOZORDER = 0x0004
        SWP_FRAMECHANGED = 0x0020
        SWP_SHOWWINDOW = 0x0040
        SWP_NOOWNERZORDER = 0x0200
        SW_RESTORE = 9

        if want_fs:
            style = user32.GetWindowLongW(hwnd, GWL_STYLE)
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            placement = _WINDOWPLACEMENT()
            placement.length = ctypes.sizeof(_WINDOWPLACEMENT)
            user32.GetWindowPlacement(hwnd, ctypes.byref(placement))

            saved_state["style"] = style
            saved_state["ex_style"] = ex_style
            saved_state["placement"] = placement

            hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
            mon_info = _MONITORINFO()
            mon_info.cbSize = ctypes.sizeof(_MONITORINFO)
            if not hmon or not user32.GetMonitorInfoW(hmon, ctypes.byref(mon_info)):
                return False

            r = mon_info.rcMonitor
            mon_w = int(r.right - r.left)
            mon_h = int(r.bottom - r.top)
            if mon_w <= 0 or mon_h <= 0:
                return False

            # Se estava maximizada, restaura antes de remover a borda para o Windows recalcular
            if placement.showCmd == 3:  # SW_SHOWMAXIMIZED
                user32.ShowWindow(hwnd, SW_RESTORE)

            new_style = style & ~(WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU)
            new_ex_style = ex_style & ~(WS_EX_DLGMODALFRAME | WS_EX_WINDOWEDGE | WS_EX_CLIENTEDGE | WS_EX_STATICEDGE)
            user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_ex_style)
            user32.SetWindowPos(
                hwnd,
                HWND_TOP,
                int(r.left),
                int(r.top),
                mon_w,
                mon_h,
                SWP_NOOWNERZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
            )
            return True

        # Restaurar estado anterior
        if "style" in saved_state:
            user32.SetWindowLongW(hwnd, GWL_STYLE, saved_state["style"])
        if "ex_style" in saved_state:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, saved_state["ex_style"])
        if "placement" in saved_state:
            user32.SetWindowPlacement(hwnd, ctypes.byref(saved_state["placement"]))
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW,
        )
        return True
    except Exception:
        return False


def is_server_ready(url: str, timeout: float = 0.8) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/status", timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def wait_for_server(url: str, max_wait: float = 10.0) -> bool:
    deadline = time.monotonic() + max_wait
    while time.monotonic() < deadline:
        if is_server_ready(url):
            return True
        time.sleep(0.15)
    return False


def build_webview_start_kwargs(
    webview_module,
    icon_path: Path | None = None,
    storage_dir: Path = WEBVIEW_STORAGE_DIR,
) -> dict:
    """Monta kwargs seguros para webview.start() sem modo InPrivate/anonimo.

    O pywebview usa private_mode=True por padrao, o que faz o WebView2 ocultar
    titulo, artista e capa na tela de bloqueio do Windows (SMTC), exibindo o
    icone anonimo e 'Um site reproduzindo midia'. Desativar private_mode e
    fixar storage_path libera os metadados completos da Media Session API.
    """
    start_kwargs: dict = {}
    try:
        sig = inspect.signature(webview_module.start)
        params = sig.parameters
    except (ValueError, TypeError, AttributeError):
        params = {}

    if "private_mode" in params:
        start_kwargs["private_mode"] = False

    if "storage_path" in params and storage_dir is not None:
        try:
            storage_dir.mkdir(parents=True, exist_ok=True)
            start_kwargs["storage_path"] = str(storage_dir)
        except OSError:
            pass

    if icon_path is not None and "icon" in params:
        start_kwargs["icon"] = str(icon_path)

    return start_kwargs


def launch_desktop_or_browser(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    force_browser: bool = False,
    server_only: bool = False,
) -> None:
    set_windows_app_id()
    icon_path = resolve_icon_path()

    local_url = f"http://127.0.0.1:{port}"
    lan_url = f"http://{get_lan_ip()}:{port}"

    already_running = is_server_ready(local_url)
    stop_event = threading.Event()
    server: uvicorn.Server | None = None

    if not already_running:
        app = create_app(port=port)
        # Em pythonw.exe ou executavel --noconsole no Windows, sys.stdout/stderr podem ser None
        log_config = None if (sys.stdout is None or sys.stderr is None) else uvicorn.config.LOGGING_CONFIG
        uvi_config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            log_config=log_config,
        )
        server = uvicorn.Server(uvi_config)

        def _request_shutdown():
            if server is not None:
                server.should_exit = True
            stop_event.set()

        set_shutdown_callback(_request_shutdown)

        server_thread = threading.Thread(target=server.run, name="uvicorn-server", daemon=True)
        server_thread.start()

        if not wait_for_server(local_url):
            if sys.stderr:
                print(f"[ERRO] Servidor nao iniciou em {local_url}.")
            sys.exit(1)

    if sys.stdout:
        print("========================================")
        print("         MUSIC FETCHER STUDIO")
        print("========================================")
        print(f"  Local          : {local_url}")
        print(f"  Rede (Android) : {lan_url}")
        print("========================================")

    if server_only:
        try:
            while not stop_event.is_set():
                time.sleep(0.4)
        except KeyboardInterrupt:
            pass
        finally:
            if server is not None:
                server.should_exit = True
        return

    opened_webview = False
    if not force_browser:
        try:
            import webview

            screens = getattr(webview, "screens", None) or None
            win_state = load_window_state(WINDOW_STATE_FILE, screens=screens)
            want_maximized = bool(win_state["maximized"])

            window_flags = {"minimized": False, "fullscreen": False}
            create_kwargs: dict = {
                "width": win_state["width"],
                "height": win_state["height"],
                "min_size": (MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT),
                "background_color": "#0b0e14",
            }
            try:
                cw_sig = inspect.signature(webview.create_window)
                if "x" in cw_sig.parameters and "y" in cw_sig.parameters:
                    create_kwargs["x"] = win_state["x"]
                    create_kwargs["y"] = win_state["y"]
                if "maximized" in cw_sig.parameters:
                    # Cria primeiro na posicao exata do monitor salvo; maximiza no evento shown
                    create_kwargs["maximized"] = False
            except (ValueError, TypeError):
                create_kwargs["x"] = win_state["x"]
                create_kwargs["y"] = win_state["y"]
                create_kwargs["maximized"] = False

            fs_lock = threading.Lock()
            fs_state = {"active": False, "win32": {}, "used_win32": False, "was_maximized": False}
            window_ref: list = [None]
            tracked_ref: list[dict | None] = [None]

            def _set_desktop_fullscreen(want_fs: bool) -> bool:
                win = window_ref[0]
                if win is None:
                    return False
                with fs_lock:
                    want = bool(want_fs)
                    if want == fs_state["active"]:
                        return True

                    if os.name == "nt":
                        hwnd = _find_window_hwnd(win, WINDOW_TITLE)
                        if hwnd:
                            if want:
                                setattr(win, "_music_fetcher_fullscreen", True)
                                window_flags["fullscreen"] = True
                            ok = _apply_windows_borderless_fullscreen(hwnd, want, fs_state["win32"])
                            if ok:
                                fs_state["active"] = want
                                fs_state["used_win32"] = True
                                if not want:
                                    setattr(win, "_music_fetcher_fullscreen", False)
                                    window_flags["fullscreen"] = False
                                return True
                            if want:
                                setattr(win, "_music_fetcher_fullscreen", False)
                                window_flags["fullscreen"] = False

                    toggle_fn = getattr(win, "toggle_fullscreen", None)
                    if not callable(toggle_fn):
                        return False
                    if want:
                        fs_state["was_maximized"] = bool((tracked_ref[0] or {}).get("maximized", False))
                        setattr(win, "_music_fetcher_fullscreen", True)
                        window_flags["fullscreen"] = True
                        toggle_fn()
                        fs_state["active"] = True
                        fs_state["used_win32"] = False
                        return True

                    restore_max = bool(fs_state.get("was_maximized", False))
                    toggle_fn()
                    fs_state["active"] = False
                    fs_state["used_win32"] = False
                    if restore_max:
                        def _re_maximize():
                            try:
                                win.maximize()
                            except Exception:
                                pass
                            finally:
                                setattr(win, "_music_fetcher_fullscreen", False)
                                window_flags["fullscreen"] = False

                        t = threading.Timer(0.08, _re_maximize)
                        t.daemon = True
                        t.start()
                    else:
                        setattr(win, "_music_fetcher_fullscreen", False)
                        window_flags["fullscreen"] = False
                    return True

            class _DesktopJsApi:
                def set_fullscreen(self, want_fs: bool = True) -> bool:
                    return _set_desktop_fullscreen(bool(want_fs))

            try:
                cw_sig2 = inspect.signature(webview.create_window)
                if "js_api" in cw_sig2.parameters:
                    create_kwargs["js_api"] = _DesktopJsApi()
            except (ValueError, TypeError):
                pass

            window = webview.create_window(
                WINDOW_TITLE,
                local_url,
                **create_kwargs,
            )
            window_ref[0] = window
            tracked_ref[0] = attach_window_state_persistence(
                window,
                win_state,
                WINDOW_STATE_FILE,
                state_flags=window_flags,
            )
            set_fullscreen_callback(_set_desktop_fullscreen)

            def _on_shown():
                # Garante posicionamento no monitor exato salvo antes de maximizar
                try:
                    window.move(win_state["x"], win_state["y"])
                except Exception:
                    pass
                if want_maximized:
                    try:
                        window.maximize()
                    except Exception:
                        pass
                if icon_path is not None and os.name == "nt":
                    threading.Thread(
                        target=apply_windows_window_icon,
                        args=(WINDOW_TITLE, icon_path),
                        daemon=True,
                    ).start()

            try:
                window.events.shown += _on_shown
            except Exception:
                _on_shown()

            start_kwargs = build_webview_start_kwargs(
                webview,
                icon_path=icon_path,
                storage_dir=WEBVIEW_STORAGE_DIR,
            )

            opened_webview = True
            webview.start(**start_kwargs)
        except Exception:
            opened_webview = False

    if opened_webview:
        if server is not None:
            server.should_exit = True
        return

    # Fallback automatico para o navegador padrao
    webbrowser.open(local_url)

    if already_running:
        return

    try:
        while not stop_event.is_set():
            time.sleep(0.4)
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None:
            server.should_exit = True
        os._exit(0)


def main():
    parser = argparse.ArgumentParser(description="Music Fetcher Studio (Desktop / Web UI)")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Endereco de escuta (padrao: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Porta HTTP (padrao: 8000)")
    parser.add_argument("--browser", action="store_true", help="Abrir no navegador padrao em vez de pywebview")
    parser.add_argument("--server-only", action="store_true", help="Iniciar apenas o servidor HTTP sem abrir janela")
    args = parser.parse_args()

    launch_desktop_or_browser(
        host=args.host,
        port=args.port,
        force_browser=args.browser,
        server_only=args.server_only,
    )


if __name__ == "__main__":
    main()
