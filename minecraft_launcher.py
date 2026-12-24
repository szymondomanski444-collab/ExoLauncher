"""
ExoLauncher - launcher Minecraft (Java Edition).

Interfejs: index.html (HTML/CSS/JS), logika: ten plik (Python), okno: pywebview.

Funkcje:
  - profile (instancje) z osobnym folderem, wersją, loaderem i Quick Play,
  - loadery: Vanilla, Fabric, Forge (NeoForge nie jest obsługiwany przez tę wersję biblioteki),
  - konsola gry z logami na żywo,
  - czas gry liczony dla każdego profilu,
  - logowanie: bez konta (non-premium) albo Microsoft (premium, wymaga MS_CLIENT_ID),
  - wylogowanie,
  - sprawdzanie aktualizacji launchera z pliku version.txt w repozytorium.

Pliki danych: ~/.exo_launcher/ (settings.json, profiles.json, launcher.log, instances/).

Wymagania:
    pip install -r requirements.txt
    Java (JDK/JRE 21 dla nowszych wersji gry).
"""

import collections
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import shutil
import tempfile
import traceback
import urllib.error
import urllib.request
import uuid
import webbrowser
import zipfile
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote

import webview
import minecraft_launcher_lib as mll

APP_VERSION = "1.0.15"
UPDATE_VERSION_URL = "https://raw.githubusercontent.com/szymondomanski444-collab/ExoLauncher/main/version.txt"
INSTALLER_URL = "https://github.com/szymondomanski444-collab/ExoLauncher/raw/main/ExoLauncher-Setup.exe"

APP_DIR = os.path.join(os.path.expanduser("~"), ".exo_launcher")
MC_DIR = os.path.join(APP_DIR, "minecraft")          # wspólne wersje i biblioteki
INSTANCES_DIR = os.path.join(APP_DIR, "instances")   # osobny folder na każdy profil
LOG_FILE = os.path.join(APP_DIR, "launcher.log")
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
ACCOUNT_FILE = os.path.join(APP_DIR, "account.json")   # token sesji konta ExoLauncher
SERVER_URL = "https://exolauncher-sajkowy.vercel.app"  # backend na Vercelu (konta, znajomi)
UPDATE_CHECK_S = 1800                                  # co ile sekund sprawdzać nową wersję launchera
HEARTBEAT_S = 30                                      # co ile sygnał „jestem online”
PROFILES_FILE = os.path.join(APP_DIR, "profiles.json")

os.makedirs(APP_DIR, exist_ok=True)
logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
log = logging.getLogger("exo")

# Bufor logów launchera dla zakładki Konsola (te same wpisy co w launcher.log).
LAUNCHER_LINES = collections.deque(maxlen=2000)


class _BufferHandler(logging.Handler):
    def emit(self, record):
        try:
            LAUNCHER_LINES.append(self.format(record))
        except Exception:
            pass


_buf_handler = _BufferHandler()
_buf_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logging.getLogger().addHandler(_buf_handler)


def _log_uncaught(exc_type, exc, tb):
    log.error("Nieobsłużony błąd:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))


sys.excepthook = _log_uncaught
threading.excepthook = lambda args: _log_uncaught(args.exc_type, args.exc_value, args.exc_traceback)

# Zapis stosu przy natywnym crashu (np. w WebView2/WinForms).
import faulthandler
_fault_fh = open(LOG_FILE, "a", encoding="utf-8")
faulthandler.enable(file=_fault_fh, all_threads=True)


def _dump_all_stacks(reason):
    frames = sys._current_frames()
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = [f"--- {reason} ---"]
    for tid, frame in frames.items():
        parts.append(f"Wątek {names.get(tid, tid)}:")
        parts.append("".join(traceback.format_stack(frame)))
    log.error("\n".join(parts))


def _watchdog(api):
    """Sprawdza, czy JavaScript w oknie nadal wysyła sygnały (heartbeat).

    Nie dotyka okna z tego wątku, tylko patrzy na czas ostatniego sygnału.
    Jeśli okno przestaje odpowiadać, zapisuje stosy wszystkich wątków.
    """
    time.sleep(10)
    reported = False
    while True:
        silence = time.time() - api.last_beat
        if silence > 8 and not reported:
            reported = True
            _dump_all_stacks(f"UI nie odpowiada od {silence:.0f} s")
        elif silence <= 8 and reported:
            reported = False
            log.info("Okno znów odpowiada.")
        time.sleep(3)

# ID aplikacji Azure do logowania Microsoft (patrz instrukcja w rozmowie).
MS_CLIENT_ID = ""
MS_REDIRECT_URI = "https://login.live.com/oauth20_desktop.srf"

LOADERS = ("vanilla", "fabric", "forge", "neoforge", "optifine")
LOADER_NAMES = {"vanilla": "Vanilla", "fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge"}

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
    "curseforge_key": "",
}


# ----- dane na dysku -----

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def server_request(method, path, body=None, token=None):
    """Wywołanie API serwera. Zwraca (kod_statusu, dane_json). Rzuca OSError, gdy brak połączenia."""
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(SERVER_URL + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except ValueError:
            payload = {}
        return e.code, payload


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    settings.update(load_json(SETTINGS_FILE, {}))
    return settings


def clean_settings(data):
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
    s["curseforge_key"] = str(data.get("curseforge_key", "")).strip()
    return s


def curseforge_download_url(key, project_id, file_id):
    """Zwraca bezpośredni link do pliku moda albo None, gdy autor wyłączył pobieranie."""
    url = f"https://api.curseforge.com/v1/mods/{project_id}/files/{file_id}/download-url"
    req = urllib.request.Request(url, headers={"x-api-key": key, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read()).get("data")


def load_profiles():
    return load_json(PROFILES_FILE, [])


def save_profiles(profiles):
    save_json(PROFILES_FILE, profiles)


def clean_profile(data, existing=None):
    p = dict(existing or {})
    p["name"] = str(data.get("name", "")).strip()[:40] or "Profil"
    p["mc_version"] = str(data.get("mc_version", "")).strip()
    loader = str(data.get("loader", "vanilla"))
    p["loader"] = loader if loader in LOADERS else "vanilla"
    p["server"] = str(data.get("server", "")).strip()
    p["world"] = str(data.get("world", "")).strip()
    p["optifine_jar"] = str(data.get("optifine_jar", "")).strip()   # instalator OptiFine (.jar)
    return p


def parse_version_id(vid):
    """Z id wersji zwraca (wersja_minecrafta, loader) albo None, gdy nie rozpoznano.
    Przykłady: 1.21.1, fabric-loader-0.15.7-1.21.1, neoforge-21.1.265, 1.21.1-forge-52.0.1, 1.21.1-OptiFine_HD_U_J1."""
    if not vid:
        return None
    mc_re = r"\d+\.\d+(?:\.\d+)?"
    if re.fullmatch(mc_re, vid):
        return vid, "vanilla"
    if vid.startswith("fabric-loader-"):
        mc = vid.rsplit("-", 1)[-1]
        return (mc, "fabric") if re.fullmatch(mc_re, mc) else None
    m = re.match(r"neoforge-(\d+)\.(\d+)\.", vid)
    if m:
        minor = m.group(2)
        return (f"1.{m.group(1)}" + ("" if minor == "0" else f".{minor}"), "neoforge")
    m = re.match(rf"({mc_re})-forge", vid)
    if m:
        return m.group(1), "forge"
    m = re.match(rf"({mc_re})-OptiFine", vid)
    if m:
        return m.group(1), "optifine"
    return None


def version_tuple(text):
    return tuple(int(x) for x in text.split(".") if x.isdigit())


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def bundled_java():
    """Java 21 dołączona do paczki (folder java obok ExoLauncher.exe). Pusty tekst, gdy brak."""
    if not getattr(sys, "frozen", False):
        return ""
    path = os.path.join(os.path.dirname(sys.executable), "java", "bin", "java.exe")
    return path if os.path.exists(path) else ""


class Api:
    """Metody dostępne z JavaScriptu jako pywebview.api.*"""

    def __init__(self):
        self._window = None
        self.versions = []
        self.account = None        # konto Microsoft po zalogowaniu
        self.offline_name = None   # nick w trybie bez konta
        self.launcher_fs = False
        self._game_proc = None
        self.log_buffer = collections.deque(maxlen=2000)
        self.last_beat = time.time()  # ostatni sygnał z okna (patrz heartbeat)
        acc = load_json(ACCOUNT_FILE, {})
        if not isinstance(acc, dict):
            acc = {}
        self.account_token = acc.get("token") or None   # sesja konta ExoLauncher
        self.account_nick = acc.get("nick") or None
        self.game = acc.get("game") if isinstance(acc.get("game"), dict) else None   # konto gry: premium/offline
        self._hb_started = False
        self._notified_version = None        # ostatnia wersja, o której już powiadomiliśmy
        self._update_loop_started = False

    def heartbeat(self):
        """Wywoływane z JavaScriptu co 2 s; dzięki temu watchdog wie, że okno żyje."""
        self.last_beat = time.time()
        return True

    # ----- pomocnicze wywołania do JS -----

    def _js(self, code):
        """Uruchamia JS w osobnym wątku, żeby nie blokować obsługi kliknięcia."""
        def run():
            try:
                if self._window is not None:
                    self._window.evaluate_js(code)
            except Exception:
                log.exception("Błąd przy wywołaniu JS: %s", code[:120])

        threading.Thread(target=run, daemon=True).start()

    def _status(self, text):
        self._js(f"setStatus({json.dumps(text)})")

    def _progress(self, pct):
        self._js(f"setProgress({pct})")

    def _error(self, text):
        log.warning("Błąd dla użytkownika: %s", text)
        self._js(f"onError({json.dumps(text)})")

    # ----- start i aktualizacje -----

    def init(self):
        def worker():
            try:
                self.versions = mll.utils.get_version_list()
                self._js("onVersionsLoaded()")
                self._status("Gotowe do gry")
            except Exception as e:
                self._error(f"Nie udało się pobrać listy wersji: {e}")
            self._check_update()

        threading.Thread(target=worker, daemon=True).start()
        if not self._update_loop_started:
            self._update_loop_started = True
            threading.Thread(target=self._update_loop, daemon=True).start()
        return True

    def _update_loop(self):
        """Co UPDATE_CHECK_S sekund sprawdza, czy nie pojawiła się nowa wersja launchera."""
        while True:
            time.sleep(UPDATE_CHECK_S)
            self._check_update()

    def _check_update(self, manual=False):
        try:
            # parametr z czasem omija cache raw.githubusercontent.com (potrafi trzymać starą wersję kilka minut)
            req = urllib.request.Request(f"{UPDATE_VERSION_URL}?t={int(time.time())}",
                                         headers={"Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=10) as r:
                latest = r.read().decode("utf-8").strip()
            log.info("Sprawdzenie aktualizacji: zainstalowana %s, na GitHub %s", APP_VERSION, latest)
            info = {"current": APP_VERSION, "latest": latest,
                    "newer": version_tuple(latest) > version_tuple(APP_VERSION)}
        except Exception as e:
            log.warning("Sprawdzanie aktualizacji nie powiodło się: %s", e)
            if manual:
                self._js(f"onUpdateInfo({json.dumps({'current': APP_VERSION, 'error': str(e)})})")
            return
        if not manual:
            # w tle powiadamiamy tylko raz o każdej nowej wersji
            if not info["newer"] or info["latest"] == self._notified_version:
                return
        if info["newer"]:
            self._notified_version = info["latest"]
        self._js(f"onUpdateInfo({json.dumps(info)})")

    def check_update(self):
        threading.Thread(target=self._check_update, kwargs={"manual": True}, daemon=True).start()
        return True

    def install_update(self):
        """Pobiera najnowszy instalator i uruchamia go. Potem JS zamyka launcher."""
        def worker():
            try:
                self._status("Pobieram aktualizację...")
                # unikalny folder, bo stary ExoLauncher-Setup.exe w Temp może być zablokowany
                folder = tempfile.mkdtemp(prefix="exo_update_")
                path = os.path.join(folder, "ExoLauncher-Setup.exe")
                urllib.request.urlretrieve(INSTALLER_URL, path)
                subprocess.Popen([path], close_fds=True)
                self._js("onUpdateReady()")
            except Exception as e:
                log.exception("Aktualizacja nie powiodła się")
                self._error(f"Nie udało się pobrać aktualizacji: {e}")

        threading.Thread(target=worker, daemon=True).start()
        return True

    def get_versions(self, snapshots):
        allowed = {"release"}
        if snapshots:
            allowed.add("snapshot")
        return [v["id"] for v in self.versions if v["type"] in allowed]

    def get_log(self):
        return list(self.log_buffer)

    def get_launcher_log(self):
        return list(LAUNCHER_LINES)

    def get_version(self):
        return APP_VERSION

    # ----- ustawienia -----

    def get_settings(self):
        return load_settings()

    def save_settings(self, data):
        try:
            settings = clean_settings(data)
        except (TypeError, ValueError) as e:
            self._error(f"Nieprawidłowe ustawienia: {e}")
            return load_settings()

        save_json(SETTINGS_FILE, settings)
        if self._window is not None and settings["launcher_fullscreen"] != self.launcher_fs:
            self._window.toggle_fullscreen()
            self.launcher_fs = settings["launcher_fullscreen"]
        log.info("Zapisano ustawienia: %s", settings)
        return settings

    # ----- profile -----

    def get_profiles(self):
        return load_profiles()

    def create_profile(self, data):
        p = clean_profile(data)
        if not p["mc_version"]:
            self._error("Wybierz wersję Minecrafta.")
            return load_profiles()
        pid = uuid.uuid4().hex[:8]
        p.update({
            "id": pid,
            "game_dir": os.path.join(INSTANCES_DIR, pid),
            "playtime_s": 0,
            "last_played": None,
        })
        os.makedirs(p["game_dir"], exist_ok=True)
        profiles = load_profiles()
        profiles.append(p)
        save_profiles(profiles)
        log.info("Utworzono profil %s (%s %s)", p["name"], p["mc_version"], p["loader"])
        return profiles

    def open_profile_folder(self, pid):
        profile = next((p for p in load_profiles() if p["id"] == pid), None)
        if profile is None or not os.path.isdir(profile["game_dir"]):
            self._error("Folder gry tego profilu nie istnieje.")
            return False
        os.startfile(profile["game_dir"])
        return True

    def delete_profile(self, pid):
        # Folder z plikami gry zostaje na dysku, żeby nie stracić świata ani modów.
        profiles = [p for p in load_profiles() if p["id"] != pid]
        save_profiles(profiles)
        return profiles

    def _add_playtime(self, pid, seconds):
        profiles = load_profiles()
        for p in profiles:
            if p["id"] == pid:
                p["playtime_s"] = int(p.get("playtime_s", 0)) + seconds
                p["last_played"] = datetime.now().isoformat(timespec="minutes")
        save_profiles(profiles)

    # ----- logowanie -----

    def get_identity(self):
        if self.account is not None:
            return {"name": self.account["name"], "kind": "microsoft"}
        if self.offline_name:
            return {"name": self.offline_name, "kind": "offline"}
        return None

    def play_offline(self, name):
        name = (name or "").strip()
        if not name:
            self._error("Podaj nick.")
            return False
        if not self.account_token:
            self._error("Najpierw zaloguj się na konto ExoLauncher.")
            return False
        self.account = None
        self.offline_name = name
        self._save_game("offline", name)
        self._js(f"onOfflineReady({json.dumps(name)})")
        return True

    def login_microsoft(self):
        if not MS_CLIENT_ID:
            self._error("Logowanie Microsoft wymaga ustawienia MS_CLIENT_ID w pliku programu.")
            return False
        threading.Thread(target=self._microsoft_flow, daemon=True).start()
        return True

    def logout(self):
        self.account = None
        self.offline_name = None
        self._clear_account()
        self._js("onLoggedOut()")
        return True

    # ----- konto ExoLauncher i znajomi (serwer na Vercelu) -----

    def _store_account(self, token, nick):
        if nick != self.account_nick:
            self.game = None   # inne konto – nie przenosimy wyboru konta gry
        self.account_token = token
        self.account_nick = nick
        save_json(ACCOUNT_FILE, {"token": token, "nick": nick, "game": self.game})
        self._start_heartbeat()

    def _clear_account(self):
        try:
            os.remove(ACCOUNT_FILE)
        except OSError:
            pass
        self.account_token = None
        self.account_nick = None
        self.game = None

    def _save_game(self, kind, name):
        """Zapisuje wybór konta gry (premium albo offline) przypisany do konta ExoLauncher."""
        self.game = {"kind": kind, "name": name}
        if self.account_token:
            save_json(ACCOUNT_FILE, {"token": self.account_token, "nick": self.account_nick, "game": self.game})

    def _start_heartbeat(self):
        if not self._hb_started:
            self._hb_started = True
            threading.Thread(target=self._heartbeat_loop, daemon=True).start()

    def _expire_account(self):
        log.warning("Sesja konta ExoLauncher wygasła albo jest nieważna")
        if self.account is None:
            self.offline_name = None
        self._clear_account()
        self._js("onAccountExpired()")

    def account_restore(self):
        """Zapamiętane konto ExoLauncher: nick i konto gry offline (premium trzeba wybrać ponownie)."""
        if not (self.account_token and self.account_nick):
            return None
        self._start_heartbeat()
        game = self.game if self.game and self.game.get("kind") == "offline" else None
        if game:
            self.account = None
            self.offline_name = game["name"]
        return {"nick": self.account_nick, "game": game}

    def account_register(self, nick, password):
        return self._account_request("/api/register", nick, password)

    def account_login(self, nick, password):
        return self._account_request("/api/login", nick, password)

    def _account_request(self, path, nick, password):
        nick = (nick or "").strip()
        if not nick or not password:
            self._js(f"onAccountError({json.dumps('Podaj nick i hasło.')})")
            return False
        threading.Thread(target=self._account_worker, args=(path, nick, password), daemon=True).start()
        return True

    def _account_worker(self, path, nick, password):
        try:
            status, data = server_request("POST", path, {"nick": nick, "password": password})
        except (OSError, ValueError):
            log.warning("Brak połączenia z serwerem kont (%s)", path)
            self._js(f"onAccountError({json.dumps('Brak połączenia z serwerem.')})")
            return
        if status == 200 and data.get("token"):
            self._store_account(data["token"], data.get("nick", nick))
            log.info("Zalogowano na konto ExoLauncher: %s", self.account_nick)
            restored = self.account_restore()
            self._js(f"onAccountReady({json.dumps(restored['nick'])}, {json.dumps(restored['game'])})")
        else:
            self._js(f"onAccountError({json.dumps(data.get('error', 'Nie udało się połączyć z serwerem.'))})")

    def _heartbeat_loop(self):
        """Co HEARTBEAT_S sekund mówi serwerowi, że gracz jest online."""
        while True:
            time.sleep(HEARTBEAT_S)
            token = self.account_token
            if not token:
                continue
            try:
                status, _ = server_request("POST", "/api/heartbeat", token=token)
            except (OSError, ValueError):
                continue
            if status == 401:
                self._expire_account()

    def friends_get(self):
        if not self.account_token:
            return False
        threading.Thread(target=self._friends_worker, args=("GET",), daemon=True).start()
        return True

    def friends_action(self, action, nick):
        """action: request (zaproszenie), accept (przyjęcie), remove (usuń / odrzuć / anuluj)."""
        if not self.account_token:
            return False
        body = {"action": action, "nick": (nick or "").strip()}
        threading.Thread(target=self._friends_worker, args=("POST", body), daemon=True).start()
        return True

    def _friends_worker(self, method, body=None):
        token = self.account_token
        if not token:
            return
        try:
            if method == "GET":
                status, data = server_request("GET", "/api/friends", token=token)
            else:
                status, data = server_request("POST", "/api/friends", body, token=token)
        except (OSError, ValueError):
            self._js(f"showToast({json.dumps('Brak połączenia z serwerem.')})")
            return
        if status == 401:
            self._expire_account()
            return
        if method == "POST":
            if status != 200:
                self._js(f"showToast({json.dumps(data.get('error', 'Nie udało się wykonać akcji.'))})")
                return
            self._friends_worker("GET")   # po zmianie od razu pobierz świeżą listę
            return
        if status == 200:
            self._js(f"onFriendsLoaded({json.dumps(data)})")
        else:
            self._js(f"showToast({json.dumps(data.get('error', 'Nie udało się pobrać znajomych.'))})")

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
                    code = parse_qs(urlparse(current).query).get("code", [None])[0]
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
                self._error(f"Konto nie ma licencji Minecraft: {account.get('errorMessage', '')}")
                return
            self.account = account
            self.offline_name = None
            self._save_game("microsoft", account["name"])
            self._js(f"onMicrosoftReady({json.dumps(account['name'])})")
        except Exception as e:
            log.exception("Logowanie Microsoft")
            self.account = None
            self._error(f"Logowanie Microsoft nie powiodło się: {e}")

    def import_external_profiles(self):
        """Wybór folderu innego launchera (np. .minecraft albo folder SKLaunchera) i import jego profili."""
        if self._window is None:
            return False
        try:
            paths = self._window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=False)
        except Exception as e:
            self._error(f"Nie udało się otworzyć wyboru folderu: {e}")
            return False
        if not paths:
            return False
        threading.Thread(target=self._import_external_worker, args=(paths[0],), daemon=True).start()
        return True

    def _import_external_worker(self, folder):
        data = load_json(os.path.join(folder, "launcher_profiles.json"), None)
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            self._error("Nie znaleziono launcher_profiles.json w wybranym folderze.")
            return
        profiles = load_profiles()
        existing = {(p["name"], p["mc_version"], p["loader"]) for p in profiles}
        added, skipped = 0, 0
        for raw in data["profiles"].values():
            if not isinstance(raw, dict):
                skipped += 1
                continue
            name = str(raw.get("name", "")).strip()[:40] or "Profil"
            parsed = parse_version_id(str(raw.get("lastVersionId", "")))
            game_dir = str(raw.get("gameDir") or folder)
            if parsed is None or not os.path.isdir(game_dir):
                skipped += 1
                continue
            mc, loader = parsed
            if (name, mc, loader) in existing:
                skipped += 1
                continue
            profiles.append({
                "id": uuid.uuid4().hex[:8], "name": name, "mc_version": mc, "loader": loader,
                "server": "", "world": "", "optifine_jar": "",
                "game_dir": game_dir,   # zapisy i mody zostają w oryginalnym folderze, nic nie kopiujemy
                "playtime_s": 0, "last_played": None,
            })
            existing.add((name, mc, loader))
            added += 1
        save_profiles(profiles)
        log.info("Import profili z %s: dodano %d, pominięto %d", folder, added, skipped)
        self._js(f"onProfilesImported({added}, {skipped})")

    def import_mod_folder(self, data):
        """Wybór folderu z modami z innego launchera. Tworzy profil z wersją i loaderem z formularza
        i kopiuje do niego mody oraz konfigurację. Oryginalny folder zostaje bez zmian."""
        if self._window is None:
            return False
        if not clean_profile(data)["mc_version"]:
            self._error("Najpierw wybierz wersję Minecrafta w formularzu.")
            return False
        try:
            paths = self._window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=False)
        except Exception as e:
            self._error(f"Nie udało się otworzyć wyboru folderu: {e}")
            return False
        if not paths:
            return False
        threading.Thread(target=self._import_mod_folder_worker, args=(paths[0], data), daemon=True).start()
        return True

    def _import_mod_folder_worker(self, folder, data):
        try:
            src_mods = os.path.join(folder, "mods")
            has_mods_dir = os.path.isdir(src_mods)
            has_jars = any(f.lower().endswith(".jar") for f in os.listdir(folder))
            if not has_mods_dir and not has_jars:
                self._error("W wybranym folderze nie ma folderu mods ani plików .jar.")
                return
            p = clean_profile(data)
            pid = uuid.uuid4().hex[:8]
            p.update({"id": pid, "game_dir": os.path.join(INSTANCES_DIR, pid),
                      "playtime_s": 0, "last_played": None})
            os.makedirs(p["game_dir"], exist_ok=True)
            self._status("Kopiowanie modów i konfiguracji...")
            dest_mods = os.path.join(p["game_dir"], "mods")
            if has_mods_dir:
                shutil.copytree(src_mods, dest_mods, dirs_exist_ok=True)
            else:
                os.makedirs(dest_mods, exist_ok=True)
                for f in os.listdir(folder):
                    if f.lower().endswith(".jar"):
                        shutil.copy2(os.path.join(folder, f), dest_mods)
            for name in ("config", "resourcepacks", "shaderpacks", "datapacks", "options.txt"):
                src = os.path.join(folder, name)
                dst = os.path.join(p["game_dir"], name)
                if os.path.isdir(src):
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                elif os.path.isfile(src):
                    shutil.copy2(src, dst)
            count = len([f for f in os.listdir(dest_mods) if f.lower().endswith(".jar")])
            profiles = load_profiles()
            profiles.append(p)
            save_profiles(profiles)
            log.info("Import modów z %s do profilu %s: %d plików .jar", folder, p["name"], count)
            self._js(f"onModFolderImported({json.dumps(p['name'])}, {count})")
        except Exception as e:
            log.exception("Import folderu z modami")
            self._error(f"Nie udało się zaimportować modów: {e}")

    def pick_optifine_jar(self):
        """Otwiera wybór instalatora OptiFine (.jar); wynik wraca do JS przez onOptifinePicked."""
        if self._window is None:
            return False
        try:
            paths = self._window.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=False,
                file_types=("Instalator OptiFine (*.jar)",))
        except Exception as e:
            self._error(f"Nie udało się otworzyć wyboru pliku: {e}")
            return False
        self._js(f"onOptifinePicked({json.dumps(paths[0] if paths else '')})")
        return True

    # ----- paczki modów CurseForge -----

    def import_pack(self):
        """Otwiera wybór pliku paczki (.zip) i importuje ją w tle."""
        if self._window is None:
            return False
        try:
            paths = self._window.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=False,
                file_types=("Paczka modów CurseForge (*.zip)",))
        except Exception as e:
            self._error(f"Nie udało się otworzyć wyboru pliku: {e}")
            return False
        if not paths:
            return False
        threading.Thread(target=self._import_pack_worker, args=(paths[0],), daemon=True).start()
        return True

    def _import_pack_worker(self, zip_path):
        try:
            self._status("Import paczki modów...")
            with zipfile.ZipFile(zip_path) as z:
                manifest = json.loads(z.read("manifest.json"))
                mc = manifest["minecraft"]["version"]
                loader_id = manifest["minecraft"]["modLoaders"][0]["id"]  # np. neoforge-21.1.265
                loader, _, loader_version = loader_id.partition("-")
                if loader not in LOADERS:
                    raise RuntimeError(f"Nieobsługiwany loader w paczce: {loader}")

                self.create_profile({"name": manifest.get("name", "Paczka"),
                                     "mc_version": mc, "loader": loader})
                profiles = load_profiles()
                profile = profiles[-1]
                profile["loader_version"] = loader_version
                save_profiles(profiles)
                game_dir = profile["game_dir"]

                # pliki z paczki (konfiguracje, mody dołączone do paczki itd.)
                prefix = manifest.get("overrides", "overrides") + "/"
                for info in z.infolist():
                    if info.is_dir() or not info.filename.startswith(prefix):
                        continue
                    dest = os.path.join(game_dir, *info.filename[len(prefix):].split("/"))
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with z.open(info) as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)

            # mody z listy CurseForge
            mods_dir = os.path.join(game_dir, "mods")
            os.makedirs(mods_dir, exist_ok=True)
            key = load_settings().get("curseforge_key", "")
            files = manifest.get("files", [])
            missing = []
            for i, f in enumerate(files, 1):
                self._status(f"Pobieranie modów: {i}/{len(files)}")
                self._progress(int(i * 100 / len(files)))
                url = None
                if key:
                    try:
                        url = curseforge_download_url(key, f["projectID"], f["fileID"])
                    except Exception as e:
                        log.warning("Nie udało się pobrać linku do moda %s: %s", f, e)
                if not url:
                    missing.append(f)
                    continue
                name = unquote(url.rsplit("/", 1)[-1])
                urllib.request.urlretrieve(url, os.path.join(mods_dir, name))

            if missing:
                with open(os.path.join(game_dir, "BRAKUJACE_MODY.txt"), "w", encoding="utf-8") as f:
                    for m in missing:
                        f.write(f"projectID {m['projectID']} fileID {m['fileID']}\n")

            self._progress(100)
            self._status(f"Zaimportowano paczkę: {manifest.get('name', '')}")
            self._js(f"onPackImported({json.dumps({'name': manifest.get('name', ''), 'missing': len(missing), 'total': len(files), 'hasKey': bool(key)})})")
        except Exception as e:
            log.exception("Import paczki")
            self._error(f"Import paczki nie powiódł się: {e}")

    def fetch_missing_mods(self, pid):
        """Pobiera mody z BRAKUJACE_MODY.txt dla wybranego profilu."""
        key = load_settings().get("curseforge_key", "")
        if not key:
            self._error("Najpierw wpisz klucz API CurseForge w ustawieniach.")
            return False
        profile = next((p for p in load_profiles() if p["id"] == pid), None)
        if profile is None:
            self._error("Nie znaleziono profilu.")
            return False
        threading.Thread(target=self._fetch_missing_worker, args=(profile, key), daemon=True).start()
        return True

    def _fetch_missing_worker(self, profile, key):
        try:
            game_dir = profile["game_dir"]
            path = os.path.join(game_dir, "BRAKUJACE_MODY.txt")
            if not os.path.exists(path):
                self._js(f"onMissingDone({json.dumps({'got': 0, 'left': 0})})")
                return

            with open(path, encoding="utf-8") as f:
                lines = [line.strip() for line in f if line.strip()]
            mods_dir = os.path.join(game_dir, "mods")
            os.makedirs(mods_dir, exist_ok=True)

            left, got = [], 0
            for i, line in enumerate(lines, 1):
                self._status(f"Pobieranie brakujących modów: {i}/{len(lines)}")
                self._progress(int(i * 100 / len(lines)))
                parts = line.split()
                project_id, file_id = parts[1], parts[3]
                try:
                    url = curseforge_download_url(key, project_id, file_id)
                    if not url:
                        left.append(line)
                        continue
                    name = unquote(url.rsplit("/", 1)[-1])
                    urllib.request.urlretrieve(url, os.path.join(mods_dir, name))
                    got += 1
                except Exception as e:
                    log.warning("Nie udało się pobrać moda %s: %s", line, e)
                    left.append(line)

            if left:
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(left) + "\n")
            else:
                os.remove(path)

            self._progress(100)
            self._status(f"Pobrano {got} modów, nadal brakuje {len(left)}")
            self._js(f"onMissingDone({json.dumps({'got': got, 'left': len(left)})})")
        except Exception as e:
            log.exception("Pobieranie brakujących modów")
            self._error(f"Pobieranie modów nie powiodło się: {e}")

    def _ensure_neoforge(self, profile, mc, callback):
        ldr = mll.mod_loader.get_mod_loader("neoforge")
        lv = profile.get("loader_version") or ldr.get_latest_loader_version(mc)
        expected = ldr.get_installed_version(mc, lv)
        installed = {v["id"] for v in mll.utils.get_installed_versions(MC_DIR)}
        if expected not in installed:
            self._status(f"Instalacja {mc} + NeoForge {lv}...")
            mll.install.install_minecraft_version(mc, MC_DIR, callback=callback)
            expected = ldr.install(mc, MC_DIR, loader_version=lv, callback=callback)
        return expected

    # ----- granie -----

    def _ensure_optifine(self, profile, mc, callback):
        """Instaluje Minecrafta z launchera, a potem uruchamia instalator OptiFine (klika go gracz)."""
        installed = {v["id"] for v in mll.utils.get_installed_versions(MC_DIR)}
        if mc not in installed:
            self._status(f"Instalacja Minecraft {mc}...")
            mll.install.install_minecraft_version(mc, MC_DIR, callback=callback)
        launch_id = self._find_launch_id(mc, "optifine")
        if launch_id is None:
            jar = profile.get("optifine_jar") or ""
            if not os.path.isfile(jar):
                raise RuntimeError("Wybierz instalator OptiFine (.jar) w ustawieniach profilu.")
            if not os.path.exists(os.path.join(MC_DIR, "launcher_profiles.json")):
                save_json(os.path.join(MC_DIR, "launcher_profiles.json"), {"profiles": {}})
            java = load_settings().get("java_path") or bundled_java() or "java"
            self._status(f"Instalator OptiFine: w oknie wybierz folder {MC_DIR} i kliknij Install")
            subprocess.run([java, "-jar", jar], cwd=MC_DIR)
            launch_id = self._find_launch_id(mc, "optifine")
            if launch_id is None:
                raise RuntimeError("OptiFine nie został zainstalowany. Uruchom profil ponownie i kliknij Install w instalatorze.")
        return launch_id

    def play_profile(self, pid):
        if self.account is None and not self.offline_name:
            self._error("Zaloguj się albo wybierz grę bez konta.")
            return False
        if self._game_proc is not None and self._game_proc.poll() is None:
            self._error("Gra już działa.")
            return False
        profile = next((p for p in load_profiles() if p["id"] == pid), None)
        if profile is None:
            self._error("Nie znaleziono profilu.")
            return False
        threading.Thread(target=self._install_and_launch, args=(profile,), daemon=True).start()
        return True

    def _find_launch_id(self, mc_version, loader):
        ids = [v["id"] for v in mll.utils.get_installed_versions(MC_DIR)]
        if loader == "vanilla":
            return mc_version if mc_version in ids else None
        if loader == "fabric":
            return next((i for i in ids if i.startswith("fabric-loader-")
                         and i.endswith("-" + mc_version)), None)
        if loader == "forge":
            return next((i for i in ids if i.startswith(mc_version + "-forge")), None)
        if loader == "optifine":
            return next((i for i in ids if i.startswith(mc_version + "-OptiFine")), None)
        return None

    def _install_and_launch(self, profile):
        try:
            settings = load_settings()
            mc = profile["mc_version"]
            loader = profile["loader"]

            state = {"max": 100}
            callback = {
                "setStatus": lambda t: self._status(t),
                "setMax": lambda m: state.__setitem__("max", m or 100),
                "setProgress": lambda v: self._progress(int(v * 100 / state["max"])),
            }

            if loader == "optifine":
                launch_id = self._ensure_optifine(profile, mc, callback)
            elif loader == "neoforge":
                launch_id = self._ensure_neoforge(profile, mc, callback)
            else:
                launch_id = self._find_launch_id(mc, loader)
            if launch_id is None:
                self._status(f"Instalacja {mc} ({LOADER_NAMES[loader]})...")
                mll.install.install_minecraft_version(mc, MC_DIR, callback=callback)
                if loader == "fabric":
                    mll.fabric.install_fabric(mc, MC_DIR, callback=callback)
                elif loader == "forge":
                    forge_version = mll.forge.find_forge_version(mc)
                    if not forge_version:
                        raise RuntimeError(f"Brak Forge dla wersji {mc}")
                    mll.forge.install_forge_version(forge_version, MC_DIR, callback=callback)
                launch_id = self._find_launch_id(mc, loader)
                if launch_id is None:
                    raise RuntimeError("Nie udało się znaleźć zainstalowanej wersji")

            if self.account is not None:
                options = {
                    "username": self.account["name"],
                    "uuid": self.account["id"],
                    "token": self.account["access_token"],
                }
            else:
                options = {
                    "username": self.offline_name,
                    "uuid": uuid.uuid3(uuid.NAMESPACE_OID, self.offline_name).hex,
                    "token": "",
                }

            ram = settings["ram_mb"]
            jvm = [f"-Xmx{ram}M", f"-Xms{min(ram, 1024)}M"]
            if settings["jvm_args"]:
                jvm += shlex.split(settings["jvm_args"])
            options["jvmArguments"] = jvm
            options["gameDirectory"] = profile["game_dir"]
            options["customResolution"] = True
            options["resolutionWidth"] = str(settings["game_width"])
            options["resolutionHeight"] = str(settings["game_height"])
            java = settings["java_path"] or bundled_java()
            if java:
                options["executablePath"] = java
            if profile.get("server"):
                options["quickPlayMultiplayer"] = profile["server"]
            elif profile.get("world"):
                options["quickPlaySingleplayer"] = profile["world"]

            command = mll.command.get_minecraft_command(launch_id, MC_DIR, options)
            if settings["game_fullscreen"]:
                command.append("--fullscreen")

            self.log_buffer.clear()
            proc = subprocess.Popen(
                command, cwd=profile["game_dir"], stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1,
                encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self._game_proc = proc
            log.info("Uruchomiono profil %s (%s)", profile["name"], launch_id)

            self._js(f"onGameStarted({json.dumps(profile['id'])})")
            self._status(f"Gra uruchomiona: {profile['name']}")
            if settings["close_on_play"]:
                self.quit()
                return

            started = time.time()
            self._read_output(proc)
            proc.wait()
            self._add_playtime(profile["id"], int(time.time() - started))
            self._js(f"onGameExited({proc.returncode})")
        except Exception as e:
            log.exception("Start gry")
            self._error(f"Błąd: {e}")
            self._js("onGameExited(-1)")

    def _read_output(self, proc):
        """Czyta logi gry i wysyła je do konsoli partiami (żeby nie zalać interfejsu)."""
        batch, last = [], time.time()
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            self.log_buffer.append(line)
            batch.append(line)
            if len(batch) >= 30 or time.time() - last > 0.3:
                self._js(f"appendLogs({json.dumps(batch)})")
                batch, last = [], time.time()
        if batch:
            self._js(f"appendLogs({json.dumps(batch)})")

    # ----- okno -----

    def quit(self):
        if self._window is not None:
            self._window.destroy()

    def minimize(self):
        if self._window is not None:
            self._window.minimize()


def main():
    os.makedirs(MC_DIR, exist_ok=True)
    os.makedirs(INSTANCES_DIR, exist_ok=True)
    api = Api()
    window = webview.create_window(
        "ExoLauncher",
        resource_path("index.html"),
        js_api=api,
        width=1100,
        height=700,
        frameless=False,
        background_color="#000000",
        min_size=(900, 600),
    )
    api._window = window
    if load_settings()["launcher_fullscreen"]:
        api.launcher_fs = True
        window.toggle_fullscreen()
    webview.start(_watchdog, api)


if __name__ == "__main__":
    main()
