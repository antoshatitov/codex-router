"""Manage the per-user macOS LaunchAgent for Codex Router."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

import router

LABEL = "local.codex-router.serve"
DOMAIN = f"gui/{os.getuid()}"
TARGET = f"{DOMAIN}/{LABEL}"
AGENT = router.HOME / "CodexRouterAgent"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")


def settings():
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("Не найден Codex CLI.")
    paths = [str(Path(codex).parent), "/opt/homebrew/bin", "/usr/local/bin",
             "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    return {
        "Label": LABEL,
        "ProgramArguments": [str(AGENT), "serve"],
        "WorkingDirectory": str(router.ROOT),
        "EnvironmentVariables": {"PATH": ":".join(dict.fromkeys(paths)),
                                 "CODEX_ROUTER_BACKGROUND": "1"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "LimitLoadToSessionType": "Aqua",
        "Umask": 0o077,
    }


def setup():
    router.config()
    if not AGENT.exists():
        subprocess.run(["/usr/bin/clang", "-framework", "Cocoa", "-framework",
                        "Security", str(router.ROOT / "mac_agent.m"), "-o", str(AGENT)], check=True)
    subprocess.run([str(AGENT), "setup"], check=True)


def install():
    router.config()
    if not AGENT.is_file():
        raise SystemExit("Сначала выполните python3 background.py setup")
    data = settings()
    PLIST.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=PLIST.parent, delete=False) as f:
        plistlib.dump(data, f)
    os.replace(f.name, PLIST)
    subprocess.run(["/bin/launchctl", "bootstrap", DOMAIN, str(PLIST)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "install", "status", "restart", "disable"])
    action = parser.parse_args().action
    os.umask(0o077)
    if action == "setup":
        setup()
    elif action == "install":
        with router.lock():
            # Check the manual instance before loading the service.
            pass
        install()
    elif action == "status":
        report = subprocess.run(["/bin/launchctl", "print", TARGET], capture_output=True, text=True)
        if report.returncode:
            raise SystemExit("Фоновый Router не загружен.")
        for line in report.stdout.splitlines():
            if line.startswith(("\tstate = ", "\tpid = ", "\tlast exit code = ")):
                print(line.strip())
        last = router.HOME / "last-task.json"
        if last.is_file():
            print("Последняя задача •", router.load(last)["stage"])
    elif action == "restart":
        subprocess.run(["/bin/launchctl", "kickstart", "-k", TARGET], check=True)
    elif action == "disable":
        if not PLIST.is_file() or plistlib.loads(PLIST.read_bytes()).get("ProgramArguments") != [str(AGENT), "serve"]:
            raise SystemExit("Конфигурация LaunchAgent не найдена или изменена.")
        subprocess.run(["/bin/launchctl", "bootout", TARGET], check=True)
        PLIST.unlink()


if __name__ == "__main__":
    try:
        main()
    except (router.Stop, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
