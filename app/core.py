"""Orchestration : serveur web, ADB, écran virtuel, flux d'images et entrées tactiles."""
import asyncio
import collections
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import vdd as vddmod
from adb import AdbManager
from injector import Injector
from server import WebServer
from streamer import Streamer
from winapi import (DISPLAY_DEVICE_ATTACHED_TO_DESKTOP, display_adapters, find_monitor, force_extend_topology,
                    list_modes, position_next_to_primary, primary_monitor, set_mode, set_scale)


def attached_outputs():
    return [n for n, (_, fl) in display_adapters().items() if fl & DISPLAY_DEVICE_ATTACHED_TO_DESKTOP]

log = logging.getLogger("core")

DEFAULTS = {
    "port": 8765,
    "mode": "extended",          # extended | mirror
    "resolution": "1920x1200",   # auto | LxH
    "position": "right",         # right | left | top | bottom
    "scale": "auto",             # auto | windows | 100 | 125 | ...
    "fps": 30,
    "quality": "equilibree",     # rapide | equilibree | nette
    "mirror_device": "",
    "auto_start": True,
    "auto_open": True,
}


class Core:
    def __init__(self, base_dir):
        self.base = base_dir
        self.cfg_path = os.path.join(base_dir, "config.json")
        self.cfg = dict(DEFAULTS)
        try:
            with open(self.cfg_path, encoding="utf-8") as f:
                self.cfg.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass
        self.web_dir = os.path.join(base_dir, "app", "web")
        self.tools_dir = os.path.join(base_dir, "tools")
        self.messages = collections.deque(maxlen=200)
        self.msg_lock = threading.Lock()
        self.version = 0

        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, name="net", daemon=True)
        self.thread.start()

        port = int(self.cfg["port"])
        self.server = WebServer(self.web_dir, port, self._on_ws)
        self.adb = AdbManager(self.tools_dir, port, on_change=self._changed)
        self.adb.auto_open = bool(self.cfg["auto_open"])
        self.streamer = Streamer(self.target_device)
        self.streamer.enc.preset = self.cfg["quality"]
        self.cap_exec = ThreadPoolExecutor(1, thread_name_prefix="capture")
        self.injector = None
        self.vdd = None
        self.virtual_device = None
        self.display_note = ""
        self.running = False
        self.busy = False
        self.client = None
        self.client_info = {}
        self.stats = {"fps": 0.0, "mbps": 0.0}
        self._driver_cache = (0.0, False)
        self._keep_task = None

    # ------------------------------------------------------------------ utilitaires
    def _run_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _changed(self):
        self.version += 1

    def say(self, msg, level=logging.INFO):
        log.log(level, msg)
        with self.msg_lock:
            self.messages.append(time.strftime("%H:%M:%S ") + msg)
        self._changed()

    def save(self):
        try:
            with open(self.cfg_path, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2, ensure_ascii=False)
        except OSError as e:
            log.warning("config non enregistrée : %s", e)

    def driver_installed(self):
        t, v = self._driver_cache
        if time.monotonic() - t > 3:
            v = vddmod.driver_installed()
            self._driver_cache = (time.monotonic(), v)
        return v

    def target_device(self):
        """Écran à diffuser (appelé depuis le thread de capture)."""
        if not self.running:
            return None
        if self.virtual_device:
            return self.virtual_device
        dev = self.cfg.get("mirror_device") or ""
        if dev and find_monitor(dev):
            return dev
        p = primary_monitor()
        return p.device if p else None

    # ------------------------------------------------------------------ API pour l'interface
    def start(self):
        self._call(self._start())

    def stop(self):
        self._call(self._stop())

    def shutdown(self, timeout=6):
        try:
            self._call(self._stop()).result(timeout)
        except Exception:  # noqa: BLE001
            log.exception("arrêt")
        self.loop.call_soon_threadsafe(self.loop.stop)

    def set_option(self, key, value):
        if self.cfg.get(key) == value:
            return
        self.cfg[key] = value
        self.save()
        if key == "quality":
            self.streamer.enc.preset = value
            self.streamer.force_full = True
        elif key == "auto_open":
            self.adb.auto_open = bool(value)
        elif key == "mirror_device":
            self.streamer.last_check = 0
        elif key == "mode" and self.running:
            self._call(self._restart_display())
        elif key in ("resolution", "position", "scale") and self.running and self.virtual_device:
            self.loop.call_soon_threadsafe(lambda: self.loop.run_in_executor(None, self._apply_display_settings))
        self._changed()

    def open_on_tablet(self):
        threading.Thread(target=self.adb.open_page, daemon=True).start()

    def install_adb(self):
        def job():
            try:
                ok = self.adb.download(self.say)
                self.say("ADB installé dans le dossier tools." if ok else "ADB introuvable après téléchargement.")
                self.adb.poll()
            except Exception as e:  # noqa: BLE001
                self.say(f"Échec du téléchargement d'ADB : {e}", logging.WARNING)
        threading.Thread(target=job, daemon=True).start()

    def install_driver(self):
        def job():
            try:
                ok, msg = vddmod.download_and_install(self.tools_dir, self.say)
                self._driver_cache = (0.0, False)
                self.say(msg)
                if ok and self.running and self.cfg["mode"] == "extended" and not self.virtual_device:
                    self._call(self._restart_display())
            except Exception as e:  # noqa: BLE001
                self.say(f"Échec de l'installation du pilote : {e}", logging.WARNING)
        threading.Thread(target=job, daemon=True).start()

    def snapshot(self):
        c = self.client
        with self.msg_lock:
            msgs = list(self.messages)
        return {
            "running": self.running, "busy": self.busy,
            "adb": self.adb.status, "model": self.adb.model(), "adb_path": self.adb.adb,
            "client": bool(c and c.alive), "stats": dict(self.stats),
            "display": self.display_note, "capture": self.streamer.kind,
            "rect": self.streamer.rect, "driver": self.driver_installed(),
            "virtual": self.virtual_device, "messages": msgs,
        }

    # ------------------------------------------------------------------ marche / arrêt
    async def _start(self):
        if self.running or self.busy:
            return
        self.busy = True
        self._changed()
        try:
            try:
                await self.server.start()
            except OSError as e:
                self.say(f"Impossible d'ouvrir le port {self.cfg['port']} ({e}). L'app est-elle déjà lancée ?",
                         logging.ERROR)
                return
            if self.injector is None:
                self.injector = Injector()
                if not self.injector.can_touch:
                    self.say("Injection tactile indisponible : le doigt agira comme une souris.")
            self.adb.start()
            self.running = True
            await asyncio.to_thread(self._setup_display)
            self._keep_task = asyncio.create_task(self._keepalive())
            self.say("Démarré. Branche la tablette (débogage USB activé).")
        finally:
            self.busy = False
            self._changed()

    async def _stop(self):
        if not self.running:
            return
        self.busy = True
        self._changed()
        try:
            self.running = False
            if self.client:
                await self.client.close()
            if self._keep_task:
                self._keep_task.cancel()
            if self.injector:
                self.injector.release_all()
            await asyncio.to_thread(self._destroy_virtual)
            await self.loop.run_in_executor(self.cap_exec, self.streamer.close)
            await asyncio.to_thread(self.adb.stop)
            await self.server.stop()
            self.display_note = ""
            self.say("Arrêté.")
        finally:
            self.busy = False
            self._changed()

    async def _restart_display(self):
        self.busy = True
        self._changed()
        try:
            await asyncio.to_thread(self._destroy_virtual)
            await asyncio.to_thread(self._setup_display)
            self.streamer.last_check = 0
        finally:
            self.busy = False
            self._changed()

    async def _keepalive(self):
        while True:
            await asyncio.sleep(0.1)
            if self.injector:
                try:
                    self.injector.keepalive()
                except OSError:
                    pass

    # ------------------------------------------------------------------ écran virtuel
    def _setup_display(self):
        self.virtual_device = None
        if self.cfg["mode"] == "extended":
            if not vddmod.driver_installed():
                self.say("Pilote d'écran virtuel absent : copie de l'écran principal en attendant "
                         "(bouton « Installer le pilote »).")
            else:
                try:
                    self._create_virtual()
                except Exception as e:  # noqa: BLE001
                    log.exception("écran virtuel")
                    self.say(f"Écran virtuel impossible ({e}) : copie de l'écran principal à la place.",
                             logging.WARNING)
                    self._destroy_virtual()
        if not self.virtual_device:
            dev = self.target_device()
            m = find_monitor(dev) if dev else None
            self.display_note = f"Miroir de {m.label()}" if m else "Aucun écran"
        self._changed()

    def _create_virtual(self):
        self.vdd = vddmod.ParsecVdd()
        before = set(vddmod.virtual_outputs(True))
        before_all = set(attached_outputs())
        idx = self.vdd.add()
        log.info("écran virtuel ajouté (index %s, pilote v%s)", idx, self.vdd.version())
        dev, forced, t0 = None, False, time.monotonic()
        while time.monotonic() - t0 < 10:
            new = sorted(set(vddmod.virtual_outputs(True)) - before)
            if not new and time.monotonic() - t0 > 3:
                new = sorted(set(attached_outputs()) - before_all)  # nom d'adaptateur inattendu
            new = [d for d in new if find_monitor(d)]
            if new:
                dev = new[0]
                break
            if not forced and time.monotonic() - t0 > 2.5:
                force_extend_topology()   # Windows était peut-être en mode « Dupliquer » / « Écran du PC »
                forced = True
            time.sleep(0.2)
        if not dev:
            raise OSError("l'écran virtuel n'apparaît pas dans Windows")
        self.virtual_device = dev
        self._apply_display_settings()

    def _wanted_resolution(self, dev):
        modes = {(w, h) for (w, h, f) in list_modes(dev)}
        res = self.cfg["resolution"]
        if res == "auto":
            cs = self.client_info.get("screen")
            if cs:
                if tuple(cs) in modes:
                    return tuple(cs)
                same = sorted((m for m in modes if m[0] <= cs[0] and abs(m[0] / m[1] - cs[0] / cs[1]) < 0.02),
                              reverse=True)
                if same:
                    return same[0]
            res = "1920x1200"
        w, h = (int(v) for v in res.split("x"))
        if (w, h) not in modes and modes:
            same = sorted((m for m in modes if abs(m[0] / m[1] - w / h) < 0.02), key=lambda m: abs(m[0] - w))
            w, h = same[0] if same else max(modes)
        return w, h

    def _apply_display_settings(self):
        dev = self.virtual_device
        if not dev:
            return
        w, h = self._wanted_resolution(dev)
        side = self.cfg["position"]
        ok, msg = set_mode(dev, w, h, position_next_to_primary(side, w, h))
        if not ok:
            self.say(f"Résolution {w}x{h} non appliquée : {msg}", logging.WARNING)
        sc = self.cfg["scale"]
        pct = None
        if sc == "auto":
            pct = 175 if w >= 2560 else 125 if w >= 1920 else 100
        elif sc != "windows":
            pct = int(sc)
        if pct and not set_scale(dev, pct):
            self.say(f"Échelle {pct} % non appliquée (règle-la dans Paramètres > Affichage).")
        names = {"right": "à droite", "left": "à gauche", "top": "au-dessus", "bottom": "en dessous"}
        m = find_monitor(dev)
        real = f"{m.width}x{m.height}" if m else f"{w}x{h}"
        self.display_note = f"Écran virtuel {real} {names.get(side, '')} de l'écran principal" + \
                            (f", échelle {pct} %" if pct else "")
        self.streamer.last_check = 0
        self.say(self.display_note)

    def _destroy_virtual(self):
        if self.vdd:
            try:
                self.vdd.close()
            except OSError:
                pass
        self.vdd = None
        self.virtual_device = None

    # ------------------------------------------------------------------ tablette (WebSocket)
    async def _on_ws(self, ws):
        if not self.running:
            await ws.send_text(json.dumps({"t": "status", "msg": "Pseudospacedesk est arrêté sur le PC."}))
            await asyncio.sleep(2)
            return
        old = self.client
        if old:
            await old.close()
        self.client = ws
        self.streamer.force_full = True
        self._changed()
        await ws.send_text(json.dumps({
            "t": "info", "touch": bool(self.injector and self.injector.can_touch),
            "pen": bool(self.injector and self.injector.can_pen)}))
        task = asyncio.create_task(self._stream(ws))
        try:
            while ws.alive:
                msg = await ws.recv()
                if msg is None:
                    break
                if isinstance(msg, str):
                    try:
                        await self._handle(ws, json.loads(msg))
                    except (ValueError, KeyError, TypeError, IndexError) as e:
                        log.debug("message ignoré : %s", e)
        finally:
            ws.alive = False
            task.cancel()
            if self.client is ws:
                self.client = None
                if self.injector:
                    self.injector.release_all()
            self.stats = {"fps": 0.0, "mbps": 0.0}
            self._changed()

    async def _handle(self, ws, m):
        t = m.get("t")
        if t == "ack":
            ws.inflight = max(0, ws.inflight - 1)
            ws.ack.set()
        elif t == "p":
            rect = self.streamer.rect
            if rect and self.injector:
                self.injector.set_target(*rect)
                for e in m["e"]:
                    if e[2] == "touch":
                        self.injector.touch(e[0], e[1], e[3], e[4])
                    elif e[2] == "pen":
                        self.injector.pen_event(e[0], e[3], e[4], e[5], e[6], e[7], e[8])
        elif t == "m":
            rect = self.streamer.rect
            if rect and self.injector:
                self.injector.set_target(*rect)
                self.injector.mouse(m.get("a"), m.get("x"), m.get("y"), m.get("b", "left"),
                                    m.get("dx", 0), m.get("dy", 0))
        elif t == "refresh":
            self.streamer.force_full = True
        elif t == "hello":
            sw, sh = int(m.get("sw", 0)), int(m.get("sh", 0))
            if sw and sh:
                self.client_info["screen"] = (max(sw, sh), min(sw, sh))
            self.say(f"Tablette connectée ({self.adb.model() or 'navigateur'}, écran {max(sw, sh)}x{min(sw, sh)}).")
            if self.cfg["resolution"] == "auto" and self.virtual_device:
                cur = self.streamer.rect
                want = await asyncio.to_thread(self._wanted_resolution, self.virtual_device)
                if not cur or (cur[2], cur[3]) != tuple(want):
                    await asyncio.to_thread(self._apply_display_settings)

    async def _stream(self, ws):
        loop = asyncio.get_running_loop()
        frames = nbytes = 0
        t_stat = time.monotonic()
        next_due = 0.0
        while ws.alive and self.running:
            if ws.inflight >= 2:
                ws.ack.clear()
                try:
                    await asyncio.wait_for(ws.ack.wait(), 2.0)
                except asyncio.TimeoutError:
                    ws.inflight = 0
                continue
            interval = 1.0 / max(5, int(self.cfg["fps"]))
            now = time.monotonic()
            if now < next_due:
                await asyncio.sleep(next_due - now)
            t0 = time.monotonic()
            try:
                msg = await loop.run_in_executor(self.cap_exec, self.streamer.produce, interval * 1000)
            except Exception:  # noqa: BLE001
                log.exception("production d'image")
                await asyncio.sleep(0.5)
                continue
            if msg is None:
                if self.streamer.kind != "DXGI":
                    await asyncio.sleep(interval)
            else:
                await ws.send_bytes(msg)
                ws.inflight += 1
                if not (msg[1] & 1):
                    frames += 1
                nbytes += len(msg)
                next_due = t0 + interval
            dt = time.monotonic() - t_stat
            if dt >= 1.0:
                self.stats = {"fps": frames / dt, "mbps": nbytes / dt / 1e6}
                frames = nbytes = 0
                t_stat = time.monotonic()
                self._changed()
