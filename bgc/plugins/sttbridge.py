"""Pont STT (GPU) — expose l'API OpenAI et relaie vers whisper.cpp en Vulkan.

Le pendant « utilisable par Hermes » de ce que fait OpenWhispr : le même modèle turbo, mais sur
le GPU (Vulkan) au lieu du CPU. Sur cette machine : 0,55 s pour 8,7 s d'audio, contre 11,2 s avec
faster-whisper en CPU.

Ce que ce type de serveur fait, et ne fait pas
----------------------------------------------
* Il démarre/arrête **un fil dans Background Check** (`hermesserv.sttbridge`) : aucun sous-processus,
  rien qui survive à l'app, aucun port laissé ouvert après un arrêt propre.
* Il ne lance jamais le serveur whisper **seul** : il s'y connecte (`upstream`). Depuis le
  21 nov 2026, il sait en revanche lancer et arrêter **l'application OpenWhispr entière**
  (boutons « Lancer / Arrêter OpenWhispr », interrupteurs « à l'ouverture / à la fermeture de
  BGC ») — voir `bgc/openwhispr.py`.
* Chaque lien pont ↔ OpenWhispr est un interrupteur (21 nov 2026, groupe « Liens avec
  OpenWhispr ») — OpenWhispr est souvent utilisé seul, le pont est l'invité :
  - `ow_with_bridge` (oui) : démarrer le pont lance OpenWhispr s'il est fermé et attend son
    serveur avant d'écouter ;
  - `bridge_stop_with_ow` (oui) : OpenWhispr qui se ferme (bouton, à la main, plantage) arrête
    le pont ;
  - `ow_stop_with_bridge` (non) : arrêter le pont ferme OpenWhispr ;
  - `bridge_on_ow_ready` (non) : OpenWhispr prêt (lancé par BGC ou à la main) démarre le pont ;
  - `ow_on_start` / `ow_on_quit` (non) : à l'ouverture / à la fermeture de BGC.
  Quitter BGC arrête toujours le pont, sans fermer OpenWhispr sauf `ow_on_quit`.
* Il refuse d'écraser un autre process qui tiendrait déjà le port : la règle du socle
  (« je n'arrête que ce que j'ai lancé ») vaut aussi pour l'écoute.
"""

from __future__ import annotations

import os
import time

from .. import openwhispr, sttbridge, sysinfo
from ..service import (Controller, Field, PHASE_RUNNING, PHASE_STARTING, PHASE_STOPPED,
                       ROW_IDLE, ROW_OK, ROW_WARN, ServerType, Toggle, register)


class SttBridgeController(Controller):

    def __init__(self, server: dict, log) -> None:
        super().__init__(server, log)
        self._bridge = sttbridge.SttBridge()
        self._started = False          # ce pont a-t-il été démarré par nous ?
        self._auto_tried = False       # une seule tentative d'auto-démarrage par session
        self._cache: dict[str, tuple[float, object]] = {}
        self._ow_auto_tried = False    # « lancer OpenWhispr à l'ouverture » : une fois par session
        self._ow_was_running: bool | None = None   # pour voir OpenWhispr se fermer
        self._upstream_was_up: bool | None = None  # pour voir OpenWhispr devenir prêt
        self._ow_busy = ""             # "starting" / "stopping" pendant l'action
        self._waiting_ow = False       # le pont attend qu'OpenWhispr soit prêt

    # --- cache de sonde (l'amont ne change pas d'une seconde à l'autre) ---
    def _cached(self, key: str, fn, ttl: float = 5.0):
        now = time.time()
        hit = self._cache.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
        value = fn()
        self._cache[key] = (now, value)
        return value

    def invalidate(self) -> None:
        self._cache.clear()

    # --- réglages ---------------------------------------------------------
    @property
    def host(self) -> str:
        return str(self.params.get("host") or sttbridge.DEFAULT_HOST)

    @property
    def port(self) -> int:
        try:
            return int(self.params.get("port") or sttbridge.DEFAULT_PORT)
        except (TypeError, ValueError):
            return sttbridge.DEFAULT_PORT

    @property
    def upstream(self) -> str:
        return str(self.params.get("upstream") or sttbridge.DEFAULT_UPSTREAM)

    @property
    def ow_exe(self) -> str:
        configured = str(self.params.get("openwhispr_path") or "")
        # clé = chemin réglé : changer le réglage prend effet tout de suite
        return self._cached("ow_exe:" + configured,
                            lambda: openwhispr.find_exe(configured), ttl=60.0)

    def ow_state(self) -> dict:
        """{exe, found, pid, running} — balayage des processus mis en cache 3 s."""
        exe = self.ow_exe

        def probe():
            procs = openwhispr.processes(exe) if exe else []
            return {"pid": openwhispr.main_pid(exe, procs) if procs else None,
                    "count": len(procs)}
        found = bool(exe) and os.path.isfile(exe)
        info = self._cached("ow_state", probe, ttl=3.0) if found else {"pid": None, "count": 0}
        return {"exe": exe, "found": found, "pid": info["pid"],
                "running": bool(info["count"])}

    def _ow_actions(self, state: dict) -> list[dict]:
        busy = bool(self._ow_busy)
        return [{"id": "ow_start", "style": "primary" if not state["running"] else "ghost",
                 "label_key": "btn.ow_start",
                 "enabled": state["found"] and not state["running"] and not busy},
                {"id": "ow_stop", "style": "ghost", "label_key": "btn.ow_stop",
                 "enabled": state["running"] and not busy}]

    # --- sondage ----------------------------------------------------------
    def dependencies(self) -> list[dict]:
        """Le serveur whisper d'OpenWhispr vers lequel le pont relaie. Surveillé ; ses boutons
        pilotent l'application OpenWhispr entière (jamais le serveur seul)."""
        return [{"id": "upstream", "label_key": "dep.stt_upstream", "target": self.upstream,
                 "actions": self._ow_actions(self.ow_state())}]

    def snapshot(self) -> dict:
        ours = self._bridge.running
        pid = sysinfo.listener_pid(self.port) if self.port else None
        external = bool(pid) and not ours
        upstream = self._cached(f"upstream:{self.upstream}",
                                lambda: sttbridge.probe_upstream(self.upstream))

        # Un process tiers (pid 0 = propriétaire inconnu côté noyau) ne compte pas comme
        # « notre » pont : on affiche l'avertissement, on ne prétend pas servir.
        if ours:
            phase = PHASE_RUNNING
        else:
            phase = PHASE_STOPPED
        if (ours and not upstream["up"]) or self._waiting_ow:
            phase = PHASE_STARTING      # le pont écoute sans amont, ou attend OpenWhispr

        stats = self._bridge.stats.snapshot()
        ow = self.ow_state()
        if self._ow_busy:
            ow_row = self.row(ROW_WARN, "row.ow_app", "value.ow_starting"
                              if self._ow_busy == "starting" else "value.ow_stopping")
        elif not ow["found"]:
            ow_row = self.row(ROW_WARN, "row.ow_app", "value.ow_missing",
                              value_params={"path": ow["exe"] or "OpenWhispr.exe"})
        elif ow["running"]:
            ow_row = self.row(ROW_OK if upstream["up"] else ROW_WARN, "row.ow_app",
                              "value.ow_running" if upstream["up"] else "value.ow_no_server",
                              value_params={"pid": ow["pid"] or "?"})
        else:
            ow_row = self.row(ROW_IDLE, "row.ow_app", "value.ow_closed")
        rows = [
            self.row(ROW_OK if ours else (ROW_WARN if external or self._waiting_ow else ROW_IDLE),
                     "row.stt_bridge",
                     "value.stt_listening" if ours else (
                         "value.stt_external" if external else
                         "value.stt_waiting_ow" if self._waiting_ow else "value.stt_not_listening"),
                     {"host": self.host, "port": self.port},
                     {"host": self.host, "port": self.port,
                      "pid": os.getpid() if ours else (pid if pid else "—")}),
            self.row(ROW_OK if upstream["up"] else ROW_WARN, "row.stt_upstream",
                     "value.stt_upstream_ok" if upstream["up"] else "value.stt_upstream_down",
                     value_params={"url": self.upstream, "code": upstream.get("code")}),
            ow_row,
            self.row(ROW_OK if stats["requests"] else ROW_IDLE, "row.stt_last",
                     "value.stt_last" if stats["requests"] else "value.stt_last_none",
                     value_params={"seconds": f"{stats['last_seconds']:.2f}",
                                   "chars": stats["last_chars"],
                                   "count": stats["requests"],
                                   "conv": stats.get("conversions", 0)}),
        ]
        if stats["errors"]:
            row = self.row(ROW_WARN, "row.stt_errors", "value.stt_errors",
                           value_params={"count": stats["errors"],
                                         "error": " ".join(str(stats["last_error"]).split())[:120]})
            row["tooltip"] = str(stats["last_error"]).strip()   # texte complet au survol
            rows.append(row)

        actions = [{"id": "toggle",
                    "style": "danger" if ours else "primary",
                    "label_key": "btn.stt_stop" if ours else "btn.stt_start",
                    "enabled": not external and not self._waiting_ow,
                    "accent": ours}]
        actions.extend(self._ow_actions(ow))
        actions.append({"id": "check", "style": "ghost", "label_key": "btn.stt_check",
                        "enabled": True})
        actions.append({"id": "copy_url", "style": "ghost", "label_key": "btn.stt_copy_url",
                        "enabled": True})

        return {
            "phase": phase,
            "url": f"http://{self.host}:{self.port}/v1",
            "rows": rows,
            "actions": actions,
            "toggles": [{"key": t.key, "label_key": t.label_key,
                         "value": bool(self.options.get(t.key, t.default))}
                        for t in SttBridgeType.toggles],
            "meta": {"pid": os.getpid() if ours else pid,
                     "ports": [{"port": self.port, "role_key": "port.stt_bridge"}],
                     "info": sysinfo.proc_info(os.getpid() if ours else pid)},
            "extra": {"ours": ours, "external": external, "stats": stats,
                      "openwhispr": {"exe": ow["exe"], "found": ow["found"],
                                     "running": ow["running"], "pid": ow["pid"],
                                     "server_up": upstream["up"]}},
            "tooltip": {"state_key": ("status.online" if ours else
                                      "status.external" if external else "status.stopped"),
                        "pid": os.getpid() if ours else pid},
        }

    # --- cycle de vie -----------------------------------------------------
    def start(self) -> str:
        if self._bridge.running:
            return "log.stt_already"
        if sysinfo.listener_pid(self.port) is not None:
            # Un autre process tient le port : on ne l'arrête pas, on ne le remplace pas.
            self._log("log.stt_port_busy", port=self.port)
            return "log.stt_port_busy"
        if self._opt("ow_with_bridge"):
            waited = self._ensure_openwhispr()
            if waited:
                return waited

        ok, message = self._bridge.start(self.host, self.port, self.upstream)
        if not ok:
            # « port indisponible » = un autre process tient l'adresse : c'est un refus, pas
            # une panne. Sous Windows le noyau le dit par WinError 10048 (cf. allow_reuse_address).
            if "indisponible" in message:
                self._log("log.stt_port_busy", port=self.port)
                return "log.stt_port_busy"
            self._log("log.stt_start_failed", error=message)
            return "log.stt_start_failed"
        self._started = True
        self.invalidate()
        self._log("log.stt_started", port=self.port, upstream=self.upstream)
        if not sttbridge.probe_upstream(self.upstream)["up"]:
            self._log("log.stt_upstream_missing", upstream=self.upstream)
        return "log.stt_started"

    def _opt(self, key: str) -> bool:
        default = next((t.default for t in SttBridgeType.toggles if t.key == key), False)
        return bool(self.options.get(key, default))

    def stop(self, close_ow: bool = True) -> str:
        if not self._bridge.running:
            return "log.stt_not_running"
        self._bridge.stop()
        self._started = False
        self._log("log.stt_stopped", port=self.port)
        if close_ow and self._opt("ow_stop_with_bridge") and self.ow_state()["running"]:
            self._log("log.ow_closed_with_bridge")
            self.ow_stop()
        return "log.stt_stopped"

    def _ensure_openwhispr(self) -> str:
        """Avant d'écouter : si le serveur amont ne répond pas et qu'OpenWhispr est installé,
        lance l'application (si besoin) et attend son serveur. "" = on peut démarrer le pont ;
        sinon la clé d'échec. OpenWhispr introuvable (amont réglé ailleurs) : on démarre quand
        même, avec l'avertissement habituel."""
        if self._upstream_up():
            return ""
        state = self.ow_state()
        if not state["found"]:
            return ""
        self._waiting_ow = True
        try:
            if not state["running"]:
                self._log("log.stt_launching_ow")
                result = self.ow_start()
                if result in ("log.ow_ready",):
                    return ""
                if result != "log.ow_already":
                    if result == "log.ow_not_ready":
                        self._log("log.stt_ow_not_ready", seconds=int(self.READY_TIMEOUT))
                        return "log.stt_ow_not_ready"
                    return result
            # OpenWhispr déjà ouvert mais serveur pas encore là (démarrage en cours)
            self._log("log.stt_waiting_ow", upstream=self.upstream)
            deadline = time.time() + self.READY_TIMEOUT
            while time.time() < deadline:
                if self._upstream_up():
                    return ""
                time.sleep(1.0)
            self._log("log.stt_ow_not_ready", seconds=int(self.READY_TIMEOUT))
            return "log.stt_ow_not_ready"
        finally:
            self._waiting_ow = False
            self.invalidate()

    def _stop_bridge_ow_gone(self) -> None:
        if self._bridge.running and self._opt("bridge_stop_with_ow"):
            self.stop(close_ow=False)
            self._log("log.stt_stopped_ow_closed")

    def _after_ready(self) -> None:
        """OpenWhispr prêt : démarre le pont seulement si l'interrupteur le demande (non par
        défaut) — et jamais pendant que le pont lui-même attend OpenWhispr."""
        self._upstream_was_up = True
        if (self._opt("bridge_on_ow_ready") and not self._waiting_ow and not self._bridge.running
                and sysinfo.listener_pid(self.port) is None):
            if self.start() == "log.stt_started":
                self._log("log.stt_started_when_ready")

    def action(self, action_id: str) -> str:
        if action_id == "toggle":
            return self.stop() if self._bridge.running else self.start()
        if action_id == "check":
            # GET / ne prouve rien : le serveur répond 200 même quand /inference refuse tout
            # (400 « Invalid request »). On teste donc une vraie transcription (silence 0,5 s).
            probe = sttbridge.probe_inference(self.upstream)
            self.invalidate()
            if probe["up"]:
                self._log("log.stt_inference_ok")
                return "log.stt_inference_ok"
            detail = f"HTTP {probe['code']}" if probe.get("code") else (probe.get("body") or "?")
            if probe.get("body") and probe.get("code"):
                detail += f" — {probe['body']}"
            self._log("log.stt_inference_bad", detail=detail[:160])
            return "log.stt_inference_bad"
        if action_id == "copy_url":
            return "log.stt_url_copied"
        if action_id == "ow_start":
            return self.ow_start()
        if action_id == "ow_stop":
            return self.ow_stop()
        return "log.not_running"

    # --- application OpenWhispr ------------------------------------------
    READY_TIMEOUT = 90.0

    def _upstream_up(self) -> bool:
        return bool(sttbridge.probe_upstream(self.upstream)["up"])

    def ow_start(self, wait: bool = True) -> str:
        """Lance OpenWhispr (l'application) puis attend que son serveur réponde."""
        state = self.ow_state()
        if not state["found"]:
            self._log("log.ow_missing", path=state["exe"] or "OpenWhispr.exe")
            return "log.ow_missing"
        if state["running"]:
            return "log.ow_already"
        self._ow_busy = "starting"
        try:
            try:
                pid = openwhispr.launch(state["exe"])
            except OSError as exc:
                self._log("log.ow_start_failed", error=str(exc))
                return "log.ow_start_failed"
            self._log("log.ow_launched", pid=pid)
            self.invalidate()
            if not wait:
                return "log.ow_launched"
            deadline = time.time() + self.READY_TIMEOUT
            while time.time() < deadline:
                if self._upstream_up():
                    self._log("log.ow_ready", seconds=f"{self.READY_TIMEOUT - (deadline - time.time()):.0f}",
                              upstream=self.upstream)
                    self._ow_was_running = True
                    self._after_ready()
                    return "log.ow_ready"
                time.sleep(1.0)
            self._log("log.ow_not_ready", seconds=int(self.READY_TIMEOUT), upstream=self.upstream)
            return "log.ow_not_ready"
        finally:
            self._ow_busy = ""
            self.invalidate()

    def ow_stop(self) -> str:
        state = self.ow_state()
        if not state["running"]:
            return "log.ow_not_running"
        self._ow_busy = "stopping"
        try:
            result = openwhispr.stop(state["exe"])
        finally:
            self._ow_busy = ""
            self.invalidate()
        key = {"closed": "log.ow_closed", "killed": "log.ow_killed",
               "not_running": "log.ow_not_running"}.get(result, "log.ow_stop_failed")
        self._log(key)
        if key in ("log.ow_closed", "log.ow_killed"):
            self._ow_was_running = False
            self._stop_bridge_ow_gone()
        return key

    def on_app_quit(self) -> None:
        """Fermeture de BGC : arrête le pont ; ferme OpenWhispr si l'interrupteur est mis — qu'il
        ait été lancé par BGC ou non (choix documenté : l'interrupteur dit « fermer à la
        fermeture »)."""
        if self._bridge.running:
            self.stop(close_ow=False)
        if self.options.get("ow_on_quit") and self.ow_state()["running"]:
            self._log("log.ow_quit_with_app")
            self.ow_stop()

    def dispose(self) -> None:
        """À la suppression du serveur : ne laisse pas le pont écouter dans le vide."""
        if self._bridge.running:
            self._bridge.stop()

    # --- démarrage automatique -------------------------------------------
    def maybe_auto_start(self, phase: str) -> None:
        """Appelé à chaque cycle par l'UI : démarre le pont une fois, si l'option est cochée.

        Une seule tentative par montée de l'app (drapeau `_auto_tried`) : si le port est pris ou
        ffmpeg absent, on ne réessaie pas toutes les 1,6 s — l'utilisateur a le bouton.
        """
        self._maybe_openwhispr()
        if self._auto_tried or self._bridge.running:
            return
        if not self.options.get("start_on_app_start", True):
            return
        self._auto_tried = True
        if sysinfo.listener_pid(self.port) is not None:
            self._log("log.stt_port_busy", port=self.port)
            return

        def run():
            if self.start() == "log.stt_started":
                self._log("log.stt_auto_started", port=self.port)
        # peut attendre OpenWhispr jusqu'à READY_TIMEOUT : pas dans le fil de sondage
        import threading
        threading.Thread(target=run, name="stt-autostart", daemon=True).start()


    def _maybe_openwhispr(self) -> None:
        """À chaque cycle : « lancer OpenWhispr à l'ouverture » (une fois), arrêt du pont quand
        OpenWhispr se ferme (passage ouvert → fermé : bouton, à la main, plantage) et départ du
        pont quand son serveur passe de muet à prêt — chacun selon son interrupteur."""
        if not self._ow_auto_tried:
            self._ow_auto_tried = True
            if self.options.get("ow_on_start") and not self.ow_state()["running"]:
                self._log("log.ow_auto_start")
                # le lancement attend le serveur : dans un fil, pour ne pas bloquer la sonde
                import threading
                threading.Thread(target=self.ow_start, name="openwhispr-start",
                                 daemon=True).start()
        if self._ow_busy or self._waiting_ow:
            return
        state = self.ow_state()
        if state["found"]:
            was, self._ow_was_running = self._ow_was_running, state["running"]
            if was and not state["running"]:
                self._stop_bridge_ow_gone()
        up = bool(self._cached(f"upstream:{self.upstream}",
                               lambda: sttbridge.probe_upstream(self.upstream))["up"])
        was_up, self._upstream_was_up = self._upstream_was_up, up
        if up and was_up is False:
            self._after_ready()


class SttBridgeType(ServerType):
    id = "stt"
    label_key = "type.stt.label"
    desc_key = "type.stt.desc"
    fields = [
        Field("host", "field.host", "text", sttbridge.DEFAULT_HOST),
        Field("port", "field.stt_port", "port", sttbridge.DEFAULT_PORT, required=True),
        Field("upstream", "field.stt_upstream", "url", sttbridge.DEFAULT_UPSTREAM,
              hint_key="field.stt_upstream_hint"),
        Field("openwhispr_path", "field.ow_path", "path", "", hint_key="field.ow_path_hint",
              browse="exe"),
    ]
    toggles = [Toggle("start_on_app_start", "toggle.stt_autostart", True),
               Toggle("ow_with_bridge", "toggle.ow_with_bridge", True, "section.ow_links"),
               Toggle("bridge_stop_with_ow", "toggle.bridge_stop_with_ow", True, "section.ow_links"),
               Toggle("ow_stop_with_bridge", "toggle.ow_stop_with_bridge", False,
                      "section.ow_links"),
               Toggle("bridge_on_ow_ready", "toggle.stt_when_ready", False, "section.ow_links"),
               Toggle("ow_on_start", "toggle.ow_on_start", False, "section.ow_links"),
               Toggle("ow_on_quit", "toggle.ow_on_quit", False, "section.ow_links")]
    supports_start_stop = True
    phase_labels = {"running": "status.stt_running", "stopped": "status.stt_stopped"}
    phase_keys = {"running": "log.stt_phase_running", "stopped": "log.stt_phase_stopped",
                  "starting": "log.stt_phase_starting"}

    def summary(self, params: dict) -> tuple[str, dict] | None:
        return ("summary.stt", {"host": params.get("host") or "127.0.0.1",
                                "port": params.get("port") or "?",
                                "upstream": params.get("upstream") or "?"})

    def controller(self, server: dict, log) -> Controller:
        return SttBridgeController(server, log)


STT_BRIDGE = register(SttBridgeType())
