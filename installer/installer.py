"""
ExoLauncher - instalator.

Rozpakowuje ExoLauncher.zip (dołączony do instalatora) do wybranego folderu,
tworzy skróty na pulpicie i w menu Start oraz zapisuje skrypt odinstalowania.

Budowany w CI przez PyInstaller (--windowed --onefile).
"""

import base64
import os
import subprocess
import sys
import time
import tkinter as tk
import zipfile
from tkinter import filedialog, messagebox, ttk

APP_NAME = "ExoLauncher"
BG = "#000000"
PANEL = "#111111"
LINE = "#242424"
FG = "#ffffff"
MUTED = "#8a8a8a"
DEFAULT_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), APP_NAME)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def ps_quote(text):
    return text.replace("'", "''")


def run_ps(command):
    """Uruchamia polecenie PowerShell bez okna (zakodowane, żeby nie psuły się cudzysłowy)."""
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True, text=True, creationflags=NO_WINDOW)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "Błąd PowerShell")
    return result.stdout.strip()


def close_running_launcher(exe):
    """Zamyka działający launcher, bo Windows nie pozwoli nadpisać zablokowanego ExoLauncher.exe.
    Czeka, aż plik zostanie zwolniony (zwykle kilka sekund)."""
    subprocess.run(["taskkill", "/F", "/IM", f"{APP_NAME}.exe"],
                   capture_output=True, creationflags=NO_WINDOW)
    deadline = time.time() + 30
    while os.path.exists(exe) and time.time() < deadline:
        try:
            with open(exe, "ab"):
                return
        except OSError:
            time.sleep(0.5)


def extract_member(z, member, target):
    """Wypakowuje jeden plik; przy blokadzie ponawia próbę przez chwilę."""
    for attempt in range(20):
        try:
            z.extract(member, target)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.5)


def special_folder(name):
    return run_ps(f"[Environment]::GetFolderPath('{name}')")


def make_shortcut(lnk_path, target, workdir):
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    run_ps(
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{ps_quote(lnk_path)}');"
        f"$s.TargetPath='{ps_quote(target)}';"
        f"$s.WorkingDirectory='{ps_quote(workdir)}';"
        f"$s.IconLocation='{ps_quote(target)},0';"
        f"$s.Save()")
    if not os.path.exists(lnk_path):
        raise RuntimeError(f"Nie udało się utworzyć skrótu: {lnk_path}")


def write_uninstaller(install_dir, desktop_lnk, startmenu_lnk):
    script = os.path.join(install_dir, "Odinstaluj ExoLauncher.bat")
    lines = [
        "@echo off",
        "echo Odinstalowywanie ExoLauncher...",
        f'del "{desktop_lnk}" 2>nul',
        f'del "{startmenu_lnk}" 2>nul',
        f'start "" cmd /c "timeout /t 2 >nul & rmdir /s /q "{install_dir}""',
    ]
    with open(script, "w", encoding="cp1250") as f:
        f.write("\r\n".join(lines) + "\r\n")
    return script


class Installer(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ExoLauncher - instalacja")
        self.geometry("560x520")
        self.resizable(False, False)
        self.configure(bg=BG)

        self.dir_var = tk.StringVar(value=DEFAULT_DIR)
        self.desktop_var = tk.BooleanVar(value=True)
        self.startmenu_var = tk.BooleanVar(value=True)
        self.run_var = tk.BooleanVar(value=True)
        self.installed = False

        self._style()
        self._build()

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Green.Horizontal.TProgressbar", troughcolor=LINE, background=FG,
                        bordercolor=LINE, lightcolor=FG, darkcolor=FG)

    def _build(self):
        pad = {"padx": 28}

        logo = None
        try:
            logo = tk.PhotoImage(file=resource("exo_logo.png")).subsample(4, 4)
        except tk.TclError:
            pass
        if logo is not None:
            self._logo = logo
            tk.Label(self, image=logo, bg=BG).pack(pady=(24, 0))
        tk.Label(self, text="ExoLauncher", bg=BG, fg=FG,
                 font=("Segoe UI", 22, "bold")).pack(pady=(8, 0))
        tk.Label(self, text="Instalacja launchera Minecraft", bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(pady=(2, 18))

        panel = tk.Frame(self, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        panel.pack(fill="x", **pad)

        tk.Label(panel, text="Folder instalacji", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
        row = tk.Frame(panel, bg=PANEL)
        row.pack(fill="x", padx=16)
        entry = tk.Entry(row, textvariable=self.dir_var, bg="#2a2a36", fg=FG,
                         insertbackground=FG, relief="flat", font=("Segoe UI", 10))
        entry.pack(side="left", fill="x", expand=True, ipady=6)
        self._button(row, "ZMIEŃ", self._choose_dir, ghost=True).pack(side="left", padx=(8, 0))

        checks = tk.Frame(panel, bg=PANEL)
        checks.pack(fill="x", padx=16, pady=14)
        for text, var in (("Skrót na pulpicie", self.desktop_var),
                          ("Wpis w menu Start", self.startmenu_var)):
            tk.Checkbutton(checks, text=text, variable=var, bg=PANEL, fg=FG,
                           selectcolor="#2a2a36", activebackground=PANEL,
                           activeforeground=FG, font=("Segoe UI", 10)).pack(anchor="w", pady=2)

        self.status = tk.StringVar(value="Gotowe do instalacji.")
        tk.Label(self, textvariable=self.status, bg=BG, fg=MUTED,
                 font=("Segoe UI", 10)).pack(anchor="w", pady=(22, 6), **pad)
        self.progress = ttk.Progressbar(self, mode="determinate",
                                        style="Green.Horizontal.TProgressbar")
        self.progress.pack(fill="x", **pad)

        buttons = tk.Frame(self, bg=BG)
        buttons.pack(side="bottom", fill="x", padx=28, pady=24)
        self.close_btn = self._button(buttons, "ZAMKNIJ", self.destroy, ghost=True)
        self.close_btn.pack(side="right")
        self.install_btn = self._button(buttons, "ZAINSTALUJ", self._start_install)
        self.install_btn.pack(side="right", padx=(0, 10))

        self.run_check = tk.Checkbutton(self, text="Uruchom ExoLauncher po instalacji",
                                        variable=self.run_var, bg=BG, fg=FG,
                                        selectcolor="#2a2a36", activebackground=BG,
                                        activeforeground=FG, font=("Segoe UI", 10))

    def _button(self, parent, text, command, ghost=False):
        if ghost:
            return tk.Button(parent, text=text, command=command, bg=BG, fg=FG,
                             activebackground=PANEL, activeforeground=FG, relief="solid",
                             bd=1, padx=14, pady=8, font=("Segoe UI", 9, "bold"), cursor="hand2")
        return tk.Button(parent, text=text, command=command, bg=FG, fg=BG,
                         activebackground=MUTED, activeforeground=BG, relief="flat",
                         padx=18, pady=9, font=("Segoe UI", 10, "bold"), cursor="hand2")

    def _choose_dir(self):
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get())
        if chosen:
            self.dir_var.set(os.path.join(chosen, APP_NAME))

    def _start_install(self):
        zip_path = resource("ExoLauncher.zip")
        if not os.path.exists(zip_path):
            messagebox.showerror("Błąd", "Brak pliku ExoLauncher.zip w instalatorze.")
            return
        self.install_btn.config(state="disabled")
        self.status.set("Instaluję...")
        self.after(100, lambda: self._install(zip_path))

    def _install(self, zip_path):
        target = self.dir_var.get().strip()
        try:
            os.makedirs(target, exist_ok=True)
            # Przy aktualizacji stary launcher może jeszcze działać i blokować pliki.
            close_running_launcher(os.path.join(target, APP_NAME, f"{APP_NAME}.exe"))
            with zipfile.ZipFile(zip_path) as z:
                members = z.infolist()
                for i, member in enumerate(members, 1):
                    extract_member(z, member, target)
                    self.progress["value"] = i * 100 / len(members)
                    if i % 20 == 0:
                        self.update_idletasks()

            exe = os.path.join(target, APP_NAME, f"{APP_NAME}.exe")
            workdir = os.path.dirname(exe)

            desktop_lnk = os.path.join(special_folder("Desktop"), f"{APP_NAME}.lnk")
            startmenu_lnk = os.path.join(special_folder("StartMenu"), "Programs", f"{APP_NAME}.lnk")
            if self.desktop_var.get():
                make_shortcut(desktop_lnk, exe, workdir)
            if self.startmenu_var.get():
                make_shortcut(startmenu_lnk, exe, workdir)
            write_uninstaller(target, desktop_lnk, startmenu_lnk)

            self.installed = True
            self.progress["value"] = 100
            self.status.set("Instalacja zakończona.")
            self.install_btn.config(text="URUCHOM", state="normal",
                                    command=lambda: self._finish(exe))
            self.run_check.pack(side="bottom", pady=(0, 4))
        except Exception as e:
            self.install_btn.config(state="normal")
            self.status.set("Błąd instalacji.")
            messagebox.showerror("Błąd instalacji", str(e))

    def _finish(self, exe):
        if self.run_var.get():
            subprocess.Popen([exe], cwd=os.path.dirname(exe))
        self.destroy()


if __name__ == "__main__":
    Installer().mainloop()
