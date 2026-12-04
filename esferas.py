#!/usr/bin/env python3
"""Esferas en vivo para la mini pantalla redonda.

Lo arranca el servicio del plugin (Esferas.qml). Dibuja con Pillow cinco
esferas de 480×480 en ~/.cache/corico.minipantalla/esferas/:

    reloj      la hora, con el uso de CPU y GPU en dos anillos
    sistema    CPU, RAM y GPU, con sus temperaturas
    claude     tus límites del plan de Claude (necesita Claudito)
    claudito   Claudito con el sombrero de lo que hace Claude Code
    musica     la portada de lo que suena (MPRIS) y su avance en el borde

Al empezar dibuja todas una vez, para que el panel pueda elegirlas como un
archivo más. Después solo redibuja la que está en la pantalla, y solo cuando
cambia algo visible; el servicio de minipantalla ve el archivo nuevo y lo
transmite. Con "lo que suena encima" activado, al sonar música pone la esfera
de música y al parar vuelve a tu imagen.

    esferas.py                        el servicio
    esferas.py set musicOverlay on|off
"""
import sys

sys.dont_write_bytecode = True   # archivos nuevos en la carpeta del plugin recargan la shell

import configparser  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402

from PIL import Image, ImageDraw, ImageFont, ImageOps  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
OUT_DIR = os.path.join(HOME, ".cache", "corico.minipantalla", "esferas")
STATE_DIR = os.path.join(HOME, ".local", "state", "corico.minipantalla")
STATE_FILE = os.path.join(STATE_DIR, "esferas.json")
LCD_SETTINGS = os.path.join(HOME, ".config", "AppotechLCD", "settings.ini")
TOOL = os.path.join(HOME, ".local", "bin", "minipantalla")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
CLAUDITO_VIEW = os.path.join(RUNTIME, "claudito", "view.json")
STATUSLINE = os.path.join(RUNTIME, "claudito", "statusline.json")

FACES = ("reloj", "sistema", "claude", "claudito", "musica")
SIZE = 480
TICK = 1.0
MUSIC_EVERY = 2.0      # con la esfera de música en pantalla (la barra avanza)
MUSIC_SAFETY = 60.0    # sin ella, solo por si se perdió alguna señal
MUSIC_GONE_SECONDS = 6     # tanto sin sonar y la esfera de música deja la pantalla
ART_MAX_BYTES = 3 * 1024 * 1024
ART_TIMEOUT = 5

BG = (20, 20, 26)
RING_BG = (44, 43, 51)
TEXT = (244, 241, 230)
DIM = (170, 166, 154)
BLUE = (95, 179, 240)
CORAL = (238, 126, 85)
GREEN = (62, 155, 110)
AMBER = (242, 179, 61)
RED = (230, 80, 70)

MODE_COLORS = {
    "build": (242, 179, 61), "terminal": (92, 90, 82), "search": (46, 95, 168),
    "explore": (62, 155, 110), "lead": (31, 58, 104), "plan": (126, 87, 194),
    "create": (212, 93, 140), "work": (138, 133, 119), "thinking": (238, 126, 85),
    "waiting": (238, 126, 85), "done": (242, 179, 61),
}


# ---------- Textos ----------

def language():
    try:
        with open(os.path.join(HOME, ".config", "omarchy", "language"), encoding="utf-8") as f:
            code = f.read().strip()
    except OSError:
        return "en"
    return code if code.replace("-", "").isalpha() and 2 <= len(code) <= 6 else "en"


def catalog():
    """Los textos del plugin en el idioma de Omarchy, con el inglés debajo."""
    out = {}
    lang = language()
    for name in ("en", lang.split("-")[0], lang):
        try:
            with open(os.path.join(HERE, "i18n", name + ".json"), encoding="utf-8") as f:
                out.update({k: v for k, v in json.load(f).items() if isinstance(v, str)})
        except (OSError, ValueError):
            pass
    return out


# ---------- Dibujo ----------

def font_path(bold):
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}",
                              "JetBrainsMono Nerd Font:bold" if bold else "JetBrainsMono Nerd Font"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        return out if os.path.isfile(out) else None
    except (OSError, subprocess.SubprocessError):
        return None


class Fonts:
    def __init__(self):
        self.paths = {True: font_path(True), False: font_path(False)}
        self.cache = {}

    def get(self, size, bold=False):
        key = (size, bold)
        if key not in self.cache:
            path = self.paths[bold]
            self.cache[key] = ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
        return self.cache[key]


def canvas(bg=BG):
    img = Image.new("RGB", (SIZE, SIZE), bg)
    return img, ImageDraw.Draw(img)


def ring(d, radius, width, fraction, color):
    c = SIZE / 2
    box = (c - radius, c - radius, c + radius, c + radius)
    d.arc(box, 0, 360, fill=RING_BG, width=width)
    fraction = max(0.0, min(1.0, fraction))
    if fraction > 0:
        d.arc(box, -90, -90 + 360 * fraction, fill=color, width=width)


def centered(d, y, text, font, fill=TEXT):
    w = d.textlength(text, font=font)
    d.text(((SIZE - w) / 2, y), text, font=font, fill=fill)


def clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def pct(v):
    return "–" if v is None else "%d %%" % round(v)


# ---------- Datos ----------

class Stats:
    """CPU, RAM, GPU y temperaturas, leídos sin abrir nada pesado."""

    def __init__(self):
        self.prev = None
        self.cpu = None
        self.gpu = None
        self.gpu_temp = None
        self.nvidia = None

    def update(self, want_gpu):
        try:
            with open("/proc/stat") as f:
                fields = [int(x) for x in f.readline().split()[1:]]
            idle, total = fields[3] + fields[4], sum(fields)
            if self.prev:
                dt = total - self.prev[1]
                self.cpu = 100.0 * (1 - (idle - self.prev[0]) / dt) if dt > 0 else self.cpu
            self.prev = (idle, total)
        except (OSError, ValueError, IndexError):
            pass
        if want_gpu:
            self.read_gpu()
        elif self.nvidia:
            self.nvidia.terminate()
            self.nvidia = None

    def read_gpu(self):
        for path in sorted(os.listdir("/sys/class/drm")) if os.path.isdir("/sys/class/drm") else []:
            busy = os.path.join("/sys/class/drm", path, "device", "gpu_busy_percent")
            try:
                with open(busy) as f:
                    self.gpu = float(f.read())
                return
            except (OSError, ValueError):
                continue
        if self.nvidia is None and os.access("/usr/bin/nvidia-smi", os.X_OK):
            try:   # un solo proceso que informa cada 2 s, en vez de uno por lectura
                self.nvidia = subprocess.Popen(
                    ["/usr/bin/nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu",
                     "--format=csv,noheader,nounits", "-l", "2"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                threading.Thread(target=self.read_nvidia, args=(self.nvidia,), daemon=True).start()
            except OSError:
                self.nvidia = False

    def read_nvidia(self, proc):
        for line in proc.stdout:
            try:
                util, temp = (float(x) for x in line.split(",")[:2])
                self.gpu, self.gpu_temp = util, temp
            except ValueError:
                continue

    @staticmethod
    def ram():
        try:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":")
                    info[k] = int(v.split()[0])
            return 100.0 * (1 - info["MemAvailable"] / info["MemTotal"])
        except (OSError, ValueError, KeyError, ZeroDivisionError):
            return None

    @staticmethod
    def cpu_temp():
        for h in sorted(os.listdir("/sys/class/hwmon")) if os.path.isdir("/sys/class/hwmon") else []:
            base = os.path.join("/sys/class/hwmon", h)
            try:
                with open(os.path.join(base, "name")) as f:
                    if f.read().strip() not in ("k10temp", "coretemp", "zenpower"):
                        continue
                with open(os.path.join(base, "temp1_input")) as f:
                    return int(f.read()) / 1000
            except (OSError, ValueError):
                continue
        return None


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def claude_limits(now):
    data = read_json(STATUSLINE) or {}
    out = {}
    for key in ("five_hour", "seven_day"):
        lim = (data.get("rate_limits") or {}).get(key) or {}
        p, resets = lim.get("used_percentage"), lim.get("resets_at")
        if isinstance(resets, (int, float)) and resets < now:
            p, resets = 0, None
        out[key] = (p if isinstance(p, (int, float)) else None, resets if isinstance(resets, (int, float)) else None)
    return out


class Music:
    """Lo que suena, por MPRIS (sesión de D-Bus)."""

    def __init__(self):
        self.bus = None
        self.art_url, self.art = None, None
        self.changed = threading.Event()
        self.changed.set()
        self.listening = self.listen()

    def listen(self):
        """Escucha en otro hilo los avisos de los reproductores (empieza,
        pausa, cambia de canción, se cierra), para no preguntar a ciegas.
        False si no se puede: entonces se pregunta como antes."""
        try:
            import dbus
            from dbus.mainloop.glib import DBusGMainLoop
            from gi.repository import GLib
            # Guardada en el objeto: si fuera local, se cerraría al salir de aquí.
            self.signal_bus = bus = dbus.SessionBus(private=True, mainloop=DBusGMainLoop())
            bus.add_signal_receiver(lambda *a, **k: self.changed.set(), signal_name="PropertiesChanged",
                                    dbus_interface="org.freedesktop.DBus.Properties",
                                    path="/org/mpris/MediaPlayer2")
            bus.add_signal_receiver(lambda name, *_: str(name).startswith("org.mpris.MediaPlayer2.")
                                    and self.changed.set(), signal_name="NameOwnerChanged",
                                    dbus_interface="org.freedesktop.DBus")
            threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
            return True
        except Exception:   # noqa: BLE001 - sin GLib o sin D-Bus
            return False

    def due(self, now, last, on_screen):
        """Si toca volver a preguntar qué suena."""
        if on_screen:
            return now - last >= MUSIC_EVERY
        if not self.listening:
            return now - last >= MUSIC_EVERY
        return self.changed.is_set() or now - last >= MUSIC_SAFETY

    def now_playing(self):
        """{title, artist, art, position, length} del reproductor que suena, o None."""
        self.changed.clear()
        try:
            import dbus
            if self.bus is None:
                self.bus = dbus.SessionBus()
            for name in self.bus.list_names():
                if not str(name).startswith("org.mpris.MediaPlayer2."):
                    continue
                obj = self.bus.get_object(name, "/org/mpris/MediaPlayer2")
                props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
                p = "org.mpris.MediaPlayer2.Player"
                if str(props.Get(p, "PlaybackStatus")) != "Playing":
                    continue
                meta = props.Get(p, "Metadata")
                try:
                    position = int(props.Get(p, "Position")) / 1e6
                except Exception:   # noqa: BLE001 - no todos lo dan
                    position = None
                length = int(meta.get("mpris:length", 0)) / 1e6 or None
                artists = meta.get("xesam:artist") or []
                return {"title": clip(meta.get("xesam:title", ""), 40),
                        "artist": clip(", ".join(str(a) for a in artists), 40),
                        "art": str(meta.get("mpris:artUrl", "")),
                        "position": position, "length": length}
        except Exception:   # noqa: BLE001 - D-Bus caído, reproductor que se cierra a medias
            self.bus = None
        return None

    def artwork(self, url):
        """La portada como imagen, o None. Solo file:// y https://, con tope de tamaño."""
        if url == self.art_url:
            return self.art
        img = None
        try:
            if url.startswith("file://"):
                path = urllib.request.url2pathname(url[7:])
                if os.path.getsize(path) <= ART_MAX_BYTES:
                    img = Image.open(path)
                    img.load()
            elif url.startswith("https://"):
                with urllib.request.urlopen(url, timeout=ART_TIMEOUT) as r:
                    if r.headers.get_content_type().startswith("image/"):
                        data = r.read(ART_MAX_BYTES + 1)
                        if len(data) <= ART_MAX_BYTES:
                            img = Image.open(io.BytesIO(data))
                            img.load()
        except Exception:   # noqa: BLE001 - portada rota o inaccesible: se dibuja un disco
            img = None
        self.art_url, self.art = url, img.convert("RGB") if img else None
        return self.art


# ---------- Esferas ----------

def face_clock(fonts, t, stats, now):
    img, d = canvas()
    ring(d, 214, 16, (stats.cpu or 0) / 100, BLUE)
    ring(d, 188, 16, (stats.gpu or 0) / 100, CORAL)
    lt = time.localtime(now)
    centered(d, 150, time.strftime("%H:%M", lt), fonts.get(110, True))
    centered(d, 282, time.strftime("%d/%m", lt), fonts.get(28), DIM)
    centered(d, 322, "CPU %s · GPU %s" % (pct(stats.cpu), pct(stats.gpu)), fonts.get(22), DIM)
    key = ("reloj", time.strftime("%H:%M %d", lt), round((stats.cpu or 0) / 3), round((stats.gpu or 0) / 3))
    return key, img


def face_system(fonts, t, stats, now):
    img, d = canvas()
    ram = stats.ram()
    temp = stats.cpu_temp()
    ring(d, 214, 18, (stats.cpu or 0) / 100, BLUE)
    ring(d, 186, 18, (ram or 0) / 100, GREEN)
    ring(d, 158, 18, (stats.gpu or 0) / 100, CORAL)
    rows = [(BLUE, "CPU", pct(stats.cpu), "" if temp is None else "%d°" % temp),
            (GREEN, "RAM", pct(ram), ""),
            (CORAL, "GPU", pct(stats.gpu), "" if stats.gpu_temp is None else "%d°" % stats.gpu_temp)]
    y = 168
    for color, label, value, extra in rows:
        d.rectangle((150, y + 12, 166, y + 28), fill=color)
        d.text((178, y), label, font=fonts.get(30, True), fill=TEXT)
        d.text((252, y + 4), value + ("  " + extra if extra else ""), font=fonts.get(24), fill=DIM)
        y += 50
    key = ("sistema", round((stats.cpu or 0) / 3), round((ram or 0) / 3), round((stats.gpu or 0) / 3),
           round(temp or 0), round(stats.gpu_temp or 0))
    return key, img


def face_claude(fonts, t, stats, now):
    img, d = canvas()
    limits = claude_limits(now)
    five, five_reset = limits["five_hour"]
    week, _ = limits["seven_day"]
    ring(d, 214, 20, (five or 0) / 100, RED if (five or 0) >= 80 else CORAL)
    ring(d, 184, 12, (week or 0) / 100, BLUE)
    centered(d, 120, "Claude", fonts.get(28), DIM)
    centered(d, 160, pct(five), fonts.get(96, True), RED if (five or 0) >= 80 else TEXT)
    centered(d, 278, t.get("face.fiveHour", "5 h"), fonts.get(24), DIM)
    if five_reset:
        centered(d, 316, t.get("face.resets", "resets %1").replace("%1", time.strftime("%H:%M", time.localtime(five_reset))),
                 fonts.get(22), DIM)
    centered(d, 352, t.get("face.week", "week %1").replace("%1", pct(week)), fonts.get(22), BLUE)
    if five is None:
        centered(d, 230, t.get("face.noClaude", "no data"), fonts.get(20), DIM)
    return ("claude", five, week, five_reset), img


def draw_claudito(d, cx, top, scale, hat_color, eyes=True):
    """Claudito de bloques: sombrero, cuerpo, ojos y patas."""
    s = scale
    body = (cx - 20 * s, top + 8 * s, cx + 20 * s, top + 38 * s)
    if hat_color:
        d.rectangle((cx - 14 * s, top, cx + 14 * s, top + 8 * s), fill=hat_color)
        d.rectangle((cx - 18 * s, top + 6 * s, cx + 18 * s, top + 9 * s), fill=hat_color)
    d.rectangle(body, fill=CORAL)
    d.rectangle((cx - 24 * s, top + 20 * s, cx - 20 * s, top + 26 * s), fill=CORAL)
    d.rectangle((cx + 20 * s, top + 20 * s, cx + 24 * s, top + 26 * s), fill=CORAL)
    if eyes:
        d.rectangle((cx - 11 * s, top + 17 * s, cx - 6 * s, top + 23 * s), fill=BG)
        d.rectangle((cx + 6 * s, top + 17 * s, cx + 11 * s, top + 23 * s), fill=BG)
    else:   # dormido
        d.rectangle((cx - 12 * s, top + 21 * s, cx - 5 * s, top + 23 * s), fill=BG)
        d.rectangle((cx + 5 * s, top + 21 * s, cx + 12 * s, top + 23 * s), fill=BG)
    for x in (-15, -6, 3, 12):
        d.rectangle((cx + x * s, top + 38 * s, cx + (x + 3) * s, top + 44 * s), fill=CORAL)


def face_claudito(fonts, t, stats, now):
    img, d = canvas((30, 42, 58))
    view = read_json(CLAUDITO_VIEW) or {}
    mode = view.get("mode") if isinstance(view.get("mode"), str) else "sleep"
    project = clip(view.get("project"), 24)
    hat = MODE_COLORS.get(mode)
    blink = mode not in ("sleep",) and int(now) % 6 == 0
    draw_claudito(d, SIZE // 2, 120, 4, hat, eyes=mode != "sleep" and not blink)
    if mode == "waiting":
        d.rectangle((318, 96, 350, 140), fill=CORAL)
        centered_x = 334 - d.textlength("!", font=fonts.get(36, True)) / 2
        d.text((centered_x, 98), "!", font=fonts.get(36, True), fill=BG)
    label = t.get("face.mode." + mode) or t.get("face.mode.sleep", "Zzz…")
    centered(d, 316, clip(label, 22), fonts.get(30, True))
    if project and mode not in ("sleep",):
        centered(d, 358, project, fonts.get(22), DIM)
    return ("claudito", mode, project, blink), img


def face_music(fonts, t, stats, now, playing, art):
    if not playing:
        img, d = canvas()
        d.ellipse((150, 120, 330, 300), outline=DIM, width=6)
        d.ellipse((222, 192, 258, 228), fill=DIM)
        centered(d, 330, t.get("face.nothing", "Nothing playing"), fonts.get(26), DIM)
        return ("musica", None), img
    if art is not None:
        img = ImageOps.fit(art, (SIZE, SIZE), Image.LANCZOS)
    else:
        img, _ = canvas((60, 40, 90))
    d = ImageDraw.Draw(img, "RGBA")
    if art is None:
        d.ellipse((160, 110, 320, 270), outline=TEXT, width=6)
        d.ellipse((226, 176, 254, 204), fill=TEXT)
    progress = (playing["position"] / playing["length"]) if playing["position"] and playing["length"] else 0
    c, r = SIZE / 2, 230
    d.arc((c - r, c - r, c + r, c + r), 0, 360, fill=(255, 255, 255, 70), width=8)
    if progress > 0:
        d.arc((c - r, c - r, c + r, c + r), -90, -90 + 360 * min(1, progress), fill=(255, 255, 255, 255), width=8)
    title, artist = playing["title"], playing["artist"]
    tf, af = fonts.get(26, True), fonts.get(20)
    w = max(d.textlength(title, font=tf), d.textlength(artist, font=af)) + 32
    w = min(w, 360)
    d.rectangle(((SIZE - w) / 2, 316, (SIZE + w) / 2, 392), fill=(20, 20, 26, 190))
    centered(d, 324, clip(title, 24), tf)
    centered(d, 358, clip(artist, 30), af, (216, 212, 198))
    return ("musica", title, artist, playing["art"], round(progress * 60)), img


# ---------- Archivos ----------

def face_path(name):
    return os.path.join(OUT_DIR, name + ".png")


def save(img, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".esfera-", suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, "PNG", optimize=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def lcd_settings():
    cp = configparser.ConfigParser()
    cp.optionxform = str
    try:
        cp.read(LCD_SETTINGS, encoding="utf-8")
        return dict(cp["settings"]) if cp.has_section("settings") else {}
    except (OSError, configparser.Error):
        return {}


def active_face(settings):
    path = settings.get("ResPath", "")
    for name in FACES:
        if path == face_path(name):
            return name
    return None


def load_state():
    s = read_json(STATE_FILE)
    s = s if isinstance(s, dict) else {}
    return {"musicOverlay": s.get("musicOverlay") is True,
            "previous": s.get("previous") if isinstance(s.get("previous"), str) else ""}


def save_state(state):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".esferas-", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def put(path, fit):
    """Pide al CLI de minipantalla que transmita path."""
    if not os.access(TOOL, os.X_OK):
        return
    args = [TOOL, "poner", path]
    if fit in ("cover", "contain", "stretch"):
        args += ["--fit", fit]
    subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)


# ---------- Servicio ----------

def run():
    parent = os.getppid()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fonts, stats, music = Fonts(), Stats(), Music()
    t = catalog()
    keys = {}
    playing, music_at, silent_since = None, 0.0, None
    first, put_at = True, 0.0
    while os.getppid() == parent:
        now = time.time()
        settings = lcd_settings()
        active = active_face(settings)
        state = load_state()

        if state["musicOverlay"] or active == "musica" or first:
            if first or music.due(now, music_at, active == "musica"):
                playing, music_at = music.now_playing(), now
        if state["musicOverlay"]:
            if playing:
                silent_since = None
                if active != "musica":
                    state["previous"] = settings.get("ResPath", "")
                    save_state(state)
                    active = "musica"
                    keys.pop("musica", None)   # que esté al día antes de ponerla
            else:
                silent_since = silent_since or now
                if active == "musica" and state["previous"] and now - silent_since >= MUSIC_GONE_SECONDS:
                    put(state["previous"], settings.get("Fit"))
                    state["previous"] = ""
                    save_state(state)
                    active = active_face(lcd_settings())

        stats.update(active in ("reloj", "sistema"))
        todo = FACES if first else ([active] if active else [])
        for name in todo:
            if name == "reloj":
                key, img = face_clock(fonts, t, stats, now)
            elif name == "sistema":
                key, img = face_system(fonts, t, stats, now)
            elif name == "claude":
                key, img = face_claude(fonts, t, stats, now)
            elif name == "claudito":
                key, img = face_claudito(fonts, t, stats, now)
            else:
                art = music.artwork(playing["art"]) if playing and playing["art"] else None
                key, img = face_music(fonts, t, stats, now, playing, art)
            if keys.get(name) != key:
                save(img, face_path(name))
                keys[name] = key
        if state["musicOverlay"] and playing and settings.get("ResPath") != face_path("musica") \
                and now - put_at >= 10:   # no insistir cada segundo si la pantalla no está
            put(face_path("musica"), "cover")
            put_at = now
        first = False
        time.sleep(TICK)


def main(argv):
    if not argv:
        run()
        return 0
    if argv[0] == "set" and len(argv) == 3 and argv[1] == "musicOverlay" and argv[2] in ("on", "off"):
        state = load_state()
        state["musicOverlay"] = argv[2] == "on"
        save_state(state)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        pass
