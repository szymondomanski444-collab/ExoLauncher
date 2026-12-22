"""
Exo Launcher - prosty launcher Minecraft (Java Edition) oparty o bibliotekę minecraft-launcher-lib.

Wymagania:
    pip install minecraft-launcher-lib
    Zainstalowana Java (np. JDK/JRE 21 dla nowszych wersji gry).

Uruchomienie:
    python minecraft_launcher.py
"""

import os
import subprocess
import threading
import tkinter as tk
import uuid
from tkinter import ttk, messagebox

import minecraft_launcher_lib as mll

APP_DIR = os.path.join(os.path.expanduser("~"), ".simple_mc_launcher")
MC_DIR = os.path.join(APP_DIR, "minecraft")


class Launcher(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Exo Launcher")
        self.geometry("440x300")
        self.resizable(False, False)

        self.all_versions = []
        self._build_ui()
        self.after(100, self.load_versions)

    # ---------- UI ----------

    def _build_ui(self):
        pad = {"padx": 12, "pady": 6}

        ttk.Label(self, text="Nick:").grid(row=0, column=0, sticky="w", **pad)
        self.username = tk.StringVar(value="Steve")
        ttk.Entry(self, textvariable=self.username, width=30).grid(
            row=0, column=1, sticky="ew", **pad)

        ttk.Label(self, text="Wersja:").grid(row=1, column=0, sticky="w", **pad)
        self.version_var = tk.StringVar()
        self.version_box = ttk.Combobox(
            self, textvariable=self.version_var, state="readonly", width=28)
        self.version_box.grid(row=1, column=1, sticky="ew", **pad)

        self.show_snapshots = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            self, text="Pokaż snapshoty", variable=self.show_snapshots,
            command=self.refresh_list).grid(row=2, column=1, sticky="w", **pad)

        self.play_btn = ttk.Button(self, text="GRAJ", command=self.start_play)
        self.play_btn.grid(row=3, column=0, columnspan=2, sticky="ew",
                           padx=12, pady=12)

        self.progress = ttk.Progressbar(self, mode="determinate")
        self.progress.grid(row=4, column=0, columnspan=2, sticky="ew", padx=12)

        self.status = tk.StringVar(value="Pobieranie listy wersji...")
        ttk.Label(self, textvariable=self.status).grid(
            row=5, column=0, columnspan=2, sticky="w", **pad)

        self.columnconfigure(1, weight=1)

    # ---------- Wersje ----------

    def load_versions(self):
        def worker():
            try:
                versions = mll.utils.get_version_list()
            except Exception as e:
                self.after(0, lambda: self.status.set(f"Błąd: {e}"))
                return
            self.all_versions = versions
            self.after(0, self.refresh_list)
            self.after(0, lambda: self.status.set("Gotowe."))

        threading.Thread(target=worker, daemon=True).start()

    def refresh_list(self):
        allowed = {"release"}
        if self.show_snapshots.get():
            allowed.add("snapshot")
        ids = [v["id"] for v in self.all_versions if v["type"] in allowed]
        self.version_box["values"] = ids
        if ids and self.version_var.get() not in ids:
            self.version_var.set(ids[0])

    # ---------- Granie ----------

    def start_play(self):
        version = self.version_var.get()
        name = self.username.get().strip()

        if not version:
            messagebox.showwarning("Brak wersji", "Wybierz wersję gry.")
            return
        if not name:
            messagebox.showwarning("Brak nicku", "Podaj nick.")
            return

        self.play_btn.config(state="disabled")
        threading.Thread(target=self._install_and_launch,
                         args=(version, name), daemon=True).start()

    def _install_and_launch(self, version, name):
        installed_ids = {v["id"] for v in mll.utils.get_installed_versions(MC_DIR)}

        if version not in installed_ids:
            callback = {
                "setStatus": lambda t: self.after(0, lambda: self.status.set(t)),
                "setProgress": lambda v: self.after(
                    0, lambda: self.progress.configure(value=v)),
                "setMax": lambda m: self.after(
                    0, lambda: self.progress.configure(maximum=m)),
            }
            try:
                mll.install.install_minecraft_version(version, MC_DIR, callback=callback)
            except Exception as e:
                self.after(0, lambda: self._fail(f"Instalacja nie powiodła się: {e}"))
                return

        try:
            options = {
                "username": name,
                "uuid": uuid.uuid3(uuid.NAMESPACE_OID, name).hex,
                "token": "",
            }
            command = mll.command.get_minecraft_command(version, MC_DIR, options)
            subprocess.Popen(command, cwd=MC_DIR)
            self.after(0, lambda: self.status.set(f"Uruchomiono Minecraft {version}."))
        except Exception as e:
            self.after(0, lambda: self._fail(f"Nie udało się uruchomić gry: {e}"))
            return

        self.after(0, lambda: self.play_btn.config(state="normal"))

    def _fail(self, msg):
        self.status.set(msg)
        self.play_btn.config(state="normal")
        messagebox.showerror("Błąd", msg)


if __name__ == "__main__":
    os.makedirs(MC_DIR, exist_ok=True)
    Launcher().mainloop()
