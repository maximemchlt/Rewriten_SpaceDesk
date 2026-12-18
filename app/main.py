"""Pseudospacedesk — utiliser une tablette Android comme second écran par câble USB."""
import ctypes
import logging
import logging.handlers
import os
import sys
import tkinter as tk
from tkinter import ttk, messagebox

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(APP_DIR)
sys.path.insert(0, APP_DIR)

from winapi import set_dpi_awareness, list_monitors  # noqa: E402

set_dpi_awareness()  # avant toute fenêtre ou capture

from core import Core  # noqa: E402

RES_LABELS = {"auto": "Auto (résolution native de la tablette)", "2560x1600": "2560 × 1600 (très net, moins fluide)",
              "1920x1200": "1920 × 1200 (recommandé)", "1680x1050": "1680 × 1050", "1440x900": "1440 × 900",
              "1280x800": "1280 × 800 (le plus fluide)", "2560x1440": "2560 × 1440 (16:9)",
              "1920x1080": "1920 × 1080 (16:9)"}
POS_LABELS = {"right": "À droite de l'écran du PC", "left": "À gauche de l'écran du PC",
              "top": "Au-dessus de l'écran du PC", "bottom": "En dessous de l'écran du PC"}
SCALE_LABELS = {"auto": "Auto", "windows": "Ne pas toucher (réglage Windows)", "100": "100 %", "125": "125 %",
                "150": "150 %", "175": "175 %", "200": "200 %", "250": "250 %"}
QUALITY_LABELS = {"rapide": "Rapide (réseau léger)", "equilibree": "Équilibrée (recommandé)",
                  "nette": "Nette (texte parfait, plus lourd)"}
FPS_LABELS = {30: "30 images/s", 60: "60 images/s"}
ADB_TEXT = {
    "init": ("Recherche de la tablette…", "#888"),
    "no_adb": ("ADB n'est pas installé : clique sur « Installer ADB ».", "#c0392b"),
    "no_device": ("Aucune tablette détectée en mode débogage USB.", "#d68910"),
    "unauthorized": ("Autorise ce PC : une fenêtre « Autoriser le débogage USB ? » est affichée sur la tablette.",
                     "#d68910"),
    "offline": ("Tablette détectée mais hors ligne : débranche/rebranche le câble.", "#d68910"),
}
HELP_NO_DEVICE = ("Sur la tablette : Paramètres › À propos de la tablette › touche 7 fois « Version de HyperOS ». "
                  "Puis Paramètres › Paramètres supplémentaires › Options pour les développeurs › active "
                  "« Débogage USB ». Rebranche le câble et accepte la demande d'autorisation.")


def setup_logging():
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(os.path.join(BASE_DIR, "pseudospacedesk.log"), maxBytes=1_000_000,
                                              backupCount=1, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def single_instance():
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\Pseudospacedesk-instance")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


class App:
    def __init__(self, root, core):
        self.root, self.core = root, core
        self.last_version = -1
        root.title("Pseudospacedesk")
        root.minsize(560, 600)
        try:
            ttk.Style().theme_use("vista")
        except tk.TclError:
            pass
        st = ttk.Style()
        st.configure("Title.TLabel", font=("Segoe UI", 17, "bold"))
        st.configure("Sub.TLabel", foreground="#666")
        st.configure("Big.TButton", font=("Segoe UI", 11, "bold"), padding=(18, 8))
        st.configure("Status.TLabel", font=("Segoe UI", 10, "bold"))

        f = ttk.Frame(root, padding=(16, 12))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Pseudospacedesk", style="Title.TLabel").pack(anchor="w")
        ttk.Label(f, text="Ta tablette comme second écran, par câble USB", style="Sub.TLabel").pack(anchor="w")

        top = ttk.Frame(f)
        top.pack(fill="x", pady=(10, 6))
        self.dot = tk.Canvas(top, width=14, height=14, highlightthickness=0)
        self.dot.pack(side="left")
        self.dot_id = self.dot.create_oval(2, 2, 12, 12, fill="#888", outline="")
        self.status = ttk.Label(top, text="", style="Status.TLabel")
        self.status.pack(side="left", padx=6)
        self.btn_start = ttk.Button(top, text="Démarrer", style="Big.TButton", command=self.toggle)
        self.btn_start.pack(side="right")

        # --- tablette
        g = ttk.LabelFrame(f, text=" Tablette (USB) ", padding=10)
        g.pack(fill="x", pady=6)
        self.tab_lbl = tk.Label(g, text="", anchor="w", justify="left", wraplength=500, font=("Segoe UI", 9, "bold"))
        self.tab_lbl.pack(fill="x")
        self.tab_help = ttk.Label(g, text="", wraplength=500, justify="left", style="Sub.TLabel")
        self.tab_help.pack(fill="x", pady=(2, 4))
        row = ttk.Frame(g)
        row.pack(fill="x")
        self.btn_open = ttk.Button(row, text="Ouvrir l'affichage sur la tablette", command=core.open_on_tablet)
        self.btn_open.pack(side="left")
        self.btn_adb = ttk.Button(row, text="Installer ADB (8 Mo, Google)", command=self.install_adb)
        self.auto_open = tk.BooleanVar(value=core.cfg["auto_open"])
        ttk.Checkbutton(row, text="Ouvrir automatiquement", variable=self.auto_open,
                        command=lambda: core.set_option("auto_open", self.auto_open.get())).pack(side="right")

        # --- écran
        g = ttk.LabelFrame(f, text=" Écran ", padding=10)
        g.pack(fill="x", pady=6)
        self.mode = tk.StringVar(value=core.cfg["mode"])
        r = ttk.Frame(g)
        r.pack(fill="x")
        ttk.Radiobutton(r, text="Étendu (second écran)", value="extended", variable=self.mode,
                        command=self.on_mode).pack(side="left")
        ttk.Radiobutton(r, text="Miroir (copie d'un écran)", value="mirror", variable=self.mode,
                        command=self.on_mode).pack(side="left", padx=16)
        drv = ttk.Frame(g)
        drv.pack(fill="x", pady=(6, 2))
        self.drv_lbl = ttk.Label(drv, text="")
        self.drv_lbl.pack(side="left")
        self.btn_drv = ttk.Button(drv, text="Installer le pilote", command=self.install_driver)
        grid = ttk.Frame(g)
        grid.pack(fill="x", pady=(4, 0))
        grid.columnconfigure(1, weight=1)
        self.cb_res = self._combo(grid, 0, "Résolution", RES_LABELS, "resolution")
        self.cb_pos = self._combo(grid, 1, "Position", POS_LABELS, "position")
        self.cb_scale = self._combo(grid, 2, "Taille du texte", SCALE_LABELS, "scale")
        ttk.Label(grid, text="Écran copié").grid(row=3, column=0, sticky="w", pady=3)
        self.mon_var = tk.StringVar()
        self.cb_mon = ttk.Combobox(grid, textvariable=self.mon_var, state="readonly")
        self.cb_mon.grid(row=3, column=1, sticky="ew", pady=3, padx=(10, 0))
        self.cb_mon.bind("<<ComboboxSelected>>", self.on_monitor)
        self.cb_mon.bind("<Button-1>", lambda e: self.refresh_monitors())
        self.refresh_monitors()

        # --- image
        g = ttk.LabelFrame(f, text=" Image ", padding=10)
        g.pack(fill="x", pady=6)
        g.columnconfigure(1, weight=1)
        self._combo(g, 0, "Qualité", QUALITY_LABELS, "quality")
        self._combo(g, 1, "Fluidité", FPS_LABELS, "fps")

        row = ttk.Frame(f)
        row.pack(fill="x", pady=(6, 4))
        self.stats = ttk.Label(row, text="", style="Sub.TLabel")
        self.stats.pack(side="left")
        ttk.Button(row, text="Paramètres d'affichage Windows",
                   command=lambda: os.startfile("ms-settings:display")).pack(side="right")

        self.log = tk.Text(f, height=7, wrap="word", font=("Consolas", 8), relief="flat", background="#f4f4f4")
        self.log.pack(fill="both", expand=True, pady=(4, 0))
        self.log.configure(state="disabled")

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.update_mode_widgets()
        self.poll()

    def _combo(self, parent, row, label, labels, key):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        var = tk.StringVar(value=labels.get(self.core.cfg[key], str(self.core.cfg[key])))
        cb = ttk.Combobox(parent, textvariable=var, values=list(labels.values()), state="readonly")
        cb.grid(row=row, column=1, sticky="ew", pady=3, padx=(10, 0))
        rev = {v: k for k, v in labels.items()}
        cb.bind("<<ComboboxSelected>>", lambda e: self.core.set_option(key, rev[var.get()]))
        return cb

    # ------------------------------------------------------------------ actions
    def toggle(self):
        if self.core.running:
            self.core.stop()
        else:
            self.core.start()

    def on_mode(self):
        self.core.set_option("mode", self.mode.get())
        self.update_mode_widgets()

    def update_mode_widgets(self):
        ext = self.mode.get() == "extended"
        for cb in (self.cb_res, self.cb_pos, self.cb_scale):
            cb.configure(state="readonly" if ext else "disabled")
        self.cb_mon.configure(state="disabled" if ext else "readonly")

    def refresh_monitors(self):
        mons = [m for m in list_monitors() if not m.is_virtual]
        self.monitors = {m.label(): m.device for m in mons}
        self.cb_mon.configure(values=list(self.monitors))
        cur = self.core.cfg.get("mirror_device")
        for lbl, dev in self.monitors.items():
            if dev == cur or (not cur and mons and dev == mons[0].device):
                self.mon_var.set(lbl)

    def on_monitor(self, _e=None):
        self.core.set_option("mirror_device", self.monitors.get(self.mon_var.get(), ""))

    def install_adb(self):
        if messagebox.askyesno("Installer ADB",
                               "Télécharger les « Android platform-tools » officiels de Google "
                               "(platform-tools-latest-windows.zip, ~8 Mo, depuis dl.google.com) "
                               "dans le dossier « tools » de l'application ?\n\nRien n'est installé dans Windows."):
            self.core.install_adb()

    def install_driver(self):
        if messagebox.askyesno("Installer le pilote d'écran virtuel",
                               "Télécharger et installer le pilote « Parsec Virtual Display » "
                               "(parsec-vdd-0.45.0.0.exe, ~0,5 Mo, depuis builds.parsec.app) ?\n\n"
                               "Windows va demander l'autorisation administrateur. Ce pilote permet de créer "
                               "un vrai second écran (étendu) ; il ne s'active que quand Pseudospacedesk tourne."):
            self.core.install_driver()

    def on_close(self):
        self.status.configure(text="Fermeture…")
        self.root.update()
        self.core.shutdown()
        self.root.destroy()

    # ------------------------------------------------------------------ rafraîchissement
    def poll(self):
        try:
            if self.core.version != self.last_version:
                self.last_version = self.core.version
                self.render(self.core.snapshot())
        finally:
            self.root.after(400, self.poll)

    def render(self, s):
        if s["busy"]:
            color, text = "#d68910", "Patiente…"
        elif not s["running"]:
            color, text = "#888", "Arrêté"
        elif s["client"]:
            color, text = "#1e8449", "Tablette affichée"
        else:
            color, text = "#2e86c1", "En marche — en attente de la tablette"
        self.dot.itemconfigure(self.dot_id, fill=color)
        self.status.configure(text=text)
        self.btn_start.configure(text="Arrêter" if s["running"] else "Démarrer",
                                 state="disabled" if s["busy"] else "normal")

        a = s["adb"]
        if a == "ready":
            self.tab_lbl.configure(text=f"✔ {s['model'] or 'Tablette'} connectée par USB", fg="#1e8449")
        else:
            t, c = ADB_TEXT.get(a, ("", "#888"))
            self.tab_lbl.configure(text=t, fg=c)
        self.tab_help.configure(text=HELP_NO_DEVICE if a in ("no_adb", "no_device", "offline") else "")
        if a == "no_adb":
            self.btn_adb.pack(side="left", padx=8)
        else:
            self.btn_adb.pack_forget()
        self.btn_open.configure(state="normal" if a == "ready" and s["running"] else "disabled")

        if s["driver"]:
            self.drv_lbl.configure(text="✔ Pilote d'écran virtuel installé", foreground="#1e8449")
            self.btn_drv.pack_forget()
        else:
            self.drv_lbl.configure(text="Pilote d'écran virtuel absent (requis pour « Étendu »)",
                                   foreground="#c0392b")
            self.btn_drv.pack(side="right")

        parts = []
        if s["running"] and s["display"]:
            parts.append(s["display"])
        if s["client"]:
            st = s["stats"]
            parts.append(f"{st['fps']:.0f} img/s · {st['mbps']:.1f} Mo/s · capture {s['capture'] or '…'}")
        self.stats.configure(text="\n".join(parts))

        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", "\n".join(s["messages"][-60:]))
        self.log.see("end")
        self.log.configure(state="disabled")


def main():
    setup_logging()
    if not single_instance():
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo("Pseudospacedesk", "Pseudospacedesk est déjà ouvert.")
        return
    core = Core(BASE_DIR)
    root = tk.Tk()
    try:
        root.iconbitmap(default=os.path.join(APP_DIR, "web", "icon.ico"))
    except tk.TclError:
        pass
    App(root, core)
    if core.cfg.get("auto_start", True):
        core.start()
    root.mainloop()


if __name__ == "__main__":
    main()
