import subprocess
import sys

# Patch global em subprocess.Popen no Windows ANTES de importar qualquer outro modulo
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

import ctypes
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VENV_PYTHONW = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"


def _main():
    os.chdir(BASE_DIR)

    if not VENV_PYTHONW.is_file():
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(
                0,
                f"Ambiente virtual (.venv\\Scripts\\pythonw.exe) nao encontrado em:\n{BASE_DIR}\n\nExecute .\\install.ps1 na pasta do projeto.",
                "Music Fetcher Studio",
                0x10,
            )
        return

    current_exe = Path(sys.executable).resolve()
    venv_pyw_resolved = VENV_PYTHONW.resolve()

    # Nunca usa os.system nem python.exe: sempre executa diretamente via .venv\Scripts\pythonw.exe
    if current_exe != venv_pyw_resolved:
        subprocess.Popen(
            [str(VENV_PYTHONW), str(BASE_DIR / "desktop_app.py"), *sys.argv[1:]],
            cwd=str(BASE_DIR),
        )
        return

    if str(BASE_DIR) not in sys.path:
        sys.path.insert(0, str(BASE_DIR))

    from desktop_app import main

    main()


if __name__ == "__main__":
    _main()
