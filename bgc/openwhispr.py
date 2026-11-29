"""OpenWhispr (application de bureau) : trouver, lancer, arrêter — 21 nov 2026.

Le pont STT relaie vers le serveur whisper d'OpenWhispr (port 8178). Plutôt que de lancer ce
serveur seul (« headless »), on pilote **l'application entière** : c'est elle qui choisit le
modèle, le GPU, ses réglages et ses mises à jour, et qui démarre son serveur.

* **Trouver** : chemin réglé dans la tuile, sinon `%LOCALAPPDATA%\\Programs\\OpenWhispr`,
  `Program Files`, puis le raccourci du menu Démarrer.
* **Reconnaître ses processus** : uniquement par chemin d'exécutable — le dossier
  d'installation (Electron + `resources\\bin`) et `%APPDATA%\\open-whispr\\bin` (serveurs
  whisper/llama qu'il télécharge). Jamais par nom approximatif.
* **Arrêter** : d'abord poliment (WM_CLOSE aux fenêtres), et comme une application Electron
  avec icône de notification peut se contenter de se cacher, BGC vérifie qu'elle a vraiment
  quitté ; sinon arrêt forcé de **ses** processus (application, rendus, serveur whisper).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

EXE_NAME = "OpenWhispr.exe"
WM_CLOSE = 0x0010


def _env(name: str) -> str:
    return os.environ.get(name) or ""


def candidates() -> list[str]:
    out = [os.path.join(_env("LOCALAPPDATA"), "Programs", "OpenWhispr", EXE_NAME),
           os.path.join(_env("ProgramFiles"), "OpenWhispr", EXE_NAME),
           os.path.join(_env("ProgramFiles(x86)"), "OpenWhispr", EXE_NAME)]
    return [p for p in out if os.path.dirname(os.path.dirname(p))]


def _shortcut_target(path: str) -> str:
    """Cible d'un .lnk via PowerShell (seulement si les chemins connus ont échoué)."""
    if sys.platform != "win32" or not os.path.isfile(path):
        return ""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(New-Object -ComObject WScript.Shell).CreateShortcut('{path}').TargetPath"],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.stdout.strip()
    except Exception:
        return ""


def find_exe(configured: str = "") -> str:
    """Chemin de OpenWhispr.exe ("" si introuvable). Un chemin réglé qui n'existe pas n'est
    pas remplacé en silence : on le rend tel quel (la tuile dira « introuvable »)."""
    configured = os.path.expandvars(str(configured or "").strip().strip('"'))
    if configured:
        if configured.lower().endswith(".lnk"):
            return _shortcut_target(configured) or configured
        return configured
    for path in candidates():
        if os.path.isfile(path):
            return path
    menu = os.path.join(_env("APPDATA"), "Microsoft", "Windows", "Start Menu", "Programs",
                        "OpenWhispr.lnk")
    target = _shortcut_target(menu)
    return target if target and os.path.isfile(target) else ""


def owned_dirs(exe: str) -> list[str]:
    dirs = []
    if exe:
        dirs.append(os.path.dirname(os.path.abspath(exe)))
    if _env("APPDATA"):
        dirs.append(os.path.join(_env("APPDATA"), "open-whispr"))
    return [os.path.normcase(os.path.normpath(d)) + os.sep for d in dirs if d]


def processes(exe: str) -> list:
    """Processus d'OpenWhispr : exécutable situé dans un de ses dossiers (installation,
    données). Le serveur whisper qu'il lance en fait partie."""
    if psutil is None:
        return []
    dirs = owned_dirs(exe)
    found = []
    for proc in psutil.process_iter(["exe", "name"]):
        try:
            path = proc.info.get("exe") or ""
        except Exception:
            continue
        if path and any(os.path.normcase(os.path.normpath(path)).startswith(d) for d in dirs):
            found.append(proc)
    return found


def main_pid(exe: str, procs: list | None = None) -> int | None:
    """PID du processus principal (OpenWhispr.exe dont le parent n'est pas OpenWhispr)."""
    procs = processes(exe) if procs is None else procs
    pids = {p.pid for p in procs}
    best = None
    for proc in procs:
        try:
            if (proc.info.get("name") or proc.name()).lower() != EXE_NAME.lower():
                continue
            if proc.ppid() not in pids:
                created = proc.create_time()
                if best is None or created < best[0]:
                    best = (created, proc.pid)
        except Exception:
            continue
    return best[1] if best else None


def launch(exe: str) -> int:
    """Lance l'application, détachée de BGC (elle survit à sa fermeture). Renvoie le PID."""
    flags = 0
    if sys.platform == "win32":
        flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                 | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    kwargs = {"cwd": os.path.dirname(exe) or None, "close_fds": True,
              "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL}
    try:
        return subprocess.Popen([exe], creationflags=flags, **kwargs).pid
    except OSError:
        if not flags:
            raise
        # CREATE_BREAKAWAY_FROM_JOB refusé (BGC dans un job qui l'interdit) : sans lui
        return subprocess.Popen([exe], creationflags=flags & ~getattr(
            subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), **kwargs).pid


def _windows_of(pids: set[int], visible_only: bool) -> list[int]:
    if sys.platform != "win32" or not pids:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found: list[int] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and (not visible_only or user32.IsWindowVisible(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(proto(callback), 0)
    return found


def close_windows(pids: set[int], visible_only: bool = True) -> int:
    if sys.platform != "win32":
        return 0
    import ctypes
    windows = _windows_of(pids, visible_only)
    for hwnd in windows:
        ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return len(windows)


def stop(exe: str, graceful: float = 6.0, force_wait: float = 8.0) -> str:
    """"closed" (quitté poliment), "killed" (forcé), "not_running" ou "failed"."""
    procs = processes(exe)
    if not procs:
        return "not_running"
    root = main_pid(exe, procs)
    pids = {p.pid for p in procs}
    # 1. poliment : fenêtres visibles, puis (si elle s'est juste cachée dans la zone de
    #    notification) toutes ses fenêtres de premier niveau.
    close_windows({root} if root else pids, visible_only=True)
    if _wait_gone(exe, graceful / 2):
        return "closed"
    close_windows(pids, visible_only=False)
    if _wait_gone(exe, graceful / 2):
        return "closed"
    # 2. forcé : uniquement les processus reconnus comme les siens (et leurs enfants).
    family = {}
    for proc in processes(exe):
        family[proc.pid] = proc
        try:
            for child in proc.children(recursive=True):
                family[child.pid] = child
        except Exception:
            pass
    for proc in family.values():
        try:
            proc.kill()
        except Exception:
            pass
    if psutil is not None:
        psutil.wait_procs(list(family.values()), timeout=force_wait)
    return "killed" if not processes(exe) else "failed"


def _wait_gone(exe: str, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not processes(exe):
            return True
        time.sleep(0.3)
    return not processes(exe)
