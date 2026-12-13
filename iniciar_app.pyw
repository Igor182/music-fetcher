import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VENV_PYTHONW = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
VENV_PYTHON = BASE_DIR / ".venv" / "Scripts" / "python.exe"


def _main():
    if Path(sys.executable).resolve() not in {
        VENV_PYTHONW.resolve() if VENV_PYTHONW.exists() else None,
        VENV_PYTHON.resolve() if VENV_PYTHON.exists() else None,
    }:
        target_py = VENV_PYTHONW if VENV_PYTHONW.exists() else VENV_PYTHON
        if target_py.exists():
            subprocess.Popen([str(target_py), str(BASE_DIR / "desktop_app.py"), *sys.argv[1:]])
            return

    from desktop_app import main

    main()


if __name__ == "__main__":
    _main()
