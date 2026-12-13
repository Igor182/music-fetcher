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
import os
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from core.catalog import BASE_DIR, BUNDLE_DIR
from web_server import DEFAULT_HOST, DEFAULT_PORT, create_app, get_lan_ip, set_shutdown_callback

WINDOW_TITLE = "Music Fetcher Studio"
APP_USER_MODEL_ID = "IgorMelo.MusicFetcher.Studio.2"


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

            window = webview.create_window(
                WINDOW_TITLE,
                local_url,
                width=1320,
                height=860,
                min_size=(900, 620),
                background_color="#0b0e14",
            )
            if icon_path is not None and os.name == "nt":
                def _on_shown():
                    threading.Thread(
                        target=apply_windows_window_icon,
                        args=(WINDOW_TITLE, icon_path),
                        daemon=True,
                    ).start()

                try:
                    window.events.shown += _on_shown
                except Exception:
                    _on_shown()

            start_kwargs: dict = {}
            if icon_path is not None:
                try:
                    sig = inspect.signature(webview.start)
                    if "icon" in sig.parameters:
                        start_kwargs["icon"] = str(icon_path)
                except (ValueError, TypeError):
                    pass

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
