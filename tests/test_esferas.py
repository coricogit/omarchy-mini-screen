"""python3 -B -m unittest discover -s tests"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True   # a .pyc in the plugin folder reloads the shell
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import esferas as e  # noqa: E402


class Faces(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fonts, cls.stats, cls.t = e.Fonts(), e.Stats(), e.catalog()

    def test_every_face_draws(self):
        now = time.time()
        playing = {"title": "<b>Song</b>", "artist": "A", "art": "", "position": 10, "length": 100}
        for key, img in (e.face_clock(self.fonts, self.t, self.stats, now),
                         e.face_system(self.fonts, self.t, self.stats, now),
                         e.face_claude(self.fonts, self.t, self.stats, now),
                         e.face_claudito(self.fonts, self.t, self.stats, now),
                         e.face_music(self.fonts, self.t, self.stats, now, playing, None),
                         e.face_music(self.fonts, self.t, self.stats, now, None, None)):
            self.assertEqual(img.size, (e.SIZE, e.SIZE))
            self.assertIn(key[0], e.FACES)

    def test_key_changes_only_with_what_shows(self):
        now = 1_000_000.0
        a = e.face_clock(self.fonts, self.t, self.stats, now)[0]
        b = e.face_clock(self.fonts, self.t, self.stats, now + 1)[0]
        self.assertEqual(a, b)

    def test_unchanged_face_is_not_drawn_again(self):
        now = 1_000_000.0
        playing = {"title": "Song", "artist": "A", "art": "", "position": 10, "length": 100}
        faces = (lambda known: e.face_clock(self.fonts, self.t, self.stats, now, known),
                 lambda known: e.face_system(self.fonts, self.t, self.stats, now, known),
                 lambda known: e.face_claude(self.fonts, self.t, self.stats, now, known),
                 lambda known: e.face_claudito(self.fonts, self.t, self.stats, now, known),
                 lambda known: e.face_music(self.fonts, self.t, self.stats, now, playing, None, known),
                 lambda known: e.face_music(self.fonts, self.t, self.stats, now, None, None, known))
        for face in faces:
            key, img = face(None)
            self.assertIsNotNone(img)
            again, img = face(key)
            self.assertEqual(again, key)
            self.assertIsNone(img)

    def test_every_mode_has_a_caption(self):
        for lang in ("en", "es"):
            with open(os.path.join(e.HERE, "i18n", lang + ".json"), encoding="utf-8") as f:
                cat = json.load(f)
            for mode in list(e.MODE_COLORS) + ["sleep", "idle", "wake", "oops"]:
                self.assertIn("face.mode." + mode, cat, lang)


class Design(unittest.TestCase):
    def tearDown(self):
        e.load_palette("/nonexistent")

    def test_palette_from_theme(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('background = "#FFFCF0"\nforeground = "#100F0F"\nblue = "#205EA6"\n')
        try:
            e.load_palette(f.name)
            self.assertEqual(e.BG, (255, 252, 240))
            self.assertEqual(e.TEXT, (16, 15, 15))
            self.assertEqual(e.BLUE, (32, 94, 166))
            self.assertEqual(e.GREEN, e.DARK["green"])          # what the theme doesn't have
        finally:
            os.unlink(f.name)

    def test_broken_theme_falls_back(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('background = "rojo"\n[[[')
        try:
            e.load_palette(f.name)
            self.assertEqual(e.BG, e.DARK["bg"])
        finally:
            os.unlink(f.name)

    def test_long_date(self):
        lt = time.strptime("2026-12-04", "%Y-%m-%d")
        es = {"face.days": "lunes,martes,miércoles,jueves,viernes,sábado,domingo",
              "face.months": "enero,febrero,marzo,abril,mayo,junio,julio,agosto,septiembre,octubre,noviembre,diciembre",
              "face.date": "%1 de %2"}
        self.assertEqual(e.long_date(es, lt), ("viernes", "4 de diciembre"))
        self.assertEqual(e.long_date({}, lt), ("Friday", "December 4"))

    def test_gauges_at_the_edges(self):
        img, d = e.canvas()
        for f in (None, -1, 0, 0.0001, 0.5, 1, 7):
            e.gauge(d, 200, 18, f, e.BLUE)
            e.ring(d, 220, 6, f, e.BLUE)
        self.assertEqual(e.finish(img).size, (e.SIZE, e.SIZE))


class Files(unittest.TestCase):
    def test_active_face(self):
        self.assertEqual(e.active_face({"ResPath": e.face_path("reloj")}), "reloj")
        self.assertIsNone(e.active_face({"ResPath": "/x/reloj.png"}))
        self.assertIsNone(e.active_face({}))
        on_top = {"ResPath": e.face_path("reloj"), "Encima": e.face_path("musica")}
        self.assertEqual(e.active_face(on_top), "musica")
        self.assertEqual(e.active_face(on_top, e.face_path("sistema")), "sistema")   # the service says so
        self.assertIsNone(e.active_face(on_top, "/home/x/gato.gif"))

    def test_state_and_save(self):
        with tempfile.TemporaryDirectory() as d:
            old = e.STATE_DIR, e.STATE_FILE
            e.STATE_DIR, e.STATE_FILE = d, os.path.join(d, "esferas.json")
            try:
                self.assertEqual(e.load_state(), {"musicOverlay": False, "previous": ""})
                self.assertEqual(e.main(["set", "musicOverlay", "on"]), 0)
                self.assertTrue(e.load_state()["musicOverlay"])
                self.assertEqual(e.main(["set", "musicOverlay", "maybe"]), 2)
            finally:
                e.STATE_DIR, e.STATE_FILE = old
            img = e.canvas()[0]
            path = os.path.join(d, "x", "f.png")
            e.save(img, path)
            self.assertTrue(os.path.isfile(path))
            self.assertEqual(os.listdir(os.path.dirname(path)), ["f.png"])

    def test_asks_only_when_told_or_on_screen(self):
        m = e.Music.__new__(e.Music)
        m.changed = e.threading.Event()
        m.listening = True
        self.assertFalse(m.due(100, 90, False))            # nothing changed
        self.assertTrue(m.due(100, 100 - e.MUSIC_SAFETY, False))
        self.assertTrue(m.due(100, 97, True))              # its face is up: the bar moves
        m.changed.set()
        self.assertTrue(m.due(100, 99.5, False))
        m.changed.clear()
        m.listening = False                                # no signals: ask as before
        self.assertTrue(m.due(100, 97, False))

    def test_artwork_only_local_or_https(self):
        m = e.Music()
        self.assertIsNone(m.artwork("http://example.invalid/a.png"))
        self.assertIsNone(m.artwork("file:///nonexistent.png"))


if __name__ == "__main__":
    unittest.main()
