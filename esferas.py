#!/usr/bin/env python3
"""Live faces for the round mini screen.

Started by the plugin's service (Esferas.qml). Draws five 480×480 faces with
Pillow into ~/.cache/corico.minipantalla/esferas/:

    reloj      the time, with CPU and GPU use in two rings
    sistema    CPU, RAM and GPU, with their temperatures
    claude     your Claude plan limits (needs Claudito)
    claudito   Claudito wearing the hat of what Claude Code is doing
    musica     the cover of what's playing (MPRIS) and its progress round the edge

At the start it draws them all once, so the panel can pick them like any other
file. After that it redraws only the one on the screen, and only when something
visible changes; the minipantalla service sees the new file and sends it.
With "what's playing on top" on, music puts the music face up and, when it
stops, your picture comes back.

    esferas.py                        the service
    esferas.py set musicOverlay on|off
"""
import sys

sys.dont_write_bytecode = True   # new files in the plugin folder reload the shell

import configparser  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
OUT_DIR = os.path.join(HOME, ".cache", "corico.minipantalla", "esferas")
STATE_DIR = os.path.join(HOME, ".local", "state", "corico.minipantalla")
STATE_FILE = os.path.join(STATE_DIR, "esferas.json")
LCD_SETTINGS = os.path.join(HOME, ".config", "AppotechLCD", "settings.ini")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
SHOWING = os.path.join(RUNTIME, "minipantalla", "estado.json")   # written by the minipantalla service


def find_tool():
    """The CLI: the one its ./install.sh puts in ~/.local/bin, or the package's in /usr/bin."""
    local = os.path.join(HOME, ".local", "bin", "minipantalla")
    if os.access(local, os.X_OK):
        return local
    return shutil.which("minipantalla") or local


TOOL = find_tool()
CLAUDITO_VIEW = os.path.join(RUNTIME, "claudito", "view.json")
STATUSLINE = os.path.join(RUNTIME, "claudito", "statusline.json")

FACES = ("reloj", "sistema", "claude", "claudito", "musica")
SIZE = 480
TICK = 1.0
LIVE_EVERY = 3.0       # the system face's numbers move all the time: redraw it at most this often
MUSIC_EVERY = 2.0      # with the music face on the screen (its bar moves)
MUSIC_SAFETY = 60.0    # without it, only in case a signal was missed
MUSIC_GONE_SECONDS = 6     # this long silent and the music face leaves the screen
ART_MAX_BYTES = 3 * 1024 * 1024
ART_TIMEOUT = 5

# Colors: the Omarchy theme's (colors.toml), or these without a theme.
THEME_FILES = (os.path.join(HOME, ".local", "state", "omarchy", "current", "theme", "colors.toml"),
               os.path.join(HOME, ".config", "omarchy", "current", "theme", "colors.toml"))
DARK = {"bg": (20, 20, 26), "text": (244, 241, 230), "blue": (95, 179, 240), "coral": (238, 126, 85),
        "green": (62, 155, 110), "amber": (242, 179, 61), "red": (230, 80, 70)}
CLAUDE = (217, 119, 87)   # Claudito is this color whatever the theme

BG, RING_BG, TEXT, DIM = DARK["bg"], (44, 43, 51), DARK["text"], (170, 166, 154)
BLUE, CORAL, GREEN, AMBER, RED = DARK["blue"], DARK["coral"], DARK["green"], DARK["amber"], DARK["red"]


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def hex_rgb(value):
    v = str(value).strip().lstrip("#")
    if len(v) != 6:
        raise ValueError(value)
    return tuple(int(v[k:k + 2], 16) for k in (0, 2, 4))


def theme_file():
    return next((p for p in THEME_FILES if os.path.isfile(p)), None)


def theme_stamp():
    p = theme_file()
    try:
        return p, os.stat(p).st_mtime_ns if p else None
    except OSError:
        return None


def load_palette(path=None):
    """Takes the theme's colors (or the usual dark ones)."""
    global BG, RING_BG, TEXT, DIM, BLUE, CORAL, GREEN, AMBER, RED
    colors = {}
    path = path or theme_file()
    if path:
        try:
            import tomllib
            with open(path, "rb") as f:
                colors = tomllib.load(f)
        except (OSError, ValueError, ImportError):
            colors = {}

    def pick(key, fallback):
        try:
            return hex_rgb(colors[key])
        except (KeyError, ValueError):
            return fallback
    BG = pick("background", DARK["bg"])
    TEXT = pick("foreground", DARK["text"])
    DIM = mix(TEXT, BG, 0.42)
    RING_BG = mix(BG, TEXT, 0.13)
    BLUE = pick("blue", DARK["blue"])
    CORAL = pick("orange", pick("bright_red", DARK["coral"]))
    GREEN = pick("green", DARK["green"])
    AMBER = pick("yellow", DARK["amber"])
    RED = pick("red", DARK["red"])


MODE_COLORS = {
    "build": (242, 179, 61), "terminal": (92, 90, 82), "search": (46, 95, 168),
    "explore": (62, 155, 110), "lead": (31, 58, 104), "plan": (126, 87, 194),
    "create": (212, 93, 140), "work": (138, 133, 119), "thinking": (238, 126, 85),
    "waiting": (238, 126, 85), "done": (242, 179, 61),
}


# ---------- Text ----------

def language():
    try:
        with open(os.path.join(HOME, ".config", "omarchy", "language"), encoding="utf-8") as f:
            code = f.read().strip()
    except OSError:
        return "en"
    return code if code.replace("-", "").isalpha() and 2 <= len(code) <= 6 else "en"


def catalog():
    """The plugin's strings in Omarchy's language, with English underneath."""
    out = {}
    lang = language()
    for name in ("en", lang.split("-")[0], lang):
        try:
            with open(os.path.join(HERE, "i18n", name + ".json"), encoding="utf-8") as f:
                out.update({k: v for k, v in json.load(f).items() if isinstance(v, str)})
        except (OSError, ValueError):
            pass
    return out


# ---------- Drawing ----------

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
            self.cache[key] = ImageFont.truetype(path, size * K) if path else ImageFont.load_default(size * K)
        return self.cache[key]


K = 3                  # drawn at 3× and scaled down at the end: smooth edges
GAUGE = (135, 270)     # gauges start at the bottom left and leave the bottom free


def canvas(bg=None):
    img = Image.new("RGB", (SIZE * K, SIZE * K), bg or BG)
    return img, ImageDraw.Draw(img, "RGBA")


def finish(img):
    return img.resize((SIZE, SIZE), Image.LANCZOS)


def arc(d, r, width, start, sweep, color):
    """An arc with round ends. r is the radius of its center line (in 480 px)."""
    if sweep <= 0:
        return
    c, w = SIZE * K / 2, width * K
    outer = (r + width / 2) * K
    if sweep >= 360:
        d.ellipse((c - outer, c - outer, c + outer, c + outer), outline=color, width=round(w))
        return
    d.arc((c - outer, c - outer, c + outer, c + outer), start, start + sweep, fill=color, width=round(w))
    for a in (start, start + sweep):
        x, y = c + r * K * math.cos(math.radians(a)), c + r * K * math.sin(math.radians(a))
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=color)


def gauge(d, r, width, fraction, color, start=GAUGE[0], sweep=GAUGE[1]):
    arc(d, r, width, start, sweep, RING_BG)
    fraction = max(0.0, min(1.0, fraction or 0))
    if fraction > 0:
        arc(d, r, width, start, max(1.0, sweep * fraction), color)


def ring(d, radius, width, fraction, color):
    """A full ring starting at the top (the music bar uses it)."""
    gauge(d, radius, width, fraction, color, -90, 360)


def text(d, x, y, value, font, fill=None, anchor="mm"):
    d.text((x * K, y * K), value, font=font, fill=fill or TEXT, anchor=anchor)


def centered(d, y, value, font, fill=None):
    text(d, SIZE / 2, y, value, font, fill)


def dot_label(d, x, y, color, label, value, fonts):
    """● CPU 34 %, centrado en x."""
    lf, vf = fonts.get(19, True), fonts.get(19)
    gap = 8 * K
    lw, vw = d.textlength(label, font=lf), d.textlength(value, font=vf)
    total = 12 * K + gap + lw + 6 * K + vw
    x0 = x * K - total / 2
    r = 6 * K
    d.ellipse((x0, y * K - r, x0 + 2 * r, y * K + r), fill=color)
    d.text((x0 + 2 * r + gap, y * K), label, font=lf, fill=TEXT, anchor="lm")
    d.text((x0 + 2 * r + gap + lw + 6 * K, y * K), value, font=vf, fill=DIM, anchor="lm")


def clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def pct(v):
    return "–" if v is None else "%d%%" % round(v)


def mmss(seconds):
    seconds = max(0, int(seconds or 0))
    return "%d:%02d" % (seconds // 60, seconds % 60)


def long_date(t, lt):
    """'Thursday' and 'December 4' (or 'jueves' and '4 de diciembre'), with the catalog's names."""
    days = (t.get("face.days") or "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday,Sunday").split(",")
    months = (t.get("face.months") or "January,February,March,April,May,June,July,August,September,"
              "October,November,December").split(",")
    day = days[lt.tm_wday] if len(days) == 7 else time.strftime("%A", lt)
    month = months[lt.tm_mon - 1] if len(months) == 12 else time.strftime("%B", lt)
    return day, (t.get("face.date") or "%2 %1").replace("%1", str(lt.tm_mday)).replace("%2", month)


# ---------- Data ----------

class Stats:
    """CPU, RAM, GPU and temperatures, read without starting anything heavy."""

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
            try:   # one process reporting every 2 s, instead of one per reading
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
    """What's playing, over MPRIS (the D-Bus session bus)."""

    def __init__(self):
        self.bus = None
        self.art_url, self.art = None, None
        self.changed = threading.Event()
        self.changed.set()
        self.listening = self.listen()

    def listen(self):
        """Listens on another thread to the players' signals (start, pause,
        track change, close), so as not to ask blindly. False if it can't:
        then it asks as before."""
        try:
            import dbus
            from dbus.mainloop.glib import DBusGMainLoop
            from gi.repository import GLib
            # Kept on the object: a local one would close on leaving here.
            self.signal_bus = bus = dbus.SessionBus(private=True, mainloop=DBusGMainLoop())
            bus.add_signal_receiver(lambda *a, **k: self.changed.set(), signal_name="PropertiesChanged",
                                    dbus_interface="org.freedesktop.DBus.Properties",
                                    path="/org/mpris/MediaPlayer2")
            bus.add_signal_receiver(lambda name, *_: str(name).startswith("org.mpris.MediaPlayer2.")
                                    and self.changed.set(), signal_name="NameOwnerChanged",
                                    dbus_interface="org.freedesktop.DBus")
            threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
            return True
        except Exception:   # noqa: BLE001 - no GLib or no D-Bus
            return False

    def due(self, now, last, on_screen):
        """Whether it's time to ask again what's playing."""
        if on_screen:
            return now - last >= MUSIC_EVERY
        if not self.listening:
            return now - last >= MUSIC_EVERY
        return self.changed.is_set() or now - last >= MUSIC_SAFETY

    def now_playing(self):
        """{title, artist, art, position, length} of the player that's playing, or None."""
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
                except Exception:   # noqa: BLE001 - not every player gives it
                    position = None
                length = int(meta.get("mpris:length", 0)) / 1e6 or None
                artists = meta.get("xesam:artist") or []
                return {"title": clip(meta.get("xesam:title", ""), 40),
                        "artist": clip(", ".join(str(a) for a in artists), 40),
                        "art": str(meta.get("mpris:artUrl", "")),
                        "position": position, "length": length}
        except Exception:   # noqa: BLE001 - D-Bus gone, a player closing halfway
            self.bus = None
        return None

    def artwork(self, url):
        """The cover as an image, or None. Only file:// and https://, with a size cap."""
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
        except Exception:   # noqa: BLE001 - broken or unreachable cover: a disc is drawn
            img = None
        self.art_url, self.art = url, img.convert("RGB") if img else None
        return self.art


# ---------- Faces ----------

def face_clock(fonts, t, stats, now, known=None):
    """Clock face: minute marks (those already past this hour in color), the
    time in large type, the day and date, and CPU and GPU below."""
    lt = time.localtime(now)
    key = ("reloj", time.strftime("%H:%M %d", lt), round((stats.cpu or 0) / 3), round((stats.gpu or 0) / 3))
    if key == known:
        return key, None
    img, d = canvas()
    c = SIZE * K / 2
    for i in range(60):
        hour = i % 5 == 0
        a = math.radians(i * 6 - 90)
        r1, r2 = 226, 226 - (16 if hour else 7)
        color = BLUE if i <= lt.tm_min and i else (TEXT if hour else RING_BG)
        if i == 0:
            color = BLUE if lt.tm_min == 0 else TEXT
        w = (5 if hour else 3) * K
        d.line((c + r1 * K * math.cos(a), c + r1 * K * math.sin(a), c + r2 * K * math.cos(a),
                c + r2 * K * math.sin(a)), fill=color, width=w)
    day, date = long_date(t, lt)
    centered(d, 148, day, fonts.get(26), DIM)
    centered(d, 232, time.strftime("%H:%M", lt), fonts.get(106, True))
    centered(d, 314, date, fonts.get(26))
    dot_label(d, 180, 372, BLUE, "CPU", pct(stats.cpu), fonts)
    dot_label(d, 300, 372, CORAL, "GPU", pct(stats.gpu), fonts)
    return key, finish(img)


def face_system(fonts, t, stats, now, known=None):
    """Three gauges (CPU, RAM, GPU), the CPU temperature in the middle and the
    legend in the gap at the bottom."""
    ram = stats.ram()
    temp = stats.cpu_temp()
    key = ("sistema", round((stats.cpu or 0) / 3), round((ram or 0) / 3), round((stats.gpu or 0) / 3),
           round(temp or 0), round(stats.gpu_temp or 0))
    if key == known:
        return key, None
    img, d = canvas()
    gauge(d, 212, 18, (stats.cpu or 0) / 100, BLUE)
    gauge(d, 186, 18, (ram or 0) / 100, GREEN)
    gauge(d, 160, 18, (stats.gpu or 0) / 100, CORAL)
    hot = temp is not None and temp >= 85
    centered(d, 168, "CPU", fonts.get(22, True), DIM)
    centered(d, 228, "–" if temp is None else "%d°" % temp, fonts.get(84, True), RED if hot else TEXT)
    if stats.gpu_temp is not None:
        centered(d, 292, "GPU %d°" % stats.gpu_temp, fonts.get(22), DIM)
    dot_label(d, 172, 410, BLUE, "CPU", pct(stats.cpu), fonts)
    dot_label(d, 308, 410, GREEN, "RAM", pct(ram), fonts)
    dot_label(d, 240, 442, CORAL, "GPU", pct(stats.gpu), fonts)
    return key, finish(img)


def face_claude(fonts, t, stats, now, known=None):
    limits = claude_limits(now)
    five, five_reset = limits["five_hour"]
    week, _ = limits["seven_day"]
    key = ("claude", five, week, five_reset)
    if key == known:
        return key, None
    img, d = canvas()
    alarm = (five or 0) >= 80
    gauge(d, 208, 24, (five or 0) / 100, RED if alarm else CLAUDE)
    gauge(d, 178, 10, (week or 0) / 100, BLUE)
    centered(d, 150, "Claude", fonts.get(26, True), CLAUDE)
    centered(d, 230, pct(five), fonts.get(100, True), RED if alarm else TEXT)
    centered(d, 300, t.get("face.fiveHour", "5-hour window"), fonts.get(22), DIM)
    if five is None:
        centered(d, 336, t.get("face.noClaude", "no data"), fonts.get(19), DIM)
    elif five_reset:
        centered(d, 336, t.get("face.resets", "resets %1").replace(
            "%1", time.strftime("%H:%M", time.localtime(five_reset))), fonts.get(20), DIM)
    dot_label(d, 240, 412, BLUE, t.get("face.weekLabel", "Week"), pct(week), fonts)
    return key, finish(img)


def draw_claudito(d, cx, top, scale, hat_color, eyes=True):
    """Blocky Claudito: hat, body, eyes and legs."""
    s = scale
    body = (cx - 20 * s, top + 8 * s, cx + 20 * s, top + 38 * s)
    if hat_color:
        d.rectangle((cx - 14 * s, top, cx + 14 * s, top + 8 * s), fill=hat_color)
        d.rectangle((cx - 18 * s, top + 6 * s, cx + 18 * s, top + 9 * s), fill=hat_color)
    d.rectangle(body, fill=CLAUDE)
    d.rectangle((cx - 24 * s, top + 20 * s, cx - 20 * s, top + 26 * s), fill=CLAUDE)
    d.rectangle((cx + 20 * s, top + 20 * s, cx + 24 * s, top + 26 * s), fill=CLAUDE)
    eye = (20, 20, 26)
    if eyes:
        d.rectangle((cx - 11 * s, top + 17 * s, cx - 6 * s, top + 23 * s), fill=eye)
        d.rectangle((cx + 6 * s, top + 17 * s, cx + 11 * s, top + 23 * s), fill=eye)
    else:   # asleep
        d.rectangle((cx - 12 * s, top + 21 * s, cx - 5 * s, top + 23 * s), fill=eye)
        d.rectangle((cx + 5 * s, top + 21 * s, cx + 12 * s, top + 23 * s), fill=eye)
    for x in (-15, -6, 3, 12):
        d.rectangle((cx + x * s, top + 38 * s, cx + (x + 3) * s, top + 44 * s), fill=CLAUDE)


def face_claudito(fonts, t, stats, now, known=None):
    """Claudito wearing the hat of what Claude Code is doing, in a ring of its color."""
    view = read_json(CLAUDITO_VIEW) or {}
    mode = view.get("mode") if isinstance(view.get("mode"), str) else "sleep"
    project = clip(view.get("project"), 24)
    hat = MODE_COLORS.get(mode)
    asleep = mode == "sleep"
    blink = not asleep and int(now) % 6 == 0
    key = ("claudito", mode, project, blink)
    if key == known:
        return key, None
    img, d = canvas()
    arc(d, 226, 8, 0, 360, mix(hat, BG, 0.25) if hat else RING_BG)
    if not asleep:
        c = SIZE * K / 2
        glow = Image.new("L", img.size, 0)
        ImageDraw.Draw(glow).ellipse((c - 150 * K, c - 170 * K, c + 150 * K, c + 130 * K), fill=40)
        img.paste(Image.new("RGB", img.size, hat or CLAUDE), (0, 0),
                  glow.filter(ImageFilter.GaussianBlur(60 * K)))
        d = ImageDraw.Draw(img, "RGBA")
    draw_claudito(d, SIZE * K // 2, 112 * K, 4 * K, hat, eyes=not asleep and not blink)
    if mode == "waiting":
        f = fonts.get(36, True)
        d.rounded_rectangle((318 * K, 88 * K, 352 * K, 136 * K), radius=8 * K, fill=CLAUDE)
        d.text((335 * K, 112 * K), "!", font=f, fill=(20, 20, 26), anchor="mm")
    label = t.get("face.mode." + mode) or t.get("face.mode.sleep", "Zzz…")
    centered(d, 334, clip(label, 22), fonts.get(32, True), DIM if asleep else TEXT)
    if project and not asleep:
        centered(d, 374, project, fonts.get(22), DIM)
    return key, finish(img)


def rounded_cover(art, size, radius):
    cover = ImageOps.fit(art, (size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return cover, mask


def face_music(fonts, t, stats, now, playing, art, known=None):
    white, soft = (250, 248, 242), (214, 210, 200)
    if not playing:
        if known == ("musica", None):
            return known, None
        img, d = canvas()
        c = SIZE * K / 2
        y = 205 * K
        for r, fill in ((104, mix(BG, TEXT, 0.10)), (86, None), (70, None), (54, None)):
            box = (c - r * K, y - r * K, c + r * K, y + r * K)
            if fill:
                d.ellipse(box, fill=fill)
            else:
                d.ellipse(box, outline=RING_BG, width=2 * K)
        d.ellipse((c - 32 * K, y - 32 * K, c + 32 * K, y + 32 * K), fill=CORAL)
        d.ellipse((c - 6 * K, y - 6 * K, c + 6 * K, y + 6 * K), fill=BG)
        centered(d, 358, t.get("face.nothing", "Nothing playing"), fonts.get(26), DIM)
        return ("musica", None), finish(img)
    pos, length = playing.get("position"), playing.get("length")
    progress = (pos / length) if pos and length else 0
    key = ("musica", playing["title"], playing["artist"], playing["art"], round(progress * 120))
    if key == known:
        return key, None
    big = SIZE * K
    if art is not None:
        bg = ImageOps.fit(art, (120, 120), Image.LANCZOS).filter(ImageFilter.GaussianBlur(10))
        img = bg.resize((big, big), Image.BICUBIC)
    else:
        img = Image.new("RGB", (big, big), mix(BG, (20, 20, 26), 0.6))
    img = Image.blend(img, Image.new("RGB", img.size, (10, 10, 14)), 0.55)
    d = ImageDraw.Draw(img, "RGBA")
    size, top = 212, 78
    x0 = (SIZE - size) // 2
    shadow = Image.new("L", img.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle((x0 * K, (top + 8) * K, (x0 + size) * K, (top + size + 8) * K),
                                             radius=20 * K, fill=150)
    img.paste((0, 0, 0), (0, 0), shadow.resize((SIZE // 2, SIZE // 2)).filter(ImageFilter.GaussianBlur(7))
              .resize(img.size, Image.BICUBIC))
    d = ImageDraw.Draw(img, "RGBA")
    if art is not None:
        cover, mask = rounded_cover(art, size * K, 18 * K)
        img.paste(cover, (x0 * K, top * K), mask)
    else:
        d.rounded_rectangle((x0 * K, top * K, (x0 + size) * K, (top + size) * K), radius=18 * K, fill=CORAL)
        cx, cy = SIZE / 2 * K, (top + size / 2) * K
        d.ellipse((cx - 50 * K, cy - 50 * K, cx + 50 * K, cy + 50 * K), outline=white, width=5 * K)
        d.ellipse((cx - 12 * K, cy - 12 * K, cx + 12 * K, cy + 12 * K), fill=white)
    arc(d, 227, 6, 0, 360, (255, 255, 255, 50))
    if progress > 0:
        arc(d, 227, 6, -90, max(1.0, 360 * min(1, progress)), white)
    centered(d, 330, clip(playing["title"], 24), fonts.get(28, True), white)
    if playing["artist"]:
        centered(d, 366, clip(playing["artist"], 30), fonts.get(21), soft)
    if length:
        centered(d, 404, "%s / %s" % (mmss(pos), mmss(length)), fonts.get(18), (180, 176, 168))
    return key, finish(img)


# ---------- Files ----------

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


def face_of(path):
    for name in FACES:
        if path == face_path(name):
            return name
    return None


def showing_now():
    """What the service has on the screen now (it may come from a playlist), or None if it doesn't say."""
    e = read_json(SHOWING)
    return e.get("archivo") if isinstance(e, dict) and isinstance(e.get("archivo"), str) else None


def active_face(settings, showing=None):
    """The face on the screen. First what the service says; if it says nothing
    (an older version, or stopped), what's on top or what was picked."""
    if showing:
        return face_of(showing)
    return face_of(settings.get("Encima") or "") or face_of(settings.get("ResPath", ""))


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


def cli(*args):
    """Runs the minipantalla CLI. True if it went well."""
    if not os.access(TOOL, os.X_OK):
        return False
    try:
        return subprocess.run([TOOL, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def put(path, fit):
    """Asks the minipantalla CLI to send path."""
    args = ["poner", path]
    if fit in ("cover", "contain", "stretch"):
        args += ["--fit", fit]
    cli(*args)


# ---------- Service ----------

def run():
    parent = os.getppid()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fonts, stats, music = Fonts(), Stats(), Music()
    t = catalog()
    keys, drawn_at = {}, {}
    playing, music_at, silent_since = None, 0.0, None
    first, put_at, theme = True, 0.0, False
    music_face = face_path("musica")
    while os.getppid() == parent:
        now = time.time()
        redraw_all = first
        stamp = theme_stamp()
        if stamp != theme:                     # new theme: every face in its colors
            theme = stamp
            load_palette()
            keys.clear()
            redraw_all = True
        settings = lcd_settings()
        active = active_face(settings, showing_now())
        state = load_state()
        on_top = settings.get("Encima", "") == music_face

        if state["musicOverlay"] or active == "musica" or first:
            if first or music.due(now, music_at, active == "musica"):
                playing, music_at = music.now_playing(), now
        want_on_top = False
        if state["musicOverlay"]:
            if playing:
                silent_since = None
                if active != "musica":
                    active, want_on_top = "musica", True
                    keys.pop("musica", None)   # up to date before it goes up
            else:
                silent_since = silent_since or now
                if now - silent_since >= MUSIC_GONE_SECONDS:
                    if on_top:
                        cli("encima", "--quitar")
                    elif state["previous"] and settings.get("ResPath") == music_face:   # a CLI without `encima`
                        put(state["previous"], settings.get("Fit"))
                        state["previous"] = ""
                        save_state(state)
        elif on_top:                           # "what's playing" turned off with the music on top
            cli("encima", "--quitar")

        stats.update(active in ("reloj", "sistema"))
        todo = FACES if redraw_all else ([active] if active else [])
        for name in todo:
            if name == "sistema" and not redraw_all and now - drawn_at.get(name, 0) < LIVE_EVERY:
                continue
            # Each face works out its key first and is drawn only if it changed:
            # drawing it at K times the size and scaling down is what costs.
            known = keys.get(name)
            if name == "reloj":
                key, img = face_clock(fonts, t, stats, now, known)
            elif name == "sistema":
                key, img = face_system(fonts, t, stats, now, known)
            elif name == "claude":
                key, img = face_claude(fonts, t, stats, now, known)
            elif name == "claudito":
                key, img = face_claudito(fonts, t, stats, now, known)
            else:
                art = music.artwork(playing["art"]) if playing and playing["art"] else None
                key, img = face_music(fonts, t, stats, now, playing, art, known)
            if img is not None:
                save(img, face_path(name))
                keys[name] = key
                drawn_at[name] = now
        if want_on_top and now - put_at >= 10:     # don't retry every second
            if not cli("encima", music_face):      # an older CLI without `encima`: the old way
                state["previous"] = settings.get("ResPath", "")
                save_state(state)
                put(music_face, "cover")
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
