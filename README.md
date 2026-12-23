# Mini Screen

An Omarchy bar widget for the cheap **2.1" round USB mini screen** sold as
QTKeJi / "SmatCool" / AX206 (USB `2a55:9990`, 480×480).

Click the icon to open the panel. It lists the GIFs, images and videos in
`~/Pictures/minipantalla`. Click one to show it on the screen, pick how it
fits the round screen (Crop fills it, Fit shows all of it with borders, Stretch
fills it without keeping the proportions), or pick a rotation (0°, 90°, 180°,
270°). The panel also shows whether the screen is
plugged in and whether it is streaming.

**Live faces** go next to your pictures: a watch face with the minutes of the hour,
the date and CPU and GPU use, system gauges with the CPU temperature, your Claude plan limits, Claudito with the hat of what
Claude Code is doing (those two need
[Claudito](https://github.com/coricogit/omarchy-claudito)) and the cover of
what's playing. Three more come from your other plugins and the bar:

- **Pomodoro**: the pomodoro of [Omarchy RGB](https://github.com/coricogit/corico.keyboard)
  as a ring that empties, green while you focus and blue on the break, with a
  dot per round and when it ends.
- **World**: the cities of the bar's Elsewhen widget, the first one large, with
  day or night and how many hours they are from you, and each city as a dot on
  a 24-hour ring with noon at the top.
- **Mouse**: the battery of [corico.mouse](https://github.com/coricogit/corico.mouse)
  and how long it lasts at this pace. At 15 % it turns red and goes on top of
  whatever is on the screen for 20 seconds, once per charge (never over the music). The plugin's service (`esferas.py`) draws them with Pillow
and redraws only the one on the screen, when something on it changes. They take
their colors from the current Omarchy theme and repaint when you change it.
With a recent minipantalla CLI the cover goes on top with `minipantalla encima`,
so a playlist (`minipantalla lista`) keeps going underneath. Turn on
**Show what's playing** and, while music plays, its cover goes over your
picture and comes back off when it stops. It listens to the players' MPRIS
signals, so it asks what's playing only when something changes. Covers come from the player over
MPRIS: a local file, or an `https://` link the player gives (fetched with a
5-second timeout and a 3 MB limit).

**Automatic face**: turn it on and what is happening picks the face: Claude
Code waiting for you (Claudito), the mouse running low (Mouse, 20 seconds once
per charge), a game open (System), a pomodoro (Pomodoro) or music (its cover).
The first one on the list wins; move them up or turn off the ones you don't
want in the panel. With nothing going on, your picture comes back. It needs a
minipantalla CLI with `encima`, and leaves alone anything you put on top
yourself. While it is on it replaces **Show what's playing**.

![The Mini Screen panel with its picture grid and rotation buttons](preview.png)

## Requirements

This widget is only the bar front end. The USB work is done by the
**[minipantalla](https://github.com/coricogit/minipantalla)** CLI and its user
service, which need:

- Arch Linux / Omarchy
- the packages `python-pyusb python-pillow ffmpeg python-dbus python-gobject`
- a udev rule so your user can access the screen (installed with `sudo`)

Without the CLI, the panel still opens but tells you it's missing.

## Install

1. Add the widget:

   ```bash
   omarchy plugin add https://github.com/coricogit/omarchy-mini-screen --enable
   ```

2. Install the CLI and service, pinned to the reviewed commit. This also installs the dependencies and the udev rule, and leaves the widget from step 1 untouched:

   ```bash
   git clone https://github.com/coricogit/minipantalla.git ~/minipantalla && git -C ~/minipantalla checkout --detach 0fe84b01505aaad368c2e8fa6f8c23c902456bf1 && ~/minipantalla/install.sh
   ```

Put your media in `~/Pictures/minipantalla`, or set `MINIPANTALLA_DIR` to use another folder.

## Remove

```bash
omarchy plugin remove corico.minipantalla
~/minipantalla/install.sh --uninstall   # removes the CLI, the service and the udev rule
```

Your pictures folder is never deleted.

## Notes

- The widget never opens the USB device itself. `lcdstate.py` only reads sysfs,
  `systemctl --user is-active minipantalla.service` and the CLI's
  `~/.config/AppotechLCD/settings.ini`.
- Clicking a file runs `~/.local/bin/minipantalla poner <file> --fit <mode>`,
  keeping the fit you picked. Picking a fit runs the same command on the
  current file. Picking a rotation runs `minipantalla rotar <degrees>`.
- Only the `2a55:9990` model has been tested.

## License

GPL-3.0, same as the [minipantalla](https://github.com/coricogit/minipantalla) project.
