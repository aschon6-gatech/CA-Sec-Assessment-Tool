import os
import subprocess
import sys
from pathlib import Path

from django.core.management import execute_from_command_line


def load_openai_api_key():
    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    script = r'''
$ErrorActionPreference = "Stop"
$credential = Import-Clixml "$env:LOCALAPPDATA\ApplicationSecurityAssessor\openai-key.xml"
[Console]::Out.Write($credential.GetNetworkCredential().Password)
'''
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        raise SystemExit(
            "Could not load the encrypted OpenAI key. Check "
            "%LOCALAPPDATA%\\ApplicationSecurityAssessor\\openai-key.xml "
            "and run as the Windows user that saved it."
        ) from None
    key = result.stdout.strip()
    if not key:
        raise SystemExit("The encrypted OpenAI key is empty.")
    os.environ["OPENAI_API_KEY"] = key


if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    command = sys.argv[1:2]
    server_parent = command == ["runserver"] and os.environ.get("RUN_MAIN") != "true"
    if server_parent or (command == ["assessment_worker"] and not os.environ.get("OPENAI_API_KEY")):
        load_openai_api_key()
    worker = None
    try:
        if server_parent:
            # The reloader child inherits the key; only its parent owns the worker.
            worker = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "assessment_worker"],
                cwd=Path(__file__).resolve().parent,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        execute_from_command_line(sys.argv)
    finally:
        if worker is not None:
            worker.terminate()
            try:
                worker.wait(timeout=10)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
