"""Connexion USB à la tablette Android via ADB.

`adb reverse tcp:PORT tcp:PORT` fait que http://localhost:PORT sur la tablette arrive sur le PC
par le câble : pas de Wi-Fi, pas de pare-feu, et « localhost » est un contexte sécurisé pour Chrome.
"""
import logging
import os
import shutil
import subprocess
import threading
import urllib.request
import zipfile

log = logging.getLogger("adb")
ADB_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
NO_WINDOW = 0x08000000


class AdbManager:
    def __init__(self, tools_dir, port, on_change=None):
        self.tools_dir = tools_dir
        self.port = port
        self.on_change = on_change or (lambda: None)
        self.adb = None
        self.status = "init"          # no_adb | no_device | unauthorized | offline | ready
        self.devices = {}             # serial -> {"state", "model"}
        self.opened = set()           # appareils sur lesquels la page a déjà été ouverte
        self.auto_open = True
        self._stop = threading.Event()
        self._thread = None
        self.locate()

    # ------------------------------------------------------------------ outils
    def locate(self):
        cands = [os.path.join(self.tools_dir, "platform-tools", "adb.exe")]
        w = shutil.which("adb")
        if w:
            cands.append(w)
        la = os.environ.get("LOCALAPPDATA", "")
        cands.append(os.path.join(la, "Android", "Sdk", "platform-tools", "adb.exe"))
        for c in cands:
            if c and os.path.isfile(c):
                self.adb = c
                return c
        self.adb = None
        return None

    def run(self, *args, timeout=8):
        if not self.adb:
            return 1, ""
        try:
            r = subprocess.run([self.adb, *args], capture_output=True, text=True, timeout=timeout,
                               creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except (subprocess.TimeoutExpired, OSError) as e:
            return 1, str(e)

    def download(self, progress=None):
        os.makedirs(self.tools_dir, exist_ok=True)
        zpath = os.path.join(self.tools_dir, "platform-tools.zip")
        if progress:
            progress("Téléchargement d'ADB (8 Mo)…")
        urllib.request.urlretrieve(ADB_URL, zpath + ".part")
        os.replace(zpath + ".part", zpath)
        with zipfile.ZipFile(zpath) as z:
            for name in z.namelist():
                if name.startswith("platform-tools/") and ".." not in name:
                    z.extract(name, self.tools_dir)
        os.remove(zpath)
        return self.locate() is not None

    # ------------------------------------------------------------------ surveillance
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="adb", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self.adb:
            for serial, d in self.devices.items():
                if d["state"] == "device":
                    self.run("-s", serial, "reverse", "--remove", f"tcp:{self.port}", timeout=3)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:  # noqa: BLE001
                log.exception("erreur ADB")
            self._stop.wait(2.0)

    def _set(self, status):
        if status != self.status:
            self.status = status
            self.on_change()

    def poll(self):
        if not self.adb and not self.locate():
            self._set("no_adb")
            return
        rc, out = self.run("devices", "-l", timeout=15)
        devs = {}
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and not line.startswith("*"):
                model = next((p.split(":", 1)[1] for p in parts[2:] if p.startswith("model:")), parts[0])
                devs[parts[0]] = {"state": parts[1], "model": model.replace("_", " ")}
        changed = devs != self.devices
        self.devices = devs
        self.opened &= set(devs)
        ready = [s for s, d in devs.items() if d["state"] == "device"]
        for s in ready:
            self.ensure_reverse(s)
            if self.auto_open and s not in self.opened:
                self.open_page(s)
        if ready:
            self._set("ready")
        elif any(d["state"] == "unauthorized" for d in devs.values()):
            self._set("unauthorized")
        elif devs:
            self._set("offline")
        else:
            self._set("no_device")
        if changed:
            self.on_change()

    def ensure_reverse(self, serial):
        rc, out = self.run("-s", serial, "reverse", "--list")
        if f"tcp:{self.port} tcp:{self.port}" not in out:
            rc, out = self.run("-s", serial, "reverse", f"tcp:{self.port}", f"tcp:{self.port}")
            log.info("adb reverse %s : %s", serial, "ok" if rc == 0 else out.strip())

    def open_page(self, serial=None):
        serials = [serial] if serial else [s for s, d in self.devices.items() if d["state"] == "device"]
        url = f"http://localhost:{self.port}/"
        for s in serials:
            self.ensure_reverse(s)
            rc, out = self.run("-s", s, "shell", "pm", "path", "com.android.chrome")
            if "package:" in out:
                rc, out = self.run("-s", s, "shell", "am", "start", "-a", "android.intent.action.VIEW",
                                   "-n", "com.android.chrome/com.google.android.apps.chrome.Main", "-d", url)
            else:
                rc, out = self.run("-s", s, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url)
            log.info("ouverture de la page sur %s : %s", s, "ok" if rc == 0 else out.strip())
            self.opened.add(s)

    def model(self):
        for d in self.devices.values():
            if d["state"] == "device":
                return d["model"]
        return None
