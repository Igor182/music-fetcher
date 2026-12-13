"""Hook automatico (via PYTHONPATH) para suprimir janelas de console em filhos (ex: ffmpeg dentro de spotdl/yt-dlp)."""

import subprocess
import sys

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
