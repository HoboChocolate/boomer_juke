#!/usr/bin/python3
"""BoomerJuke: a simple 1950s-jukebox style music player with very large
text and buttons, for the music stored on this computer.

Built on GTK 3 and GStreamer, which Linux Mint already ships with.
"""
import cairo
import json
import math
import os
import random
import re
import sys
import threading
import time

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gst', '1.0')
gi.require_version('Gdk', '3.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import (Gdk, Gio, GLib, Gst, Gtk, Pango,  # noqa: E402
                           PangoCairo)

try:
    import mutagen
except ImportError:  # still works without it, using file and folder names
    mutagen = None

APP_NAME = 'BoomerJuke'
VERSION = '3.3'
CONFIG_DIR = os.path.join(GLib.get_user_config_dir(), 'boomerjuke')
CACHE_DIR = os.path.join(GLib.get_user_cache_dir(), 'boomerjuke')
SETTINGS_FILE = os.path.join(CONFIG_DIR, 'settings.json')
LIBRARY_FILE = os.path.join(CACHE_DIR, 'library.json')
OLD_SETTINGS_FILE = os.path.join(GLib.get_user_config_dir(), 'big-jukebox',
                                 'settings.json')
AUDIO_EXT = {'.mp3', '.flac', '.ogg', '.oga', '.opus', '.m4a', '.aac',
             '.wma', '.wav', '.aif', '.aiff', '.ape', '.wv', '.mpc'}
MIN_FONT, MAX_FONT = 14, 48
FRAME_ALLOWANCE = 80     # title bar and window border
MIN_LIST_HEIGHT = 120    # always leave room for a few songs
COMPACT_HEIGHT = 700     # under this, trim the trimmings
CROSSFADE_CHOICES = (0, 3, 6, 10)
UNKNOWN_ARTIST = 'Unknown Artist'
UNKNOWN_ALBUM = 'Unknown Album'
UNKNOWN_GENRE = 'No Genre'

# The neon rail fades slowly through these, in order.
ROYGBIV = [(1.00, 0.10, 0.10), (1.00, 0.50, 0.00), (1.00, 0.90, 0.00),
           (0.10, 0.95, 0.20), (0.15, 0.45, 1.00), (0.40, 0.20, 1.00),
           (0.80, 0.25, 1.00)]
SECONDS_PER_COLOUR = 5.0


# ---------------------------------------------------------------- settings

def default_music_dir():
    d = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_MUSIC)
    return d or os.path.expanduser('~/Music')


def monitor_for(window=None):
    """The monitor the window is on, or the main one if it is not up yet."""
    display = Gdk.Display.get_default()
    if display is None:
        return None
    if window is not None:
        gdk_window = window.get_window()
        if gdk_window is not None:
            monitor = display.get_monitor_at_window(gdk_window)
            if monitor is not None:
                return monitor
    monitor = display.get_primary_monitor()
    if monitor is not None:
        return monitor
    if display.get_n_monitors() > 0:
        return display.get_monitor(0)
    return None


def work_area(window=None):
    """How much screen there is to play with, in pixels.

    The monitor less the panels and docks the desktop keeps for itself,
    so a window this size does not hide its own bottom edge behind the
    taskbar.
    """
    try:
        monitor = monitor_for(window)
        if monitor is not None:
            for rect in (monitor.get_workarea(), monitor.get_geometry()):
                if rect is not None and rect.width > 0 and rect.height > 0:
                    return rect.width, rect.height
    except Exception:
        pass
    return 1024, 600  # a cautious guess if the screen will not say


def room_for_window(window=None):
    """The work area, less what the window manager spends on the frame."""
    width, height = work_area(window)
    return max(480, width - 20), max(360, height - FRAME_ALLOWANCE)


def default_font_size():
    """First run only: a starting text size for this screen.

    Jukebox.fit_to_screen measures the real window once it is open and
    shrinks this further if it still does not fit. Either way the size
    is changeable any time with Smaller and Bigger.
    """
    _, height = room_for_window()
    if height < 560:
        return 14
    if height < 660:
        return 16
    if height < 780:
        return 18
    if height < 900:
        return 20
    if height < 1100:
        return 24
    return 26


DEFAULTS = {
    'music_dir': None, 'font_size': None, 'volume': 70,
    'theme': 'red', 'dark': True, 'neon': True, 'crossfade': 3,
    'tab': 'artists', 'song_sort': 'title',
    'window_size': [1280, 900], 'maximized': True, 'mini': False,
    'queue': [], 'qpos': -1, 'position': 0.0,
}


def load_settings():
    s = dict(DEFAULTS)
    s['music_dir'] = default_music_dir()
    s['font_size'] = default_font_size()
    for path in (SETTINGS_FILE, OLD_SETTINGS_FILE):  # old = Big Jukebox v1
        try:
            with open(path) as f:
                saved = json.load(f)
            s.update({k: v for k, v in saved.items() if k in DEFAULTS})
            break
        except (OSError, ValueError):
            continue
    if s['theme'] not in THEMES:
        s['theme'] = 'red'
    if s['crossfade'] not in CROSSFADE_CHOICES:
        s['crossfade'] = 3
    return s


def save_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError as e:
        print('Could not save', path, e, file=sys.stderr)


# ------------------------------------------------------------------ themes

def _mix(hex_a, hex_b, t):
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return '#%02x%02x%02x' % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


# name, accent colour (dark mode, light mode), text on the accent colour
THEMES = {
    'red': ('Cherry Red', '#e8323c', '#c8102e', '#ffffff', '#ffffff'),
    'yellow': ('Sunny Yellow', '#ffd21f', '#f5c400', '#000000', '#000000'),
    'blue': ('Sky Blue', '#4c9bff', '#0b4bb3', '#000000', '#ffffff'),
    'silver': ('Chrome Silver', '#d5dae1', '#5b6470', '#000000', '#ffffff'),
}


def palette(theme, dark):
    _name, acc_d, acc_l, on_d, on_l = THEMES[theme]
    silver = theme == 'silver'
    if dark:
        p = {'bg': '#1a1d21' if silver else '#141117', 'fg': '#ffffff',
             'dim': '#c8ccd2', 'edge': '#6b7079',
             'btn_top': '#4d535c', 'btn_bot': '#2b2f35',
             'accent': acc_d, 'on_accent': on_d,
             'chrome_a': '#f4f6f8', 'chrome_b': '#7d848d'}
    else:
        p = {'bg': '#e9ecf0' if silver else '#fbf5e6', 'fg': '#000000',
             'dim': '#333333', 'edge': '#7d848d',
             'btn_top': '#ffffff', 'btn_bot': '#c9ced5',
             'accent': acc_l, 'on_accent': on_l,
             'chrome_a': '#ffffff', 'chrome_b': '#8a929b'}
    p['accent_top'] = _mix(p['accent'], '#ffffff', 0.30)
    # The "now playing" card looks like a jukebox title strip.
    p['card_bg'] = '#fff6dc'
    p['card_fg'] = '#000000'
    p['card_dim'] = '#3a3a3a'
    p['card_line'] = acc_l
    return p


def make_css(size, p):
    big = int(size * 1.5)
    mid = int(size * 1.05)
    small = max(MIN_FONT - 2, int(size * 0.8))
    logo = int(size * 1.25)
    return f"""
    * {{ font-size: {size}pt; }}
    window, dialog {{ background-color: {p['bg']}; color: {p['fg']}; }}
    label {{ color: {p['fg']}; }}
    .logo {{
        font-size: {logo}pt; font-weight: 900; font-style: italic;
        font-family: "DejaVu Serif", serif; color: {p['accent']};
        text-shadow: 0 0 10px {p['accent']}, 2px 2px 0 #000000;
    }}
    .card {{
        background-color: {p['card_bg']}; border-radius: 18px;
        border-top: 8px solid {p['card_line']};
        border-bottom: 8px solid {p['card_line']};
        border-left: 3px solid {p['chrome_b']};
        border-right: 3px solid {p['chrome_b']};
        padding: 6px 22px;
    }}
    .card label {{ color: {p['card_fg']}; }}
    .now-title {{ font-size: {big}pt; font-weight: bold; }}
    .card .now-sub {{ font-size: {mid}pt; color: {p['card_dim']}; }}
    .mini-title {{ font-size: {mid}pt; font-weight: bold; }}
    .dim {{ color: {p['dim']}; }}
    .heading {{ font-weight: bold; }}
    button {{
        background-image: linear-gradient(to bottom, {p['btn_top']},
                                          {p['btn_bot']});
        background-color: {p['btn_bot']}; color: {p['fg']};
        border: 3px solid {p['edge']}; border-radius: 22px;
        padding: 6px 18px; box-shadow: none; text-shadow: none;
    }}
    button label {{ color: {p['fg']}; }}
    button image {{ color: {p['fg']}; }}
    button:hover {{ border-color: {p['accent']}; }}
    button:checked, button.accent {{
        background-image: linear-gradient(to bottom, {p['accent_top']},
                                          {p['accent']});
        background-color: {p['accent']}; border-color: {p['chrome_b']};
    }}
    button:checked label, button.accent label,
    button:checked image, button.accent image {{ color: {p['on_accent']}; }}
    button.control {{ padding: 8px 24px; }}
    button.danger {{
        background-image: linear-gradient(to bottom, #ff6b6b, #b3141f);
        background-color: #b3141f; border-color: {p['chrome_b']};
    }}
    button.danger label, button.danger image {{ color: #ffffff; }}
    paned > separator {{
        min-width: 12px; background-color: {p['edge']};
        background-image: none; border-radius: 6px; margin: 0 6px;
    }}
    entry {{
        background-image: none; background-color: {p['btn_top']};
        color: {p['fg']}; border: 3px solid {p['edge']};
        border-radius: 22px; padding: 6px 14px; caret-color: {p['fg']};
    }}
    entry image {{ color: {p['fg']}; }}
    treeview.view {{ background-color: {p['bg']}; color: {p['fg']}; }}
    treeview.view:selected {{
        background-color: {p['accent']}; color: {p['on_accent']};
    }}
    treeview.view header button {{
        font-size: {small}pt; font-weight: bold; border-radius: 0;
        border-width: 0 0 3px 0; padding: 4px 12px;
    }}
    treeview.view header button label {{ font-size: {small}pt; }}
    scale trough {{
        min-height: {max(14, size // 2)}px; border-radius: 12px;
        background-color: {p['btn_bot']}; border: 2px solid {p['edge']};
    }}
    scale highlight {{
        background-image: none; background-color: {p['accent']};
        border-radius: 12px;
    }}
    scale slider {{
        min-width: {size * 2}px; min-height: {size * 2}px;
        background-image: radial-gradient(circle at 35% 35%,
                                          #ffffff, {p['chrome_b']});
        border: 3px solid {p['bg']}; border-radius: 50%;
    }}
    scrollbar slider {{
        min-width: {max(16, size // 2)}px; min-height: 60px;
        background-color: {p['edge']};
    }}
    separator {{ background-color: {p['edge']}; min-height: 3px; }}
    popover {{
        background-color: {p['bg']}; border: 3px solid {p['edge']};
        border-radius: 18px; padding: 12px;
    }}
    """


# ----------------------------------------------------------------- library

def _first(tags, key):
    try:
        v = tags.get(key)
    except Exception:
        return ''
    if isinstance(v, list):
        v = v[0] if v else ''
    return str(v).strip() if v else ''


def _num(s):
    m = re.match(r'\s*(\d+)', str(s or ''))
    return int(m.group(1)) if m else 0


def read_song(path, root):
    title = artist = album = genre = ''
    year = track = disc = 0
    length = 0.0
    if mutagen is not None:
        try:
            f = mutagen.File(path, easy=True)
            if f is not None:
                tags = f.tags or {}
                title = _first(tags, 'title')
                artist = _first(tags, 'artist') or _first(tags, 'albumartist')
                album = _first(tags, 'album')
                genre = _first(tags, 'genre')
                year = _num(_first(tags, 'date'))
                track = _num(_first(tags, 'tracknumber'))
                disc = _num(_first(tags, 'discnumber'))
                if f.info is not None:
                    length = float(getattr(f.info, 'length', 0) or 0)
        except Exception:
            pass
    # Fill gaps from the file and folder names (Artist/Album/01 Song.mp3).
    if not title:
        base = os.path.splitext(os.path.basename(path))[0]
        m = re.match(r'\s*(\d{1,3})[\s.\-_]+(.*)', base)
        if m and m.group(2):
            title = m.group(2).strip()
            track = track or int(m.group(1))
        else:
            title = base
    rel = os.path.relpath(os.path.dirname(path), root)
    parts = [] if rel in ('.', '') else rel.split(os.sep)
    if not album:
        album = parts[-1] if parts else UNKNOWN_ALBUM
    if not artist:
        artist = parts[-2] if len(parts) >= 2 else UNKNOWN_ARTIST
    return {'path': path, 'title': title, 'artist': artist, 'album': album,
            'genre': genre or UNKNOWN_GENRE, 'year': year, 'track': track,
            'disc': disc, 'length': length}


def scan_library(root, old, progress):
    """Walk the music folder. Reuses saved details for unchanged files."""
    cache = {s['path']: s for s in old}
    songs = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = [d for d in dirnames if not d.startswith('.')]
        for name in filenames:
            if os.path.splitext(name)[1].lower() not in AUDIO_EXT:
                continue
            path = os.path.join(dirpath, name)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            s = cache.get(path)
            if s is None or s.get('mtime') != mtime:
                s = read_song(path, root)
                s['mtime'] = mtime
            songs.append(s)
            if len(songs) % 200 == 0:
                progress(len(songs))
    return songs


def sort_text(s):
    s = (s or '').lower().strip()
    return s[4:] if s.startswith('the ') else s


SONG_SORTS = {
    'title': lambda s: (sort_text(s['title']), sort_text(s['artist'])),
    'artist': lambda s: (sort_text(s['artist']), sort_text(s['album']),
                         s['disc'], s['track'], sort_text(s['title'])),
    'album': lambda s: (sort_text(s['album']), s['disc'], s['track'],
                        sort_text(s['title'])),
    'year': lambda s: (-(s['year'] or -9999), sort_text(s['artist']),
                       sort_text(s['album']), s['disc'], s['track']),
}


def fmt_time(sec):
    sec = int(max(0, sec or 0))
    if sec >= 3600:
        return '%d:%02d:%02d' % (sec // 3600, sec // 60 % 60, sec % 60)
    return '%d:%02d' % (sec // 60, sec % 60)


# ------------------------------------------------------------------ player

class Deck:
    """One of two turntables, so one song can fade into the next."""

    def __init__(self, on_finished, on_error):
        self.pb = Gst.ElementFactory.make('playbin')
        if self.pb is None:
            raise RuntimeError('GStreamer playbin is missing')
        fakesink = Gst.ElementFactory.make('fakesink')
        if fakesink is not None:
            self.pb.set_property('video-sink', fakesink)  # ignore cover art
        bus = self.pb.get_bus()
        bus.add_signal_watch()
        bus.connect('message', self._on_message)
        self.on_finished = on_finished
        self.on_error = on_error
        self.gain = 1.0
        self.master = 1.0
        self.pending_seek = None
        self.loaded = False

    def _on_message(self, bus, msg):
        if msg.type == Gst.MessageType.EOS:
            self.on_finished(self)
        elif msg.type == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            self.on_error(self, str(err))
        elif msg.type == Gst.MessageType.ASYNC_DONE and \
                self.pending_seek is not None:
            sec, self.pending_seek = self.pending_seek, None
            self.seek(sec)

    def load(self, path, start=0.0, paused=False):
        self.pb.set_state(Gst.State.NULL)
        self.pb.set_property('uri', Gst.filename_to_uri(path))
        self.pending_seek = start if start > 1 else None
        self.apply_volume()
        self.pb.set_state(Gst.State.PAUSED if paused else Gst.State.PLAYING)
        self.loaded = True

    def play(self):
        self.pb.set_state(Gst.State.PLAYING)

    def pause(self):
        self.pb.set_state(Gst.State.PAUSED)

    def stop(self):
        self.pb.set_state(Gst.State.NULL)
        self.loaded = False

    def position(self):
        ok, pos = self.pb.query_position(Gst.Format.TIME)
        return pos / Gst.SECOND if ok else 0.0

    def duration(self):
        ok, dur = self.pb.query_duration(Gst.Format.TIME)
        return dur / Gst.SECOND if ok and dur > 0 else 0.0

    def seek(self, sec):
        self.pb.seek_simple(Gst.Format.TIME,
                            Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                            int(max(0, sec) * Gst.SECOND))

    def apply_volume(self):
        self.pb.set_property('volume', max(0.0, self.gain * self.master))


class Player:
    def __init__(self, on_finished, on_error):
        self.on_finished = on_finished
        self.on_error = on_error
        self.decks = [Deck(self._finished, self._error),
                      Deck(self._finished, self._error)]
        self.active = self.decks[0]
        self.fade = None          # (old deck, start time, seconds)
        self.playing = False

    @property
    def fading(self):
        return self.fade is not None

    def _finished(self, deck):
        if deck is self.active:
            self.on_finished()
        else:
            deck.stop()  # the old song ended while fading out

    def _error(self, deck, message):
        if deck is self.active:
            self.on_error(message)
        else:
            deck.stop()

    def _end_fade(self):
        if self.fade:
            self.fade[0].stop()
            self.fade = None
        self.active.gain = 1.0
        self.active.apply_volume()

    def load(self, path, start=0.0, paused=False):
        self._end_fade()
        for d in self.decks:
            if d is not self.active:
                d.stop()
        self.active.gain = 1.0
        self.active.load(path, start, paused)
        self.playing = not paused

    def crossfade_to(self, path, seconds):
        self._end_fade()
        old = self.active
        self.active = self.decks[1] if old is self.decks[0] else self.decks[0]
        self.active.gain = 0.0
        self.active.load(path)
        self.fade = (old, time.monotonic(), float(seconds))
        self.playing = True
        GLib.timeout_add(80, self._fade_step)

    def _fade_step(self):
        if not self.fade:
            return False
        old, start, secs = self.fade
        f = min(1.0, (time.monotonic() - start) / secs)
        # Equal-power curves keep the loudness steady through the blend.
        self.active.gain = math.sin(f * math.pi / 2)
        old.gain = math.cos(f * math.pi / 2)
        self.active.apply_volume()
        old.apply_volume()
        if f >= 1.0:
            self._end_fade()
            return False
        return True

    def play(self):
        self.active.play()
        if self.fade:
            self.fade[0].play()
        self.playing = True

    def pause(self):
        self._end_fade()  # pausing mid-fade just finishes the fade
        self.active.pause()
        self.playing = False

    def stop(self):
        self._end_fade()
        for d in self.decks:
            d.stop()
        self.playing = False

    def position(self):
        return self.active.position()

    def duration(self):
        return self.active.duration()

    def seek(self, sec):
        self._end_fade()
        self.active.seek(sec)

    def set_volume(self, percent):
        # Cubic curve so each step sounds like an even change.
        master = (max(0, min(100, percent)) / 100.0) ** 3
        for d in self.decks:
            d.master = master
            d.apply_volume()


# --------------------------------------------------------------- neon rail

class NeonFrame(Gtk.Box):
    """A box that paints a chrome rim and a glowing bubble tube around its
    edge, fading slowly through red, orange, yellow, green, blue, indigo,
    violet. Its children sit inside the rail."""

    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self.t0 = time.monotonic()
        self.bubbles = [(random.random(), 0.4 + random.random() * 0.6,
                         random.random()) for _ in range(46)]
        self.path_cache = None
        self.timer = None
        self.connect('draw', self.on_draw)
        self.set_rail(24)

    def set_rail(self, tube):
        self.tube = tube
        self.rim = max(5, tube // 3)
        self.margin = int(self.rim + 3 + tube * 1.25 + 12)
        for child in self.get_children():
            self.inset(child)
        self.path_cache = None
        self.queue_draw()

    def inset(self, child):
        m = self.margin
        child.set_margin_start(m)
        child.set_margin_end(m)
        child.set_margin_top(m)
        child.set_margin_bottom(m)

    def animate(self, on):
        if on and self.timer is None:
            self.timer = GLib.timeout_add(90, self.tick)
        elif not on and self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        self.queue_draw()

    def tick(self):
        a = self.get_allocation()
        m = self.margin
        # Only repaint the border strips, not the whole window.
        self.queue_draw_area(0, 0, a.width, m)
        self.queue_draw_area(0, a.height - m, a.width, m)
        self.queue_draw_area(0, 0, m, a.height)
        self.queue_draw_area(a.width - m, 0, m, a.height)
        logo = getattr(self.app, 'logo', None)
        if logo is not None and logo.get_mapped():
            logo.queue_draw()
        return True

    def colour(self):
        t = (time.monotonic() - self.t0) / SECONDS_PER_COLOUR
        i = int(t) % len(ROYGBIV)
        f = t - int(t)
        f = f * f * (3 - 2 * f)  # ease between colours
        a, b = ROYGBIV[i], ROYGBIV[(i + 1) % len(ROYGBIV)]
        return tuple(x + (y - x) * f for x, y in zip(a, b))

    @staticmethod
    def rounded(cr, x, y, w, h, r):
        r = max(1, min(r, w / 2, h / 2))
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def tube_points(self, x, y, w, h, r):
        key = (x, y, w, h, r)
        if self.path_cache and self.path_cache[0] == key:
            return self.path_cache[1], self.path_cache[2]
        pts = []
        # Corner centres, going clockwise from the top right.
        for cx, cy, a0 in ((x + w - r, y + r, -math.pi / 2),
                           (x + w - r, y + h - r, 0),
                           (x + r, y + h - r, math.pi / 2),
                           (x + r, y + r, math.pi)):
            for k in range(13):
                a = a0 + (math.pi / 2) * k / 12
                pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
        pts.append(pts[0])
        lengths = [0.0]
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            lengths.append(lengths[-1] + math.hypot(x2 - x1, y2 - y1))
        self.path_cache = (key, pts, lengths)
        return pts, lengths

    @staticmethod
    def point_at(pts, lengths, s):
        s %= lengths[-1]
        lo, hi = 0, len(lengths) - 1
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if lengths[mid] <= s:
                lo = mid
            else:
                hi = mid
        seg = lengths[hi] - lengths[lo] or 1
        f = (s - lengths[lo]) / seg
        (x1, y1), (x2, y2) = pts[lo], pts[hi]
        return x1 + (x2 - x1) * f, y1 + (y2 - y1) * f

    def on_draw(self, widget, cr):

        a = self.get_allocation()
        w, h = a.width, a.height
        p = self.app.pal
        bg = Gdk.RGBA()
        bg.parse(p['bg'])
        cr.set_source_rgb(bg.red, bg.green, bg.blue)
        cr.paint()

        rim, tube = self.rim, self.tube
        radius = max(30, min(w, h) * 0.06)

        # Chrome rim
        grad = cairo.LinearGradient(0, 0, 0, h)
        ca, cb = Gdk.RGBA(), Gdk.RGBA()
        ca.parse(p['chrome_a'])
        cb.parse(p['chrome_b'])
        for stop, c in ((0, ca), (0.5, cb), (1, ca)):
            grad.add_color_stop_rgb(stop, c.red, c.green, c.blue)
        cr.set_source(grad)
        cr.set_line_width(rim)
        self.rounded(cr, rim / 2 + 1, rim / 2 + 1, w - rim - 2, h - rim - 2,
                     radius)
        cr.stroke()

        # Neon tube with soft glow
        r, g, b = self.colour() if self.app.settings['neon'] else (1, .2, .2)
        inset = rim + tube / 2 + 3
        tx, ty, tw, th = inset, inset, w - 2 * inset, h - 2 * inset
        tr = max(10, radius - rim - tube / 2)
        for extra, alpha in ((tube * 0.9, 0.12), (tube * 0.45, 0.25),
                             (0, 0.9)):
            cr.set_source_rgba(r, g, b, alpha)
            cr.set_line_width(tube + extra)
            self.rounded(cr, tx, ty, tw, th, tr)
            cr.stroke()
        cr.set_source_rgba(min(1, r + .5), min(1, g + .5), min(1, b + .5),
                           0.75)
        cr.set_line_width(max(2, tube * 0.28))
        self.rounded(cr, tx, ty, tw, th, tr)
        cr.stroke()

        # Bubbles drifting round the tube
        pts, lengths = self.tube_points(tx, ty, tw, th, tr)
        total = lengths[-1]
        now = time.monotonic() - self.t0 if self.app.settings['neon'] else 0
        for start, speed, size in self.bubbles:
            s = start * total + now * speed * 40
            x, y = self.point_at(pts, lengths, s)
            rad = tube * (0.12 + size * 0.16)
            cr.arc(x, y, rad, 0, 2 * math.pi)
            cr.set_source_rgba(1, 1, 1, 0.55)
            cr.fill_preserve()
            cr.set_source_rgba(1, 1, 1, 0.9)
            cr.set_line_width(1.2)
            cr.stroke()
        return False  # let the children draw on top



# -------------------------------------------------------------------- logo

LOGO_FONT = 'Lobster Two, Leckerli One, DejaVu Serif'


class WrapRow(Gtk.Fixed):
    """A row of buttons that wraps onto another line when it is narrow.

    Its narrowest is its widest single item, not all of them side by
    side, so a row of buttons can never force the window wider than the
    screen. Items that ask to expand (the search box) share any room
    left over on their line, just as in an ordinary row.
    """

    def __init__(self, gap, line_gap=8):
        super().__init__()
        self.gap = gap
        self.line_gap = line_gap

    def add_item(self, widget):
        self.put(widget, 0, 0)

    def get_spacing(self):
        return self.gap

    def items(self):
        return [c for c in self.get_children() if c.get_visible()]

    def lines(self, width):
        gap = self.get_spacing()
        lines, line, used = [], [], 0
        for child in self.items():
            # Something that stretches (the search box, the status line)
            # only needs its narrowest to share a line.
            w = child.get_preferred_width()[0 if child.get_hexpand() else 1]
            if line and used + gap + w > width:
                lines.append(line)
                line, used = [], 0
            used += (gap if line else 0) + w
            line.append(child)
        if line:
            lines.append(line)
        return lines

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_get_preferred_width(self):
        items = self.items()
        if not items:
            return 0, 0
        sizes = [c.get_preferred_width() for c in items]
        gaps = self.get_spacing() * (len(items) - 1)
        return (max(m for m, _ in sizes), sum(n for _, n in sizes) + gaps)

    def do_get_preferred_height(self):
        return self.do_get_preferred_height_for_width(
            self.do_get_preferred_width()[0])

    def do_get_preferred_height_for_width(self, width):
        lines = self.lines(width)
        heights = [max(c.get_preferred_height()[1] for c in line)
                   for line in lines]
        total = sum(heights) + self.line_gap * max(0, len(lines) - 1)
        return total, total

    def do_size_allocate(self, alloc):
        self.set_allocation(alloc)
        gap = self.get_spacing()
        y = alloc.y
        for line in self.lines(alloc.width):
            sizes = [c.get_preferred_width() for c in line]
            widths = [n for _, n in sizes]
            room = alloc.width - gap * (len(line) - 1)
            spare = room - sum(widths)
            if spare < 0:
                # Too wide even alone on its line: squeeze to fit.
                give = [n - m for m, n in sizes]
                total = sum(give) or 1
                widths = [max(m, n + spare * g // total)
                          for (m, n), g in zip(sizes, give)]
            else:
                grow = [c for c in line if c.get_hexpand()]
                for i, c in enumerate(line):
                    if c in grow:
                        widths[i] += spare // len(grow)
            height = max(c.get_preferred_height()[1] for c in line)
            x = alloc.x
            for child, w in zip(line, widths):
                rect = Gdk.Rectangle()
                rect.x, rect.y, rect.width, rect.height = x, y, w, height
                child.size_allocate(rect)
                x += w + gap
            y += height + self.line_gap
        self.set_clip(alloc)


class LogoArea(Gtk.DrawingArea):
    """The BoomerJuke sign: 1950s script lettering on a chrome-edged
    boomerang, with twinkling starbursts and a glow that follows the
    neon rail's colour."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.connect('draw', self.on_draw)

    def set_text_size(self, size_pt):
        px = size_pt * 1.33
        width, height = int(px * 7.2), int(px * 4.4)
        # The sign never takes more than a fifth of the screen height,
        # or there is nothing left for the songs.
        _, room = room_for_window(self.app)
        cap = max(60, int(room * 0.18))
        if height > cap:
            width = int(width * cap / height)
            height = cap
        self.set_size_request(width, height)

    @staticmethod
    def rgb(hex_colour):
        c = Gdk.RGBA()
        c.parse(hex_colour)
        return c.red, c.green, c.blue

    def star(self, cr, x, y, r, phase):
        # Four-pointed "atomic age" sparkle that slowly twinkles.
        r *= 0.75 + 0.25 * math.sin(phase)
        cr.save()
        cr.translate(x, y)
        for k in range(8):
            a = -math.pi / 2 + k * math.pi / 4
            rr = r if k % 2 == 0 else r * 0.2
            cr.line_to(rr * math.cos(a), rr * math.sin(a))
        cr.close_path()
        cr.set_source_rgba(1, 1, 1, 0.95)
        cr.fill_preserve()
        cr.set_source_rgba(0.1, 0.1, 0.1, 0.6)
        cr.set_line_width(1)
        cr.stroke()
        cr.arc(0, 0, r * 0.18, 0, 2 * math.pi)
        cr.set_source_rgba(1, 0.95, 0.6, 1)
        cr.fill()
        cr.restore()

    def text_layout(self, cr, text, px):
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription.from_string(LOGO_FONT + ' Bold Italic')
        desc.set_absolute_size(px * Pango.SCALE)
        layout.set_font_description(desc)
        layout.set_text(text, -1)
        return layout

    def sign_word(self, cr, text, x, y, px, glow):
        layout = self.text_layout(cr, text, px)
        # neon glow
        cr.move_to(x, y)
        PangoCairo.layout_path(cr, layout)
        cr.set_line_join(1)  # round
        for width, alpha in ((px * 0.34, 0.18), (px * 0.20, 0.35)):
            cr.set_source_rgba(glow[0], glow[1], glow[2], alpha)
            cr.set_line_width(width)
            cr.stroke_preserve()
        cr.new_path()
        # drop shadow
        cr.move_to(x + px * 0.06, y + px * 0.07)
        PangoCairo.layout_path(cr, layout)
        cr.set_source_rgba(0, 0, 0, 0.65)
        cr.fill()
        # dark outline, then cream-to-white lettering
        cr.move_to(x, y)
        PangoCairo.layout_path(cr, layout)
        cr.set_source_rgb(0.08, 0.05, 0.08)
        cr.set_line_width(px * 0.10)
        cr.stroke_preserve()
        ink, _logical = layout.get_pixel_extents()
        grad = cairo.LinearGradient(0, y + ink.y, 0, y + ink.y + ink.height)
        grad.add_color_stop_rgb(0, 1, 1, 1)
        grad.add_color_stop_rgb(0.55, 1, 0.96, 0.82)
        grad.add_color_stop_rgb(1, 1, 0.85, 0.45)
        cr.set_source(grad)
        cr.fill()
        return layout

    def on_draw(self, widget, cr):
        w = self.get_allocated_width()
        h = self.get_allocated_height()
        p = self.app.pal
        acc = self.rgb(p['accent'])
        ca = self.rgb(p['chrome_a'])
        cb = self.rgb(p['chrome_b'])
        frame = self.app.frame
        glow = frame.colour() if self.app.settings['neon'] else acc
        t = time.monotonic() - frame.t0 if self.app.settings['neon'] else 0

        # The boomerang swoosh behind the words
        cr.move_to(w * 0.02, h * 0.74)
        cr.curve_to(w * 0.30, h * 1.02, w * 0.72, h * 0.98, w * 0.98, h * 0.50)
        cr.curve_to(w * 0.70, h * 0.80, w * 0.32, h * 0.86, w * 0.06, h * 0.62)
        cr.close_path()
        grad = cairo.LinearGradient(0, h * 0.5, 0, h)
        grad.add_color_stop_rgb(0, min(1, acc[0] + .25), min(1, acc[1] + .25),
                                min(1, acc[2] + .25))
        grad.add_color_stop_rgb(1, acc[0] * .7, acc[1] * .7, acc[2] * .7)
        cr.set_source(grad)
        cr.fill_preserve()
        chrome = cairo.LinearGradient(0, h * 0.5, 0, h)
        chrome.add_color_stop_rgb(0, *ca)
        chrome.add_color_stop_rgb(0.5, *cb)
        chrome.add_color_stop_rgb(1, *ca)
        cr.set_source(chrome)
        cr.set_line_width(max(2, h * 0.03))
        cr.stroke()

        # Words, sized to fit
        big = h * 0.44
        top = self.text_layout(cr, 'Boomer', big)
        _ink, logical = top.get_pixel_extents()
        scale = min(1.0, (w * 0.92) / max(1, logical.width))
        big *= scale
        self.sign_word(cr, 'Boomer', w * 0.03, h * 0.0, big, glow)
        juke = self.text_layout(cr, 'Juke', big * 0.95)
        _ink, jl = juke.get_pixel_extents()
        self.sign_word(cr, 'Juke', w * 0.97 - jl.width, h * 0.36,
                       big * 0.95, glow)

        # Starbursts
        self.star(cr, w * 0.93, h * 0.14, h * 0.13, t * 2.1)
        self.star(cr, w * 0.10, h * 0.80, h * 0.09, t * 2.7 + 1.5)
        self.star(cr, w * 0.62, h * 0.10, h * 0.06, t * 3.3 + 3.0)
        return False


# ------------------------------------------------------------------ window

# ---------------------------------------------------------------------------
# MPRIS: how the desktop talks to a music player
# ---------------------------------------------------------------------------
# MPRIS is the standard the Linux desktop uses to find music players and
# control them. Speaking it gets BoomerJuke three things: it appears in
# the volume icon's "Launch Player" list, that menu grows play, pause and
# skip buttons with the track name, and the media keys on a keyboard
# start working.
#
# The list in the volume menu is worth a word, because it is not what you
# would guess. Cinnamon does not scan installed programs for music
# players. It remembers every player that has ever announced itself over
# MPRIS, by the name of its .desktop file, and lists those. So BoomerJuke
# appears there from the first time it is run after this, and stays in
# the list afterwards whether it is running or not.
#
# DESKTOP_ENTRY has to match the launcher install.sh writes, without the
# .desktop on the end, or the menu has a name it cannot look up.
MPRIS_NAME = 'org.mpris.MediaPlayer2.boomerjuke'
MPRIS_PATH = '/org/mpris/MediaPlayer2'
MPRIS_ROOT = 'org.mpris.MediaPlayer2'
MPRIS_PLAYER = 'org.mpris.MediaPlayer2.Player'
DESKTOP_ENTRY = 'boomerjuke'
NO_TRACK = '/org/mpris/MediaPlayer2/TrackList/NoTrack'

MPRIS_XML = """
<node>
  <interface name="org.mpris.MediaPlayer2">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
    <property name="SupportedUriSchemes" type="as" access="read"/>
    <property name="SupportedMimeTypes" type="as" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek">
      <arg direction="in" type="x" name="Offset"/>
    </method>
    <method name="SetPosition">
      <arg direction="in" type="o" name="TrackId"/>
      <arg direction="in" type="x" name="Position"/>
    </method>
    <method name="OpenUri">
      <arg direction="in" type="s" name="Uri"/>
    </method>
    <signal name="Seeked">
      <arg type="x" name="Position"/>
    </signal>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
    <property name="Position" type="x" access="read"/>
    <property name="Rate" type="d" access="readwrite"/>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>
"""


class Mpris:
    """Puts BoomerJuke on the session bus as a music player.

    Everything here is best effort. If there is no session bus - over a
    plain ssh connection, say - the player goes on working exactly as it
    did before, just without the desktop knowing about it.
    """

    def __init__(self, app):
        self.app = app
        self.conn = None
        self.registered = []
        self.last = {}
        self.owner = 0
        try:
            self.owner = Gio.bus_own_name(
                Gio.BusType.SESSION, MPRIS_NAME,
                Gio.BusNameOwnerFlags.NONE,
                self.on_bus, None, None)
        except Exception as err:          # no session bus: carry on quietly
            print('MPRIS unavailable:', err, file=sys.stderr)

    def on_bus(self, connection, name):
        self.conn = connection
        try:
            node = Gio.DBusNodeInfo.new_for_xml(MPRIS_XML)
            for iface in node.interfaces:
                self.registered.append(connection.register_object(
                    MPRIS_PATH, iface, self.on_method, self.on_get,
                    self.on_set))
        except Exception as err:
            print('MPRIS could not register:', err, file=sys.stderr)

    # ---- what the desktop may ask us to do --------------------------
    def on_method(self, connection, sender, path, iface, method, args,
                  invocation):
        app = self.app
        if method == 'Raise':
            app.present()
        elif method == 'Quit':
            app.on_close_button()
        elif method == 'Next':
            app.on_next()
        elif method == 'Previous':
            app.on_prev()
        elif method == 'PlayPause':
            app.on_play_pause()
        elif method == 'Play':
            if not app.player.playing:
                app.on_play_pause()
        elif method == 'Pause':
            if app.player.playing:
                app.on_play_pause()
        elif method == 'Stop':
            app.on_stop()
        elif method == 'Seek':
            self.seek_to(app.player.position() + args[0] / 1e6)
        elif method == 'SetPosition':
            self.seek_to(args[1] / 1e6)
        # OpenUri is declared because the standard asks for it, but
        # BoomerJuke plays its own library rather than arbitrary files.
        invocation.return_value(None)
        self.changed()

    def seek_to(self, seconds):
        app = self.app
        if app.current is None or app.stopped:
            return
        seconds = max(0.0, min(seconds, app.player.duration() or seconds))
        app.player.seek(seconds)
        if self.conn is not None:
            self.conn.emit_signal(
                None, MPRIS_PATH, MPRIS_PLAYER, 'Seeked',
                GLib.Variant.new_tuple(GLib.Variant('x',
                                                    int(seconds * 1e6))))

    # ---- what the desktop may ask us about --------------------------
    def status(self):
        app = self.app
        if app.current is None or app.stopped:
            return 'Stopped'
        return 'Playing' if app.player.playing else 'Paused'

    def metadata(self):
        """The track, in the shape MPRIS wants it.

        Lengths are in microseconds and the track id has to be a D-Bus
        object path, not a number, which is why it is dressed up as one.
        """
        song = self.app.current
        if song is None:
            return GLib.Variant('a{sv}', {
                'mpris:trackid': GLib.Variant('o', NO_TRACK)})
        length = self.app.player.duration() or song.get('length') or 0
        fields = {
            'mpris:trackid': GLib.Variant(
                'o', '/org/mpris/MediaPlayer2/Track/%d'
                % max(0, self.app.qpos)),
            'mpris:length': GLib.Variant('x', int(length * 1e6)),
            'xesam:title': GLib.Variant('s', song.get('title') or ''),
            'xesam:album': GLib.Variant('s', song.get('album') or ''),
            'xesam:artist': GLib.Variant(
                'as', [song.get('artist') or '']),
            'xesam:url': GLib.Variant(
                's', GLib.filename_to_uri(song['path'], None)),
        }
        return GLib.Variant('a{sv}', fields)

    def player_props(self):
        """The properties worth telling the desktop about when they move."""
        app = self.app
        live = app.current is not None and not app.stopped
        return {
            'PlaybackStatus': GLib.Variant('s', self.status()),
            'Metadata': self.metadata(),
            'Volume': GLib.Variant('d', app.settings['volume'] / 100.0),
            'CanGoNext': GLib.Variant(
                'b', app.current is not None
                and app.qpos + 1 < len(app.queue)),
            'CanGoPrevious': GLib.Variant('b', app.current is not None),
            'CanPlay': GLib.Variant(
                'b', bool(app.songs) or app.current is not None),
            'CanPause': GLib.Variant('b', live),
            'CanSeek': GLib.Variant('b', live),
        }

    def on_get(self, connection, sender, path, iface, prop):
        app = self.app
        if iface == MPRIS_ROOT:
            return {
                'CanQuit': GLib.Variant('b', True),
                'CanRaise': GLib.Variant('b', True),
                'HasTrackList': GLib.Variant('b', False),
                'Identity': GLib.Variant('s', APP_NAME),
                'DesktopEntry': GLib.Variant('s', DESKTOP_ENTRY),
                'SupportedUriSchemes': GLib.Variant('as', ['file']),
                'SupportedMimeTypes': GLib.Variant(
                    'as', ['audio/mpeg', 'audio/flac', 'audio/ogg',
                           'audio/x-vorbis+ogg', 'audio/opus', 'audio/mp4',
                           'audio/aac', 'audio/x-ms-wma', 'audio/x-wav',
                           'audio/x-aiff', 'audio/x-ape',
                           'audio/x-wavpack', 'audio/x-musepack']),
            }.get(prop)
        if iface == MPRIS_PLAYER:
            if prop == 'Position':
                return GLib.Variant('x', int(app.player.position() * 1e6))
            if prop in ('Rate', 'MinimumRate', 'MaximumRate'):
                return GLib.Variant('d', 1.0)
            if prop == 'CanControl':
                return GLib.Variant('b', True)
            return self.player_props().get(prop)
        return None

    def on_set(self, connection, sender, path, iface, prop, value):
        if iface == MPRIS_PLAYER and prop == 'Volume':
            wanted = int(round(max(0.0, min(1.0, value.get_double())) * 100))
            self.app.change_volume(wanted - self.app.settings['volume'])
            return True
        return prop == 'Rate'      # accept it, politely ignore it

    # ---- telling the desktop when something moved -------------------
    def changed(self):
        """Announce whatever has actually changed since last time.

        Called from the handful of places that change what is playing.
        Sending only the differences keeps the desktop from redrawing
        its menu every second.
        """
        if self.conn is None:
            return
        props = self.player_props()
        moved = {k: v for k, v in props.items()
                 if k not in self.last or self.last[k] != v}
        self.last = props
        if not moved:
            return
        try:
            self.conn.emit_signal(
                None, MPRIS_PATH, 'org.freedesktop.DBus.Properties',
                'PropertiesChanged',
                GLib.Variant.new_tuple(
                    GLib.Variant('s', MPRIS_PLAYER),
                    GLib.Variant('a{sv}', moved),
                    GLib.Variant('as', [])))
        except Exception as err:
            print('MPRIS could not send an update:', err, file=sys.stderr)


class Jukebox(Gtk.Window):
    def __init__(self):
        super().__init__(title=APP_NAME)
        self.settings = load_settings()
        self.pal = palette(self.settings['theme'], self.settings['dark'])
        self.songs = []          # the whole library
        self.queue = []          # songs being played, in order
        self.qpos = -1
        self.current = None
        self.stopped = True
        self.mode = self.settings['tab']
        self.group = None        # (field, value, artist) when inside one
        self.song_sort = self.settings['song_sort']
        self.group_sort = 'name'
        self.shown_songs = []    # songs in the list, in the order shown
        self.dragging = False
        self.restored = False
        self.fitted = False
        self.icons = []          # (image, scale) so icons follow text size
        self.session_active = True
        self.iconified = False

        self.player = Player(self.on_song_finished, self.on_play_error)
        self.mpris = Mpris(self)
        self.player.set_volume(self.settings['volume'])

        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.css,
            Gtk.STYLE_PROVIDER_PRIORITY_USER)

        self.build()
        self.apply_style()
        room_w, room_h = room_for_window()
        w, h = self.settings['window_size']
        # Never open bigger than the screen. A window taller than the
        # desktop hides its own bottom row of buttons, and the window
        # manager will not shrink it past what the contents ask for.
        self.set_default_size(min(max(600, w), room_w),
                              min(max(400, h), room_h))
        if self.settings['maximized']:
            self.maximize()
        self.connect('map-event', self.on_first_map)
        self.connect('delete-event', self.on_close)
        self.connect('key-press-event', self.on_key)
        self.connect('window-state-event', self.on_window_state)
        GLib.timeout_add(200, self.tick)
        GLib.timeout_add_seconds(30, self.autosave)
        self.watch_login_session()

        self.load_cached_library()
        self.start_scan()

    # ------------------------------------------------------------- layout
    def make_icon(self, icon, scale):
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG)
        self.icons.append((img, scale))
        return img

    def icon_button(self, icon, text, handler, scale=1.5, css=None):
        img = self.make_icon(icon, scale)
        label = Gtk.Label(label=text)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.pack_start(img, False, False, 0)
        box.pack_start(label, False, False, 0)
        b = Gtk.Button()
        b.add(box)
        b.get_style_context().add_class('control')
        if css:
            b.get_style_context().add_class(css)
        b.connect('clicked', handler)
        b.icon, b.text = img, label
        return b

    def text_button(self, text, handler):
        b = Gtk.Button(label=text)
        b.connect('clicked', handler)
        return b

    def build(self):
        self.frame = NeonFrame(self)
        self.add(self.frame)
        self.full_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                spacing=10)
        # The last resort, for a screen too small even for the compact
        # layout: the player scrolls instead of pushing its own bottom
        # row of buttons off the edge of the desktop. On a screen with
        # room for the layout, no scrollbar ever appears. It only ever
        # scrolls up and down: the rows of buttons wrap instead, and the
        # text size is kept to what fits across the screen, so there is
        # no sideways scrollbar to cover the buttons along the bottom.
        self.full_scroll = Gtk.ScrolledWindow()
        self.full_scroll.set_policy(Gtk.PolicyType.NEVER,
                                    Gtk.PolicyType.AUTOMATIC)
        self.full_scroll.set_propagate_natural_height(False)
        # A scrollbar, if one is ever needed, gets its own strip. The
        # desktop's default floating scrollbars sit on top of whatever is
        # under them, which was the bottom row of buttons.
        self.full_scroll.set_overlay_scrolling(False)
        self.full_scroll.set_min_content_height(240)
        self.full_scroll.add(self.full_box)
        self.mini_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                spacing=10)
        self.frame.pack_start(self.full_scroll, True, True, 0)
        self.frame.pack_start(self.mini_box, True, True, 0)
        self.frame.set_rail(self.frame.tube)
        self.build_full(self.full_box)
        self.build_mini(self.mini_box)

    def build_full(self, page):
        # Top: logo, now-playing title strip, mini player button
        top = Gtk.Box(spacing=16)
        self.logo = LogoArea(self)
        top.pack_start(self.logo, False, False, 0)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class('card')
        self.now_title = Gtk.Label(label='Nothing playing yet')
        self.now_title.get_style_context().add_class('now-title')
        self.now_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.now_sub = Gtk.Label(label='Pick a song below to start')
        self.now_sub.get_style_context().add_class('now-sub')
        self.now_sub.set_ellipsize(Pango.EllipsizeMode.END)
        card.pack_start(self.now_title, False, False, 0)
        card.pack_start(self.now_sub, False, False, 0)
        top.pack_start(card, True, True, 0)

        mini_btn = self.icon_button('view-restore-symbolic', 'Mini player',
                                    self.on_mini, scale=1.1)
        mini_btn.set_valign(Gtk.Align.CENTER)
        top.pack_start(mini_btn, False, False, 0)
        close_btn = self.icon_button('window-close-symbolic', 'Close',
                                     self.on_close_button, scale=1.1,
                                     css='danger')
        close_btn.set_valign(Gtk.Align.CENTER)
        top.pack_start(close_btn, False, False, 0)
        page.pack_start(top, False, False, 0)

        # Progress
        seek_row = Gtk.Box(spacing=16)
        self.pos_label = Gtk.Label(label='0:00')
        self.len_label = Gtk.Label(label='0:00')
        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,
                                             0, 1, 1)
        self.seek.set_draw_value(False)
        self.seek.set_hexpand(True)
        self.seek.connect('button-press-event', self.on_seek_press)
        self.seek.connect('button-release-event', self.on_seek_release)
        seek_row.pack_start(self.pos_label, False, False, 0)
        seek_row.pack_start(self.seek, True, True, 0)
        seek_row.pack_start(self.len_label, False, False, 0)
        page.pack_start(seek_row, False, False, 0)

        # Big controls
        controls = Gtk.Box(spacing=14)
        controls.set_halign(Gtk.Align.CENTER)
        self.play_btns = []
        prev_btn = self.icon_button('media-skip-backward-symbolic',
                                    'Previous', self.on_prev)
        play_btn = self.icon_button('media-playback-start-symbolic', 'Play',
                                    self.on_play_pause, scale=2.0,
                                    css='accent')
        self.play_btn = play_btn
        self.play_btns.append(play_btn)
        stop_btn = self.icon_button('media-playback-stop-symbolic', 'Stop',
                                    self.on_stop)
        next_btn = self.icon_button('media-skip-forward-symbolic', 'Next',
                                    self.on_next)
        down_btn = self.icon_button('audio-volume-low-symbolic', 'Quieter',
                                    self.on_vol_down)
        up_btn = self.icon_button('audio-volume-high-symbolic', 'Louder',
                                  self.on_vol_up)
        self.vol_labels = [Gtk.Label()]
        self.vol_labels[0].set_width_chars(4)
        for w in (prev_btn, play_btn, stop_btn, next_btn):
            controls.pack_start(w, False, False, 0)
        spacer = Gtk.Box()
        spacer.set_size_request(30, -1)
        controls.pack_start(spacer, False, False, 0)
        for w in (down_btn, self.vol_labels[0], up_btn):
            controls.pack_start(w, False, False, 0)
        page.pack_start(controls, False, False, 0)

        page.pack_start(Gtk.Separator(), False, False, 2)

        # Browse tabs + search
        tabs = WrapRow(10)
        tab_group = Gtk.Box(spacing=10)
        self.tab_buttons = {}
        first = None
        for key, text in (('artists', 'Artists'), ('albums', 'Albums'),
                          ('songs', 'All Songs'), ('genres', 'Genres')):
            b = Gtk.RadioButton.new_with_label_from_widget(first, text)
            b.set_mode(False)  # look like a big button, no dot
            first = first or b
            self.tab_buttons[key] = b
            tab_group.pack_start(b, False, False, 0)
        tabs.add_item(tab_group)
        if self.mode not in self.tab_buttons:
            self.mode = 'artists'
        self.tab_buttons[self.mode].set_active(True)
        for key, b in self.tab_buttons.items():
            b.connect('toggled', self.on_tab, key)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text('Search…')
        self.search.set_hexpand(True)
        self.search.connect('search-changed', lambda *_: self.refresh())
        find_group = Gtk.Box(spacing=10)
        find_group.set_hexpand(True)
        find_group.pack_start(self.search, True, True, 0)
        self.play_all_btn = self.text_button('▶  Play all', self.on_play_all)
        self.play_all_btn.get_style_context().add_class('accent')
        self.shuffle_btn = self.text_button('Shuffle', self.on_shuffle)
        find_group.pack_start(self.play_all_btn, False, False, 0)
        find_group.pack_start(self.shuffle_btn, False, False, 0)
        tabs.add_item(find_group)
        page.pack_start(tabs, False, False, 0)

        # Two side-by-side panels: artists/albums/genres on the left,
        # the songs of the one picked on the right.
        self.split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.split.set_wide_handle(True)
        self.split_set = False
        self.split.connect('size-allocate', self.on_split_allocate)

        self.group_store = Gtk.ListStore(str, str, str, int)
        self.group_view = Gtk.TreeView(model=self.group_store)
        self.group_cols = []
        for i, title in enumerate(('Name', 'Artist', 'Songs')):
            col = self.add_column(self.group_view, title, i, expand=(i < 2))
            col.connect('clicked', self.on_group_header, i)
            self.group_cols.append(col)
        self.group_select = self.group_view.get_selection()
        self.group_select.set_mode(Gtk.SelectionMode.BROWSE)
        self.group_select.connect('changed', self.on_group_selected)
        self.selecting = False
        self.left_panel = self.scrolled(self.group_view)
        self.left_panel.set_size_request(140, -1)
        self.split.pack1(self.left_panel, resize=True, shrink=True)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        bar = Gtk.Box(spacing=8)
        self.list_heading = Gtk.Label(xalign=0)
        self.list_heading.get_style_context().add_class('heading')
        self.list_heading.set_ellipsize(Pango.EllipsizeMode.END)
        bar.pack_start(self.list_heading, True, True, 8)
        self.sort_box = Gtk.Box(spacing=8)
        sort_lbl = Gtk.Label(label='Sort:')
        sort_lbl.get_style_context().add_class('dim')
        self.sort_box.pack_start(sort_lbl, False, False, 4)
        self.sort_buttons = {}
        first = None
        for key, text in (('title', 'Title'), ('artist', 'Artist'),
                          ('album', 'Album'), ('year', 'Year')):
            b = Gtk.RadioButton.new_with_label_from_widget(first, text)
            b.set_mode(False)
            first = first or b
            b.connect('toggled', self.on_sort, key)
            self.sort_buttons[key] = b
            self.sort_box.pack_start(b, False, False, 0)
        bar.pack_end(self.sort_box, False, False, 0)
        right.pack_start(bar, False, False, 0)

        self.song_store = Gtk.ListStore(str, str, str, str, str, int)
        self.song_view = Gtk.TreeView(model=self.song_store)
        self.song_cols = {}
        for i, title in enumerate(('', 'Title', 'Artist', 'Album', 'Time')):
            col = self.add_column(self.song_view, title, i,
                                  expand=(i in (1, 2, 3)))
            key = {1: 'title', 2: 'artist', 3: 'album'}.get(i)
            if key:
                col.connect('clicked', self.on_song_header, key)
            self.song_cols[i] = col
        self.song_view.connect('row-activated', self.on_song_clicked)
        self.song_panel = self.scrolled(self.song_view)
        right.pack_start(self.song_panel, True, True, 0)
        self.split.pack2(right, resize=True, shrink=True)
        page.pack_start(self.split, True, True, 0)

        # Settings along the bottom. They wrap onto a second line when
        # the window is too narrow for one, rather than making the whole
        # player wider than the screen.
        bottom = WrapRow(10)
        text_group = Gtk.Box(spacing=10)
        lbl = Gtk.Label(label='Text:')
        lbl.get_style_context().add_class('dim')
        text_group.pack_start(lbl, False, False, 0)
        text_group.pack_start(self.text_button('Smaller', self.on_font_down),
                              False, False, 0)
        text_group.pack_start(self.text_button('Bigger', self.on_font_up),
                              False, False, 0)
        self.colour_btn = self.text_button('Colours…', self.on_colours)
        self.fade_btn = self.text_button('', self.on_crossfade)
        # The status line takes whatever room is left at the end, and
        # gives way (shortened with …) rather than push buttons around.
        self.status = Gtk.Label(xalign=1)
        self.status.get_style_context().add_class('dim')
        self.status.set_ellipsize(Pango.EllipsizeMode.START)
        self.status.set_width_chars(10)
        self.status.set_hexpand(True)
        for w in (text_group, self.colour_btn, self.fade_btn,
                  self.text_button('Music folder…', self.on_folder),
                  self.status):
            bottom.add_item(w)
        page.pack_start(bottom, False, False, 0)
        self.build_colour_popover()

    def build_mini(self, page):
        # Top line: song name, then Full size and Close
        top = Gtk.Box(spacing=10)
        self.mini_title = Gtk.Label(label='Nothing playing yet', xalign=0)
        self.mini_title.get_style_context().add_class('mini-title')
        self.mini_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.mini_title.set_max_width_chars(20)
        top.pack_start(self.mini_title, True, True, 6)
        full = self.icon_button('view-fullscreen-symbolic', 'Full size',
                                self.on_full, scale=1.0)
        close = self.icon_button('window-close-symbolic', 'Close',
                                 self.on_close_button, scale=1.0,
                                 css='danger')
        top.pack_end(close, False, False, 0)
        top.pack_end(full, False, False, 0)
        page.pack_start(top, False, False, 0)
        # Bottom line: the big playing controls
        row = Gtk.Box(spacing=10)
        row.set_halign(Gtk.Align.CENTER)
        prev = self.icon_button('media-skip-backward-symbolic', 'Previous',
                                self.on_prev, scale=1.2)
        play = self.icon_button('media-playback-start-symbolic', 'Play',
                                self.on_play_pause, scale=1.5, css='accent')
        play.set_size_request(160, -1)
        self.play_btns.append(play)
        nxt = self.icon_button('media-skip-forward-symbolic', 'Next',
                               self.on_next, scale=1.2)
        stop = self.icon_button('media-playback-stop-symbolic', 'Stop',
                                self.on_stop, scale=1.2)
        down = self.icon_button('audio-volume-low-symbolic', 'Quieter',
                                self.on_vol_down, scale=1.2)
        vol = Gtk.Label()
        vol.set_width_chars(4)
        self.vol_labels.append(vol)
        up = self.icon_button('audio-volume-high-symbolic', 'Louder',
                              self.on_vol_up, scale=1.2)
        gap = Gtk.Box()
        gap.set_size_request(16, -1)
        for w in (prev, play, nxt, stop, gap, down, vol, up):
            row.pack_start(w, False, False, 0)
        page.pack_start(row, False, False, 0)
        self.update_volume_label()

    def build_colour_popover(self):
        pop = Gtk.Popover.new(self.colour_btn)
        pop.set_position(Gtk.PositionType.TOP)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(10)
        h = Gtk.Label(label='Colour', xalign=0)
        h.get_style_context().add_class('heading')
        box.pack_start(h, False, False, 0)
        row = Gtk.Box(spacing=10)
        first = None
        self.theme_buttons = {}
        for key, (name, *_rest) in THEMES.items():
            b = Gtk.RadioButton.new_with_label_from_widget(first, name)
            b.set_mode(False)
            first = first or b
            self.theme_buttons[key] = b
            row.pack_start(b, False, False, 0)
        box.pack_start(row, False, False, 0)
        row2 = Gtk.Box(spacing=10)
        self.dark_btn = Gtk.RadioButton.new_with_label_from_widget(
            None, 'Dark')
        self.light_btn = Gtk.RadioButton.new_with_label_from_widget(
            self.dark_btn, 'Light')
        for b in (self.dark_btn, self.light_btn):
            b.set_mode(False)
            row2.pack_start(b, False, False, 0)
        self.neon_btn = Gtk.ToggleButton(label='Neon lights moving')
        row2.pack_start(self.neon_btn, False, False, 30)
        box.pack_start(row2, False, False, 0)
        done = self.text_button('Done', lambda *_: pop.popdown())
        done.set_halign(Gtk.Align.END)
        box.pack_start(done, False, False, 0)
        box.show_all()
        pop.add(box)
        self.colour_pop = pop
        # Set current values, then listen for changes.
        self.theme_buttons[self.settings['theme']].set_active(True)
        (self.dark_btn if self.settings['dark']
         else self.light_btn).set_active(True)
        self.neon_btn.set_active(self.settings['neon'])
        for key, b in self.theme_buttons.items():
            b.connect('toggled', self.on_theme, key)
        self.dark_btn.connect('toggled', self.on_dark)
        self.neon_btn.connect('toggled', self.on_neon)

    def add_column(self, view, title, idx, expand):
        cell = Gtk.CellRendererText()
        cell.set_property('ypad', 8)
        cell.set_property('xpad', 10)
        if expand:  # long names get '…'; short columns show in full
            cell.set_property('ellipsize', Pango.EllipsizeMode.END)
        col = Gtk.TreeViewColumn(title, cell, text=idx)
        col.set_expand(expand)
        col.set_resizable(True)
        col.set_clickable(True)
        view.append_column(col)
        return col

    def scrolled(self, view):
        view.get_style_context().add_class('view')
        view.set_activate_on_single_click(True)  # one click is enough
        view.set_enable_search(False)
        view.set_grid_lines(Gtk.TreeViewGridLines.HORIZONTAL)
        sw = Gtk.ScrolledWindow()
        # Both directions scroll, so a narrow screen slides the columns
        # instead of forcing the whole window wider than the desktop.
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(MIN_LIST_HEIGHT)
        sw.add(view)
        return sw

    def apply_layout(self):
        """Trim the layout to suit the screen this window is on.

        A short screen keeps the big buttons, which are the point of
        BoomerJuke, and gives up the decoration: the jukebox sign, the
        generous gaps, and some of the song list's minimum height.
        """
        _, room = room_for_window(self)
        compact = room < COMPACT_HEIGHT
        self.full_box.set_spacing(4 if compact else 10)
        rows = MIN_LIST_HEIGHT // 2 if compact else MIN_LIST_HEIGHT
        for panel in (self.left_panel, self.song_panel):
            panel.set_min_content_height(rows)
        # set_no_show_all keeps show_all() from putting the sign back.
        self.logo.set_no_show_all(compact)
        if compact:
            self.logo.hide()
        else:
            self.logo.show()

    def apply_style(self):
        size = self.settings['font_size']
        self.pal = palette(self.settings['theme'], self.settings['dark'])
        self.css.load_from_data(make_css(size, self.pal).encode())
        for img, scale in self.icons:
            img.set_pixel_size(int(size * scale * 1.33))
        self.logo.set_text_size(size)
        self.logo.queue_draw()
        # Play stays the widest button, in proportion to the text.
        self.play_btn.set_size_request(max(120, int(size * 8)), -1)
        self.apply_layout()
        self.fade_btn.set_label(
            'Crossfade: %s' % ('%d sec' % self.settings['crossfade']
                               if self.settings['crossfade'] else 'Off'))
        self.frame.set_rail(14 if self.settings['mini']
                            else max(16, int(size * 0.9)))
        self.update_animation()

    # ------------------------------------------------------------ library
    def load_cached_library(self):
        try:
            with open(LIBRARY_FILE) as f:
                data = json.load(f)
            if data.get('root') == self.settings['music_dir']:
                self.songs = data.get('songs', [])
        except (OSError, ValueError):
            pass
        if self.songs:
            self.restore_queue()
        self.refresh()

    def start_scan(self):
        root = self.settings['music_dir']
        if not os.path.isdir(root):
            self.set_status('Music folder not found: %s' % root)
            self.songs = []
            self.refresh()
            return
        self.set_status('Looking for music…')
        old = list(self.songs)

        def progress(n):
            GLib.idle_add(self.set_status, 'Looking for music… %d songs' % n)

        def work():
            songs = scan_library(root, old, progress)
            GLib.idle_add(self.scan_done, root, songs)

        threading.Thread(target=work, daemon=True).start()

    def scan_done(self, root, songs):
        if root != self.settings['music_dir']:
            return False
        by_path = {s['path']: s for s in songs}
        # Keep the queue pointing at the fresh song entries.
        self.queue = [by_path[s['path']] for s in self.queue
                      if s['path'] in by_path]
        if self.current is not None:
            self.current = by_path.get(self.current['path'], self.current)
            if self.current in self.queue:
                self.qpos = self.queue.index(self.current)
        self.songs = songs
        save_json(LIBRARY_FILE, {'root': root, 'songs': songs})
        self.set_status('%d songs' % len(songs))
        self.restore_queue()
        self.refresh()
        return False

    def restore_queue(self):
        """Put back the song that was playing when BoomerJuke was closed."""
        if self.restored:
            return
        self.restored = True
        by_path = {s['path']: s for s in self.songs}
        queue = [by_path[p] for p in self.settings.get('queue', [])
                 if p in by_path]
        qpos = self.settings.get('qpos', -1)
        if not queue or not (0 <= qpos < len(queue)):
            return
        self.queue = queue
        self.qpos = qpos
        self.current = queue[qpos]
        self.player.load(self.current['path'],
                         start=self.settings.get('position', 0.0),
                         paused=True)
        self.stopped = False
        self.show_current()

    def set_status(self, text):
        self.status.set_text(text)
        return False

    # --------------------------------------------------------- list views
    def matches(self, *fields):
        q = self.search.get_text().strip().lower()
        if not q:
            return True
        text = ' '.join(fields).lower()
        return all(word in text for word in q.split())

    GROUP_FIELD = {'artists': 'artist', 'albums': 'album', 'genres': 'genre'}

    def refresh(self):
        if self.mode == 'songs':
            self.left_panel.hide()
            self.group = None
        else:
            self.left_panel.show()
            self.show_groups()
        self.show_songs()

    def searched_songs(self):
        return [s for s in self.songs
                if self.matches(s['title'], s['artist'], s['album'],
                                s['genre'])]

    def show_groups(self):
        field = self.GROUP_FIELD[self.mode]
        groups = {}
        for s in self.searched_songs():
            key = (s[field], s['artist'] if field == 'album' else '')
            groups[key] = groups.get(key, 0) + 1
        rows = [(name, artist, count)
                for (name, artist), count in groups.items()]
        if self.group_sort == 'artist' and field == 'album':
            rows.sort(key=lambda r: (sort_text(r[1]), sort_text(r[0])))
        elif self.group_sort == 'count':
            rows.sort(key=lambda r: (-r[2], sort_text(r[0])))
        else:
            rows.sort(key=lambda r: (sort_text(r[0]), sort_text(r[1])))
        names = {'artists': 'Artist', 'albums': 'Album', 'genres': 'Genre'}
        self.group_cols[0].set_title(names[self.mode])
        self.group_cols[1].set_visible(field == 'album')
        self.selecting = True  # filling the list is not a click
        self.group_store.clear()
        pick = None
        for i, (name, artist, count) in enumerate(rows):
            self.group_store.append(
                [name, artist,
                 '%d song%s' % (count, '' if count == 1 else 's'), count])
            if self.group and (field, name, artist) == self.group:
                pick = i
        if rows:
            if pick is None:
                pick = 0  # nothing picked yet: show the first one
                name, artist, _ = rows[0]
                self.group = (field, name, artist)
                self.song_sort = 'album' if field != 'genre' else 'artist'
            path = Gtk.TreePath(pick)
            self.group_select.select_path(path)
            self.group_view.scroll_to_cell(path, None, False, 0, 0)
        else:
            self.group = None
        self.selecting = False

    def show_songs(self):
        items = self.searched_songs()
        if self.group is not None:
            field, value, artist = self.group
            items = [s for s in items if s[field] == value and
                     (not artist or s['artist'] == artist)]
        elif self.mode != 'songs':
            items = []
        items.sort(key=SONG_SORTS[self.song_sort])
        self.shown_songs = items
        self.song_store.clear()
        for i, s in enumerate(items):
            self.song_store.append([
                '▶' if self.is_current(s) else '', s['title'], s['artist'],
                s['album'], fmt_time(s['length']), i])
        field = self.group[0] if self.group else None
        # No need to repeat the artist or album that is picked on the left.
        self.song_cols[2].set_visible(field not in ('artist',))
        self.song_cols[3].set_visible(field not in ('album',))
        self.play_all_btn.set_sensitive(bool(items))
        self.shuffle_btn.set_sensitive(len(items) > 1)
        self.sort_buttons[self.song_sort].set_active(True)
        n = '%d song%s' % (len(items), '' if len(items) == 1 else 's')
        if not self.songs:
            self.list_heading.set_text('No music found yet')
        elif self.group is not None:
            self.list_heading.set_text('%s — %s' % (self.group[1], n))
        elif self.mode == 'songs':
            self.list_heading.set_text('All songs — %s' % n)
        else:
            self.list_heading.set_text('Nothing matches the search')

    def mark_playing(self):
        for row in self.song_store:
            i = row[5]
            s = self.shown_songs[i] if i < len(self.shown_songs) else None
            row[0] = '▶' if s is not None and self.is_current(s) else ''

    def is_current(self, song):
        return (self.current is not None and
                song['path'] == self.current['path'])

    def on_split_allocate(self, paned, alloc):
        if not self.split_set and alloc.width > 100:
            self.split_set = True
            paned.set_position(int(alloc.width * 0.36))

    # ----------------------------------------------------------- handlers
    def on_tab(self, button, key):
        if not button.get_active():
            return
        self.mode = key
        self.settings['tab'] = key
        self.group = None
        self.song_sort = self.settings['song_sort']
        self.group_sort = 'name'
        self.search.set_text('')
        self.refresh()

    def on_group_selected(self, selection):
        if self.selecting:
            return
        model, it = selection.get_selected()
        if it is None:
            return
        field = self.GROUP_FIELD[self.mode]
        name, artist = model[it][0], model[it][1]
        group = (field, name, artist if field == 'album' else '')
        if group != self.group:
            self.group = group
            self.song_sort = 'album' if field != 'genre' else 'artist'
            self.show_songs()

    def set_song_sort(self, key):
        self.song_sort = key
        if self.group is None:
            self.settings['song_sort'] = key  # remember for All Songs
        self.show_songs()

    def on_sort(self, button, key):
        if button.get_active() and key != self.song_sort:
            self.set_song_sort(key)

    def on_song_header(self, col, key):
        self.set_song_sort(key)

    def on_group_header(self, col, idx):
        self.group_sort = ('name', 'artist', 'count')[idx]
        self.refresh()

    def on_song_clicked(self, view, path, col):
        self.play_list(list(self.shown_songs), self.song_store[path][5])

    def on_play_all(self, *_):
        if self.shown_songs:
            self.play_list(list(self.shown_songs), 0)

    def on_shuffle(self, *_):
        items = list(self.shown_songs)
        random.shuffle(items)
        if items:
            self.play_list(items, 0)

    def play_list(self, items, start):
        self.queue = items
        self.play_index(start)

    def play_index(self, i, fade=0):
        if not (0 <= i < len(self.queue)):
            self.player.stop()
            self.current = None
            self.qpos = -1
            self.stopped = True
            self.now_title.set_text('Finished')
            self.now_sub.set_text('Pick a song below to play more')
            self.mini_title.set_text('Finished')
            self.set_title(APP_NAME)
            self.update_play_button()
            self.mark_playing()
            return False
        self.qpos = i
        self.current = self.queue[i]
        self.stopped = False
        if fade:
            self.player.crossfade_to(self.current['path'], fade)
        else:
            self.player.load(self.current['path'])
        self.show_current()
        return False

    def show_current(self):
        s = self.current
        self.now_title.set_text(s['title'])
        self.now_sub.set_text('%s  ·  %s' % (s['artist'], s['album']))
        self.mini_title.set_text('%s  ·  %s' % (s['title'], s['artist']))
        self.set_title('%s – %s' % (s['title'], APP_NAME))
        self.update_play_button()
        self.mark_playing()

    def on_play_pause(self, *_):
        if self.current is None:
            if self.shown_songs:
                self.play_list(list(self.shown_songs), 0)
            return
        if self.stopped:
            self.play_index(self.qpos)
        elif self.player.playing:
            self.player.pause()
        else:
            self.player.play()
        self.update_play_button()

    def on_stop(self, *_):
        if self.current is None:
            return
        self.player.stop()
        self.stopped = True
        self.update_play_button()

    def update_play_button(self):
        self.mpris.changed()
        playing = self.player.playing
        for b in self.play_btns:
            b.icon.set_from_icon_name(
                'media-playback-pause-symbolic' if playing
                else 'media-playback-start-symbolic', Gtk.IconSize.DIALOG)
            b.text.set_text('Pause' if playing else 'Play')

    def on_next(self, *_):
        if self.current is not None:
            self.play_index(self.qpos + 1)

    def on_prev(self, *_):
        if self.current is None:
            return
        if self.player.position() > 4 or self.qpos == 0:
            self.player.seek(0)  # first press goes back to start of song
        else:
            self.play_index(self.qpos - 1)

    def on_song_finished(self):
        self.play_index(self.qpos + 1)

    def on_play_error(self, message):
        name = os.path.basename(self.current['path']) if self.current else ''
        self.set_status('Could not play %s, skipping' % name)
        print('Playback error:', name, message, file=sys.stderr)
        GLib.idle_add(self.play_index, self.qpos + 1)

    def change_volume(self, delta):
        v = max(0, min(100, self.settings['volume'] + delta))
        self.settings['volume'] = v
        self.player.set_volume(v)
        self.update_volume_label()

    def on_vol_down(self, *_):
        self.change_volume(-10)

    def on_vol_up(self, *_):
        self.change_volume(10)

    def update_volume_label(self):
        self.mpris.changed()
        for lbl in self.vol_labels:
            lbl.set_text('%d%%' % self.settings['volume'])

    def on_seek_press(self, *_):
        self.dragging = True

    def on_seek_release(self, *_):
        self.dragging = False
        if self.current is not None and not self.stopped:
            self.player.seek(self.seek.get_value())
            self.mpris.changed()

    def tick(self):
        if self.current is not None and not self.stopped:
            dur = self.player.duration() or self.current.get('length') or 0
            pos = self.player.position()
            if not self.dragging:
                if dur > 0:
                    self.seek.set_range(0, dur)
                    self.seek.set_value(min(pos, dur))
                self.pos_label.set_text(fmt_time(pos))
                self.len_label.set_text(fmt_time(dur))
            # Start the next song early so the two blend together.
            xf = self.settings['crossfade']
            if (xf and self.player.playing and not self.player.fading
                    and self.qpos + 1 < len(self.queue)
                    and dur > xf * 2 and pos > 1 and dur - pos <= xf):
                self.play_index(self.qpos + 1, fade=xf)
        else:
            self.seek.set_value(0)
            self.pos_label.set_text('0:00')
            if self.current is None:
                self.len_label.set_text('0:00')
        return True

    def on_first_map(self, *_):
        # Fit to the screen the window actually opened on, which is only
        # knowable once it is on one.
        if not self.fitted:
            self.fitted = True
            GLib.idle_add(self.fit_to_screen)
        return False

    def fits_screen(self):
        """Whether the whole player fits the screen at this text size.

        None if there is nothing to measure yet. The neon rail's border
        counts too: the player sits inside it.
        """
        room_w, room_h = room_for_window(self)
        edge = 2 * self.frame.margin
        need_w = self.full_box.get_preferred_width()[0]
        if not need_w:
            return None
        # The rows of buttons wrap when narrow, so how tall the player is
        # depends on how wide it can be.
        width = max(need_w, room_w - edge)
        need_h = self.full_box.get_preferred_height_for_width(width)[0]
        return need_w + edge <= room_w and need_h + edge <= room_h

    def fit_to_screen(self):
        """Shrink the text until the whole player fits this screen.

        Every row grows with the text size, so the text size is what
        decides whether the bottom row of buttons can be reached at all.
        This only ever makes text smaller, and only when it must, so a
        size that fits is always left alone. GTK only re-measures the
        new size on its next pass, so each step is a fresh call.
        """
        if self.settings['mini']:
            return False
        fits = self.fits_screen()
        if fits is False and self.settings['font_size'] > MIN_FONT:
            self.change_font(-2)
            GLib.timeout_add(60, self.fit_to_screen)
            return False
        room_w, room_h = room_for_window(self)
        width, height = self.get_size()
        if width > room_w or height > room_h:
            self.resize(min(width, room_w), min(height, room_h))
        return False

    def change_font(self, delta):
        self.settings['font_size'] = max(
            MIN_FONT, min(MAX_FONT, self.settings['font_size'] + delta))
        self.apply_style()

    def on_font_up(self, *_):
        if self.settings['font_size'] >= MAX_FONT:
            return
        self.change_font(2)
        GLib.timeout_add(60, self.check_bigger)

    def check_bigger(self):
        # Bigger stops at the biggest text that still fits, so it can
        # never push the buttons along the bottom off the screen.
        if self.fits_screen() is False and \
                self.settings['font_size'] > MIN_FONT:
            self.change_font(-2)
            self.set_status('That is the biggest text that fits this screen')
        return False

    def on_font_down(self, *_):
        self.change_font(-2)

    def on_colours(self, *_):
        self.colour_pop.popup()

    def on_theme(self, button, key):
        if button.get_active():
            self.settings['theme'] = key
            self.apply_style()
            self.frame.queue_draw()

    def on_dark(self, button):
        self.settings['dark'] = button.get_active()
        self.apply_style()
        self.frame.queue_draw()

    def on_neon(self, button):
        self.settings['neon'] = button.get_active()
        self.apply_style()

    def on_crossfade(self, *_):
        i = CROSSFADE_CHOICES.index(self.settings['crossfade'])
        self.settings['crossfade'] = \
            CROSSFADE_CHOICES[(i + 1) % len(CROSSFADE_CHOICES)]
        self.apply_style()

    def on_mini(self, *_):
        self.settings['mini'] = True
        self.full_scroll.hide()
        self.mini_box.show_all()
        self.unmaximize()
        self.set_keep_above(True)  # stays in front of other windows
        self.apply_style()
        self.resize(1, 1)  # shrink to fit the mini player

    def on_full(self, *_):
        self.settings['mini'] = False
        self.set_keep_above(False)
        self.mini_box.hide()
        self.full_scroll.show_all()
        self.refresh()
        self.apply_style()
        room_w, room_h = room_for_window(self)
        w, h = self.settings['window_size']
        self.resize(min(max(600, w), room_w), min(max(400, h), room_h))
        if self.settings['maximized']:
            self.maximize()
        GLib.idle_add(self.fit_to_screen)

    def update_animation(self):
        # The neon lights only move while someone can see them: not when
        # the window is minimised or another person's login is on screen.
        self.frame.animate(self.settings['neon'] and self.session_active
                           and not self.iconified)

    def watch_login_session(self):
        """Notice when someone switches to another user's login, so
        BoomerJuke can pause and go quiet until this login comes back."""
        try:
            self.login = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SYSTEM, Gio.DBusProxyFlags.NONE, None,
                'org.freedesktop.login1', '/org/freedesktop/login1/session/auto',
                'org.freedesktop.login1.Session', None)
        except GLib.Error as e:
            print('Cannot watch login session:', e.message, file=sys.stderr)
            self.login = None
            return
        GLib.timeout_add_seconds(3, self.check_session)

    def check_session(self):
        try:
            v = self.login.call_sync(
                'org.freedesktop.DBus.Properties.Get',
                GLib.Variant('(ss)', ('org.freedesktop.login1.Session',
                                      'Active')),
                Gio.DBusCallFlags.NONE, 1000, None)
            active = bool(v.unpack()[0])
        except GLib.Error:
            return True
        if active != self.session_active:
            self.set_session_active(active)
        return True

    def set_session_active(self, active):
        self.session_active = active
        if not active:
            if self.player.playing:
                self.player.pause()
                self.update_play_button()
            self.save_settings()
            self.set_status('Paused while someone else is using the computer')
        else:
            self.set_status('%d songs' % len(self.songs))
        self.update_animation()

    def on_window_state(self, widget, event):
        iconified = Gdk.WindowState.ICONIFIED
        self.iconified = bool(event.new_window_state & iconified)
        self.update_animation()
        if (event.changed_mask & iconified and
                event.new_window_state & iconified and
                not self.settings['mini']):
            # Minimising the big player turns it into the mini player.
            # Minimising the mini player hides it as usual.
            GLib.idle_add(self.deiconify)
            GLib.idle_add(self.on_mini)
            return False
        if not self.settings['mini']:
            self.settings['maximized'] = bool(
                event.new_window_state & Gdk.WindowState.MAXIMIZED)
        return False

    def on_folder(self, *_):
        dlg = Gtk.FileChooserDialog(
            title='Choose the folder that holds your music', parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER)
        dlg.add_buttons('Cancel', Gtk.ResponseType.CANCEL,
                        'Use this folder', Gtk.ResponseType.OK)
        dlg.set_current_folder(self.settings['music_dir']
                               if os.path.isdir(self.settings['music_dir'])
                               else os.path.expanduser('~'))
        dlg.set_default_size(1000, 700)
        if dlg.run() == Gtk.ResponseType.OK and dlg.get_filename():
            self.settings['music_dir'] = dlg.get_filename()
            self.save_settings()
            self.songs = []
            self.group = None
            self.refresh()
            self.start_scan()
        dlg.destroy()

    def on_key(self, widget, event):
        if self.search.has_focus():
            if event.keyval == Gdk.KEY_Escape:
                self.search.set_text('')
                self.song_view.grab_focus()
                return True
            return False
        if event.keyval == Gdk.KEY_space:
            self.on_play_pause()
            return True
        return False

    def save_settings(self):
        s = self.settings
        if not s['mini'] and not s['maximized']:
            s['window_size'] = list(self.get_size())
        s['queue'] = [x['path'] for x in self.queue]
        s['qpos'] = self.qpos
        s['position'] = self.player.position() if self.current else 0.0
        save_json(SETTINGS_FILE, s)

    def autosave(self):
        self.save_settings()  # in case the computer is switched off
        return True

    def on_close_button(self, *_):
        self.on_close()
        self.destroy()

    def on_close(self, *_):
        self.save_settings()
        self.player.stop()
        Gtk.main_quit()
        return False


def main():
    Gst.init(None)
    GLib.set_application_name(APP_NAME)
    GLib.set_prgname('boomerjuke')
    win = Jukebox()
    win.show_all()
    win.refresh()  # hide the buttons that don't apply yet
    if win.settings['mini']:
        win.on_mini()
    else:
        win.mini_box.hide()
    Gtk.main()


if __name__ == '__main__':
    main()
