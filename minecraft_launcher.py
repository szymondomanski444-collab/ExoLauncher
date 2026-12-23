"""
ExoLauncher - launcher Minecraft (Java Edition).

Interfejs jest w HTML/CSS (index.html), a logika w Pythonie.
Okno działa w trybie bez ramki z własnym paskiem tytułu.

Logowanie:
  - bez konta (non-premium): wystarczy nick, UUID jest generowane lokalnie,
  - przez Microsoft (premium): wymaga ID aplikacji z Azure, patrz MS_CLIENT_ID.

Ustawienia zapisywane są w ~/.exo_launcher/settings.json.

Wymagania:
    pip install -r requirements.txt
    Zainstalowana Java (JDK/JRE 21 dla nowszych wersji gry).

Uruchomienie:
    python minecraft_launcher.py
"""

import json
import logging
import os
import shlex
import subprocess
import sys
import threading
import traceback
import uuid
from urllib.parse import urlparse, parse_qs

import webview
import minecraft_launcher_lib as mll

APP_DIR = os.path.join(os.path.expanduser("~"), ".exo_launcher")
MC_DIR = os.path.join(APP_DIR, "minecraft")
LOG_FILE = os.path.join(APP_DIR, "launcher.log")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")

os.makedirs(APP_DIR, exist_ok=True)
logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
log = logging.getLogger("exo")


def _log_uncaught(exc_type, exc, tb):
    log.error("Nieobsłużony błąd:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))


sys.excepthook = _log_uncaught
threading.excepthook = lambda args: _log_uncaught(args.exc_type, args.exc_value, args.exc_traceback)

# ID aplikacji Azure do logowania Microsoft. Bez niej przycisk logowania
# pokaże błąd, a tryb bez konta działa normalnie.
MS_CLIENT_ID = ""
MS_REDIRECT_URI = "https://login.live.com/oauth20_desktop.srf"

DEFAULT_SETTINGS = {
    "game_fullscreen": False,
    "game_width": 1280,
    "game_height": 720,
    "ram_mb": 4096,
    "java_path": "",
    "jvm_args": "",
    "launcher_fullscreen": False,
    "show_snapshots": False,
    "close_on_play": False,
}


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            settings.update(json.load(f))
    except (OSError, ValueError):
        pass  # brak pliku albo uszkodzony - używamy domyślnych
    return settings


def clean_settings(data):
    """Sprawdza i normalizuje wartości z interfejsu."""
    s = dict(DEFAULT_SETTINGS)
    s["game_fullscreen"] = bool(data.get("game_fullscreen"))
    s["launcher_fullscreen"] = bool(data.get("launcher_fullscreen"))
    s["show_snapshots"] = bool(data.get("show_snapshots"))
    s["close_on_play"] = bool(data.get("close_on_play"))
    s["game_width"] = max(640, min(7680, int(data.get("game_width", 1280))))
    s["game_height"] = max(480, min(4320, int(data.get("game_height", 720))))
    s["ram_mb"] = max(1024, min(32768, int(data.get("ram_mb", 4096))))
    s["java_path"] = str(data.get("java_path", "")).strip()
    s["jvm_args"] = str(data.get("jvm_args", "")).strip()
    return s


def resource_path(name):
    """Ścieżka do pliku dołączonego do programu (działa też w exe z PyInstaller)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


class Api:
    """Metody dostępne z JavaScriptu jako pywebview.api.*"""

    def __init__(self):
        self.window = None
        self.versions = []
        self.account = None  # dane konta Microsoft po zalogowaniu
        self.launcher_fs = False

    # ----- pomocnicze wywołania do JS -----

    def _js(self, code):
        """Uruchamia JS w osobnym wątku, żeby nie blokować obsługi kliknięcia."""
        def run():
            try:
                if self.window is not None:
                    self.window.evaluate_js(code)
            except Exception:
                log.exception("Błąd przy wywołaniu JS: %s", code[:120])

        threading.Thread(target=run, daemon=True).start()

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

    def get_settings(self):
        return load_settings()

    def save_settings(self, data):
        try:
            settings = clean_settings(data)
        except (TypeError, ValueError) as e:
            self._error(f"Nieprawidłowe ustawienia: {e}")
            return load_settings()

        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)

        if self.window is not None and settings["launcher_fullscreen"] != self.launcher_fs:
            self.window.toggle_fullscreen()
            self.launcher_fs = settings["launcher_fullscreen"]

        log.info("Zapisano ustawienia: %s", settings)
        return settings

    def play_offline(self, name):
        """Tryb bez konta: nick wpisany przez gracza."""
        try:
            name = (name or "").strip()
            log.info("Wybrano tryb bez konta, nick=%r", name)
            if not name:
                self._error("Podaj nick.")
                return False
            self.account = None
            self._js(f"onOfflineReady({json.dumps(name)})")
            return True
        except Exception:
            log.exception("play_offline")
            return False

    def login_microsoft(self):
        """Otwiera okno logowania Microsoft i czeka na wynik w tle."""
        if not MS_CLIENT_ID:
            self._error("Logowanie Microsoft wymaga ustawienia MS_CLIENT_ID w pliku programu.")
            return False

        threading.Thread(target=self._microsoft_flow, daemon=True).start()
        return True

    def play(self, name, version):
        name = (name or "").strip()
        if not version:
            self._error("Wybierz wersję.")
            return False
        if self.account is None and not name:
            self._error("Podaj nick.")
            return False

        threading.Thread(target=self._install_and_launch,
                         args=(version, name), daemon=True).start()
        return True

    def quit(self):
        if self.window is not None:
            self.window.destroy()

    def minimize(self):
        if self.window is not None:
            self.window.minimize()

    # ----- logowanie Microsoft -----

    def _microsoft_flow(self):
        try:
            login_url, state, code_verifier = mll.microsoft_account.get_secure_login_data(
                MS_CLIENT_ID, MS_REDIRECT_URI, None)

            auth_win = webview.create_window(
                "Logowanie Microsoft", login_url, width=520, height=680)

            code = None
            while True:
                try:
                    current = auth_win.get_current_url() or ""
                except Exception:
                    break  # okno zamknięte przez gracza
                if current.startswith(MS_REDIRECT_URI) and "code=" in current:
                    query = parse_qs(urlparse(current).query)
                    code = query.get("code", [None])[0]
                    break
                threading.Event().wait(0.5)

            try:
                auth_win.destroy()
            except Exception:
                pass

            if not code:
                self._error("Logowanie zostało anulowane.")
                return

            account = mll.microsoft_account.complete_login(
                MS_CLIENT_ID, None, MS_REDIRECT_URI, code, code_verifier)
            if account.get("error"):
                self.account = None
                self._error(f"Konto nie ma licencji Minecraft: {account.get('errorMessage', '')}")
                return
            self.account = account
            name = self.account["name"]
            self._js(f"onMicrosoftReady({json.dumps(name)})")
        except Exception as e:
            self.account = None
            self._error(f"Logowanie Microsoft nie powiodło się: {e}")

    # ----- instalacja i start gry -----

    def _install_and_launch(self, version, name):
        try:
            settings = load_settings()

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

            if self.account is not None:
                options = {
                    "username": self.account["name"],
                    "uuid": self.account["id"],
                    "token": self.account["access_token"],
                }
            else:
                options = {
                    "username": name,
                    "uuid": uuid.uuid3(uuid.NAMESPACE_OID, name).hex,
                    "token": "",
                }

            ram = settings["ram_mb"]
            jvm = [f"-Xmx{ram}M", f"-Xms{min(ram, 1024)}M"]
            if settings["jvm_args"]:
                jvm += shlex.split(settings["jvm_args"])
            options["jvmArguments"] = jvm
            options["customResolution"] = True
            options["resolutionWidth"] = str(settings["game_width"])
            options["resolutionHeight"] = str(settings["game_height"])
            if settings["java_path"]:
                options["executablePath"] = settings["java_path"]

            command = mll.command.get_minecraft_command(version, MC_DIR, options)
            if settings["game_fullscreen"]:
                command.append("--fullscreen")

            subprocess.Popen(command, cwd=MC_DIR)
            log.info("Uruchomiono grę %s, RAM=%s MB", version, ram)

            self._progress(100)
            self._status(f"Uruchomiono Minecraft {version}")
            self._js("onGameStarted()")

            if settings["close_on_play"]:
                self.quit()
        except Exception as e:
            log.exception("Start gry")
            self._error(f"Błąd: {e}")


def main():
    os.makedirs(MC_DIR, exist_ok=True)
    api = Api()
    window = webview.create_window(
        "ExoLauncher",
        resource_path("index.html"),
        js_api=api,
        width=1100,
        height=700,
        frameless=True,
        background_color="#000000",
        min_size=(900, 600),
    )
    api.window = window
    if load_settings()["launcher_fullscreen"]:
        api.launcher_fs = True
        window.toggle_fullscreen()
    webview.start()


if __name__ == "__main__":
    main()
