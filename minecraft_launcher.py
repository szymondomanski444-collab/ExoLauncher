"""
Exo Launcher - launcher Minecraft (Java Edition).

Interfejs jest w HTML/CSS (index.html), a logika w Pythonie.
Okno otwiera się na pełnym ekranie dzięki pywebview.

Wymagania:
    pip install -r requirements.txt
    Zainstalowana Java (JDK/JRE 21 dla nowszych wersji gry).

Uruchomienie:
    python minecraft_launcher.py
"""

import json
import os
import subprocess
import sys
import threading
import uuid

import webview
import minecraft_launcher_lib as mll

APP_DIR = os.path.join(os.path.expanduser("~"), ".exo_launcher")
MC_DIR = os.path.join(APP_DIR, "minecraft")


def resource_path(name):
    """Ścieżka do pliku dołączonego do programu (działa też w exe z PyInstaller)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


class Api:
    """Metody dostępne z JavaScriptu jako pywebview.api.*"""

    def __init__(self):
        self.window = None
        self.versions = []

    # ----- pomocnicze wywołania do JS -----

    def _js(self, code):
        if self.window is not None:
            self.window.evaluate_js(code)

    def _status(self, text):
        self._js(f"setStatus({json.dumps(text)})")

    def _progress(self, pct):
        self._js(f"setProgress({pct})")

    def _error(self, text):
        self._js(f"onError({json.dumps(text)})")

    # ----- wywoływane z JS -----

    def init(self):
        """Pobiera listę wersji w tle i przekazuje ją do interfejsu."""
        def worker():
            try:
                self.versions = mll.utils.get_version_list()
                self._js("onVersionsLoaded()")
                self._status("Gotowe do gry")
            except Exception as e:
                self._error(f"Nie udało się pobrać listy wersji: {e}")

        threading.Thread(target=worker, daemon=True).start()
        return True

    def get_versions(self, snapshots):
        allowed = {"release"}
        if snapshots:
            allowed.add("snapshot")
        return [v["id"] for v in self.versions if v["type"] in allowed]

    def play(self, name, version):
        name = (name or "").strip()
        if not name:
            self._error("Podaj nick.")
            return False
        if not version:
            self._error("Wybierz wersję.")
            return False

        threading.Thread(target=self._install_and_launch,
                         args=(version, name), daemon=True).start()
        return True

    def quit(self):
        if self.window is not None:
            self.window.destroy()

    # ----- praca w tle -----

    def _install_and_launch(self, version, name):
        try:
            installed = {v["id"] for v in mll.utils.get_installed_versions(MC_DIR)}
            if version not in installed:
                state = {"max": 100}

                def set_status(t):
                    self._status(t)

                def set_max(m):
                    state["max"] = m or 100

                def set_progress(v):
                    self._progress(int(v * 100 / state["max"]))

                mll.install.install_minecraft_version(
                    version, MC_DIR,
                    callback={"setStatus": set_status,
                              "setMax": set_max,
                              "setProgress": set_progress},
                )

            options = {
                "username": name,
                "uuid": uuid.uuid3(uuid.NAMESPACE_OID, name).hex,
                "token": "",
            }
            command = mll.command.get_minecraft_command(version, MC_DIR, options)
            subprocess.Popen(command, cwd=MC_DIR)
            self._progress(100)
            self._status(f"Uruchomiono Minecraft {version}")
            self._js("onGameStarted()")
        except Exception as e:
            self._error(f"Błąd: {e}")


def main():
    os.makedirs(MC_DIR, exist_ok=True)
    api = Api()
    window = webview.create_window(
        "Exo Launcher",
        resource_path("index.html"),
        js_api=api,
        fullscreen=True,
        background_color="#000000",
        min_size=(900, 600),
    )
    api.window = window
    webview.start()


if __name__ == "__main__":
    main()
