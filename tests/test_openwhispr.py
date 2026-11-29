"""OpenWhispr piloté depuis la tuile STT (21 nov 2026) : détection, processus, lancement,
arrêt, interrupteurs, sous-ligne et MCP."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from bgc import mcpserver, openwhispr
from bgc import presentation as pres
from bgc.core import deps
from bgc.plugins import sttbridge as stt_plugin


@pytest.fixture
def fake_install(tmp_path, monkeypatch):
    """Un « OpenWhispr.exe » (copie de Python) dans un dossier d'installation factice."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    install = tmp_path / "local" / "Programs" / "OpenWhispr"
    install.mkdir(parents=True)
    exe = install / openwhispr.EXE_NAME
    if os.name == "nt":   # python.exe du venv = lanceur : on copie le vrai, avec ses DLL
        base = os.path.join(sys.base_prefix, "python.exe")
        for name in os.listdir(sys.base_prefix):
            if name.lower().endswith(".dll"):
                shutil.copy2(os.path.join(sys.base_prefix, name), install / name)
    else:
        base = os.path.realpath(sys.executable)
    shutil.copy2(base, exe)
    monkeypatch.setenv("PYTHONHOME", sys.base_prefix)   # la copie retrouve sa bibliothèque
    return str(exe)


def test_find_exe_prefers_setting_then_known_places(fake_install, tmp_path):
    assert openwhispr.find_exe() == fake_install                    # %LOCALAPPDATA%\Programs
    assert openwhispr.find_exe(str(tmp_path / "x.exe")) == str(tmp_path / "x.exe")  # tel quel
    os.remove(fake_install)
    assert openwhispr.find_exe() == ""


def test_processes_are_recognised_by_path_and_stopped(fake_install):
    proc = subprocess.Popen([fake_install, "-c", "import time; time.sleep(60)"])
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env=env)
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not openwhispr.processes(fake_install):
            time.sleep(0.1)
        found = {p.pid for p in openwhispr.processes(fake_install)}
        assert proc.pid in found and other.pid not in found      # jamais un autre Python
        assert openwhispr.main_pid(fake_install) == proc.pid
        # pas de fenêtre à fermer ici : arrêt forcé de SES processus seulement
        assert openwhispr.stop(fake_install, graceful=0.6) in ("killed", "closed")
        assert proc.wait(5) is not None and other.poll() is None
        assert openwhispr.stop(fake_install) == "not_running"
    finally:
        for p in (proc, other):
            if p.poll() is None:
                p.kill()


def _controller(options=None, path=""):
    return stt_plugin.SttBridgeController(
        {"id": "stt", "type": "stt", "params": {"port": 8770,
                                                "upstream": "http://127.0.0.1:8178",
                                                "openwhispr_path": path},
         "options": dict(options or {})}, lambda *a, **k: None)


def test_buttons_follow_the_app_state(fake_install, monkeypatch):
    ctl = _controller(path=fake_install)
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": False})
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: [])
    snap = ctl.snapshot()
    ids = {a["id"]: a["enabled"] for a in snap["actions"]}
    assert ids["ow_start"] and not ids["ow_stop"]
    dep = ctl.dependencies()[0]
    assert [a["id"] for a in dep["actions"] if a["enabled"]] == ["ow_start"]
    assert any(r["label_key"] == "row.ow_app" and r["value_key"] == "value.ow_closed"
               for r in snap["rows"])
    keys = [t["key"] for t in snap["toggles"]]
    assert keys == ["start_on_app_start", "ow_with_bridge", "bridge_stop_with_ow",
                    "ow_stop_with_bridge", "bridge_on_ow_ready", "ow_on_start", "ow_on_quit"]
    defaults = {t["key"]: t["value"] for t in snap["toggles"]}
    assert defaults == {"start_on_app_start": True, "ow_with_bridge": True,
                        "bridge_stop_with_ow": True, "ow_stop_with_bridge": False,
                        "bridge_on_ow_ready": False, "ow_on_start": False, "ow_on_quit": False}
    sections = {t.key: t.section_key for t in stt_plugin.SttBridgeType.toggles}
    assert sections.pop("start_on_app_start") == ""
    assert set(sections.values()) == {"section.ow_links"}
    missing = _controller(path=fake_install + ".absent")
    assert not {a["id"]: a["enabled"] for a in missing.snapshot()["actions"]}["ow_start"]


def _fake_bridge(ctl, monkeypatch):
    """Le fil du pont remplacé par un drapeau : start/stop sans ouvrir de port."""
    class Bridge:
        running = False
        stats = ctl._bridge.stats

        def start(self, host, port, upstream):
            self.running = True
            return True, ""

        def stop(self):
            self.running = False
    ctl._bridge = Bridge()
    monkeypatch.setattr(stt_plugin.sysinfo, "listener_pid", lambda port, fresh=False: None)
    return ctl._bridge


def test_opening_openwhispr_never_starts_the_bridge(fake_install, monkeypatch):
    # ancienne clé « bridge_when_ready » restée dans une config : ignorée sans effet
    ctl = _controller(options={"bridge_when_ready": True, "start_on_app_start": False},
                      path=fake_install)
    ctl.READY_TIMEOUT = 5
    bridge = _fake_bridge(ctl, monkeypatch)
    state = {"up": False, "procs": []}
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": state["up"]})
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: list(state["procs"]))
    monkeypatch.setattr(stt_plugin.openwhispr, "main_pid", lambda exe, procs=None: 77)

    def launch(exe):
        state.update(up=True, procs=[object()])
        return 4242
    monkeypatch.setattr(stt_plugin.openwhispr, "launch", launch)
    assert ctl.action("ow_start") == "log.ow_ready"             # lancé depuis BGC
    ctl.maybe_auto_start("stopped")
    assert not bridge.running
    state.update(up=False, procs=[]); ctl.invalidate(); ctl.maybe_auto_start("stopped")
    state.update(up=True, procs=[object()]); ctl.invalidate()   # ouvert à la main
    ctl.maybe_auto_start("stopped")
    assert not bridge.running


def test_starting_the_bridge_launches_openwhispr_first(fake_install, monkeypatch):
    ctl = _controller(path=fake_install)
    ctl.READY_TIMEOUT = 5
    bridge = _fake_bridge(ctl, monkeypatch)
    order, calls = [], {"n": 0}
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: [])
    monkeypatch.setattr(stt_plugin.openwhispr, "launch", lambda exe: order.append("ow") or 4242)

    def probe(url):
        calls["n"] += 1
        return {"up": bool(order) and calls["n"] >= 3}
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", probe)
    real_start = bridge.start
    bridge.start = lambda *a: order.append("bridge") or real_start(*a)
    assert ctl.action("toggle") == "log.stt_started"
    assert order == ["ow", "bridge"] and bridge.running and not ctl._waiting_ow
    # arrêter le pont ne ferme pas OpenWhispr
    stops = []
    monkeypatch.setattr(stt_plugin.openwhispr, "stop", lambda exe, **k: stops.append(1) or "closed")
    assert ctl.action("toggle") == "log.stt_stopped" and stops == []


def test_bridge_waits_with_a_clear_error_when_openwhispr_never_answers(fake_install, monkeypatch):
    ctl = _controller(path=fake_install)
    ctl.READY_TIMEOUT = 1.5
    bridge = _fake_bridge(ctl, monkeypatch)
    logs = []
    ctl._log = lambda key, **kw: logs.append(key)
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: [object()])  # ouvert
    monkeypatch.setattr(stt_plugin.openwhispr, "main_pid", lambda exe, procs=None: 77)
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": False})
    assert ctl.start() == "log.stt_ow_not_ready"
    assert not bridge.running and "log.stt_waiting_ow" in logs
    assert "log.stt_ow_not_ready" in mcpserver.FAILURE_KEYS
    # pendant l'attente : phase « démarrage », ligne explicite, bouton grisé
    ctl._waiting_ow = True
    snap = ctl.snapshot()
    assert snap["phase"] == stt_plugin.PHASE_STARTING
    assert snap["rows"][0]["value_key"] == "value.stt_waiting_ow"
    assert not {a["id"]: a["enabled"] for a in snap["actions"]}["toggle"]


def test_openwhispr_closing_stops_the_bridge(fake_install, monkeypatch):
    ctl = _controller(options={"start_on_app_start": False}, path=fake_install)
    bridge = _fake_bridge(ctl, monkeypatch)
    logs = []
    ctl._log = lambda key, **kw: logs.append(key)
    state = {"procs": [object()]}
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: list(state["procs"]))
    monkeypatch.setattr(stt_plugin.openwhispr, "main_pid", lambda exe, procs=None: 77)
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": True})
    assert ctl.start() == "log.stt_started"
    ctl.maybe_auto_start("running")
    assert bridge.running
    state["procs"] = []                       # fermé à la main / planté
    ctl.invalidate(); ctl.maybe_auto_start("running")
    assert not bridge.running and logs[-1] == "log.stt_stopped_ow_closed"
    ctl.invalidate(); ctl.maybe_auto_start("stopped")             # pas de relance derrière
    assert not bridge.running
    # via le bouton « Fermer OpenWhispr »
    state["procs"] = [object()]
    ctl.invalidate(); assert ctl.start() == "log.stt_started"
    monkeypatch.setattr(stt_plugin.openwhispr, "stop",
                        lambda exe, **k: state.update(procs=[]) or "closed")
    assert ctl.action("ow_stop") == "log.ow_closed"
    assert not bridge.running and logs[-1] == "log.stt_stopped_ow_closed"


def test_every_link_is_a_switch(fake_install, monkeypatch):
    state = {"up": False, "procs": []}
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": state["up"]})
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: list(state["procs"]))
    monkeypatch.setattr(stt_plugin.openwhispr, "main_pid", lambda exe, procs=None: 77)
    launched, stops = [], []

    def launch(exe):
        launched.append(exe)
        state.update(up=True, procs=[object()])
        return 4242

    def stop(exe, **k):
        stops.append(exe)
        state.update(up=False, procs=[])
        return "closed"
    monkeypatch.setattr(stt_plugin.openwhispr, "launch", launch)
    monkeypatch.setattr(stt_plugin.openwhispr, "stop", stop)
    # « lancer OpenWhispr en démarrant le pont » coupé : le pont démarre seul
    ctl = _controller(options={"ow_with_bridge": False, "start_on_app_start": False},
                      path=fake_install)
    bridge = _fake_bridge(ctl, monkeypatch)
    assert ctl.start() == "log.stt_started" and launched == [] and bridge.running
    ctl.stop()
    # « arrêter le pont quand OpenWhispr se ferme » coupé : le pont reste
    ctl = _controller(options={"bridge_stop_with_ow": False, "start_on_app_start": False},
                      path=fake_install)
    bridge = _fake_bridge(ctl, monkeypatch)
    assert ctl.start() == "log.stt_started" and launched == [fake_install]
    assert ctl.action("ow_stop") == "log.ow_closed" and bridge.running
    ctl.stop()
    # « fermer OpenWhispr en arrêtant le pont » mis
    ctl = _controller(options={"ow_stop_with_bridge": True, "start_on_app_start": False},
                      path=fake_install)
    bridge = _fake_bridge(ctl, monkeypatch)
    assert ctl.start() == "log.stt_started"
    stops.clear()
    assert ctl.action("toggle") == "log.stt_stopped" and stops == [fake_install]
    # … mais quitter BGC ne ferme OpenWhispr que via « fermer à la fermeture de BGC »
    state.update(up=True, procs=[object()])
    ctl.invalidate(); ctl.start(); stops.clear()
    ctl.on_app_quit()
    assert stops == [] and not bridge.running
    # « démarrer le pont quand OpenWhispr est prêt » mis : ouverture à la main → pont
    state.update(up=False, procs=[])
    ctl = _controller(options={"bridge_on_ow_ready": True, "start_on_app_start": False},
                      path=fake_install)
    bridge = _fake_bridge(ctl, monkeypatch)
    ctl.maybe_auto_start("stopped")
    assert not bridge.running
    state.update(up=True, procs=[object()]); ctl.invalidate()
    ctl.maybe_auto_start("stopped")
    assert bridge.running


def test_quitting_bgc_stops_the_bridge_and_closes_openwhispr_only_if_asked(fake_install,
                                                                         monkeypatch):
    stops = []
    monkeypatch.setattr(stt_plugin.openwhispr, "stop", lambda exe, **k: stops.append(exe) or "closed")
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: [object()])
    monkeypatch.setattr(stt_plugin.openwhispr, "main_pid", lambda exe, procs=None: 77)
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": True})
    ctl = _controller(options={"ow_on_quit": False}, path=fake_install)
    bridge = _fake_bridge(ctl, monkeypatch)
    ctl.start()
    ctl.on_app_quit()
    assert stops == [] and not bridge.running
    _controller(options={"ow_on_quit": True}, path=fake_install).on_app_quit()
    assert stops == [fake_install]


def test_launch_at_bgc_start_only_once_and_only_if_closed(fake_install, monkeypatch):
    monkeypatch.setattr(stt_plugin.sttbridge, "probe_upstream", lambda url: {"up": False})
    monkeypatch.setattr(stt_plugin.openwhispr, "processes", lambda exe: [])
    launched = []
    ctl = _controller(options={"ow_on_start": True, "start_on_app_start": False},
                      path=fake_install)
    monkeypatch.setattr(ctl, "ow_start", lambda wait=True: launched.append(1) or "log.ow_ready")
    ctl.maybe_auto_start("stopped")
    ctl.maybe_auto_start("stopped")
    time.sleep(0.2)
    assert launched == [1]


def test_probe_keeps_dependency_actions_and_mcp_runs_them():
    out = deps.probe_one({"id": "upstream", "target": "", "up": True, "pids": [],
                          "actions": [{"id": "ow_stop", "label_key": "btn.ow_stop"}]})
    assert out["actions"][0]["id"] == "ow_stop"
    from tests.test_items import _App, _Ctl

    class Ctl(_Ctl):
        def action(self, action_id):
            self.done.append(("", action_id))
            return "log.ow_closed"

    app = _App()
    rt = app.runtimes[0]
    rt.controller = Ctl()
    rt.snapshot_data = dict(rt.snapshot_data)
    rt.snapshot_data["deps"] = [{**out, "label_key": "dep.stt_upstream"}]
    rt.refresh = lambda: None
    tools = mcpserver.McpTools(app)
    data = json.loads(tools.call("list_items", {"server_id": "dock"})["content"][0]["text"])
    assert data["dependencies"][0]["item_id"] == "dep:upstream"
    assert data["dependencies"][0]["actions"][0]["id"] == "ow_stop"
    result = tools.call("item_action", {"server_id": "dock", "item_id": "dep:upstream",
                                        "action": "ow_stop"})
    body = json.loads(result["content"][0]["text"])
    assert not result.get("isError") and body["ok"] and rt.controller.done == [("", "ow_stop")]
    bad = tools.call("item_action", {"server_id": "dock", "item_id": "dep:upstream",
                                     "action": "rm"})
    assert bad.get("isError") and rt.controller.done == [("", "ow_stop")]
    assert pres.dep_label(rt.snapshot_data["deps"][0])
