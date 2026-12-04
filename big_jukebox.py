#!/usr/bin/python3
"""Big Jukebox: a simple music player with very large text and buttons.

Plays the music stored on this computer. Built on GTK 3 and GStreamer,
which Linux Mint already ships with.
"""
import json
import os
import re
import sys
import threading

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('Gst', '1.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, GLib, Gst, Gtk, Pango  # noqa: E402

try:
    import mutagen
except ImportError:  # still works without it, using file and folder names
    mutagen = None

APP_NAME = 'Big Jukebox'
CONFIG_DIR = os.path.join(GLib.get_user_config_dir(), 'big-jukebox')
CACHE_DIR = os.path.join(GLib.get_user_cache_dir(), 'big-jukebox')
SETTINGS_FILE = os.path.join(CONFIG_DIR, 'settings.json')
LIBRARY_FILE = os.path.join(CACHE_DIR, 'library.json')
AUDIO_EXT = {'.mp3', '.flac', '.ogg', '.oga', '.opus', '.m4a', '.aac',
             '.wma', '.wav', '.aif', '.aiff', '.ape', '.wv', '.mpc'}
MIN_FONT, MAX_FONT = 14, 48
UNKNOWN_ARTIST = 'Unknown Artist'
UNKNOWN_ALBUM = 'Unknown Album'
UNKNOWN_GENRE = 'No Genre'


# ---------------------------------------------------------------- settings

def default_music_dir():
    d = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_MUSIC)
    return d or os.path.expanduser('~/Music')


def default_font_size():
    # First run only: pick a size that fits the screen. Changeable in the app.
    try:
        display = Gdk.Display.get_default()
        geo = display.get_monitor(0).get_geometry()
        if geo.height < 900:
            return 18
        if geo.height < 1200:
            return 22
        return 26
    except Exception:
        return 22


def load_settings():
    s = {'music_dir': default_music_dir(), 'font_size': default_font_size(),
         'volume': 70, 'dark': True}
    try:
        with open(SETTINGS_FILE) as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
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

class Player:
    def __init__(self, on_finished, on_error):
        self.on_finished = on_finished
        self.on_error = on_error
        self.pb = Gst.ElementFactory.make('playbin', 'player')
        if self.pb is None:
            raise RuntimeError('GStreamer playbin is missing')
        fakesink = Gst.ElementFactory.make('fakesink', 'novideo')
        if fakesink is not None:
            self.pb.set_property('video-sink', fakesink)  # ignore cover art
        bus = self.pb.get_bus()
        bus.add_signal_watch()
        bus.connect('message', self._on_message)
        self.playing = False

    def _on_message(self, bus, msg):
        if msg.type == Gst.MessageType.EOS:
            self.on_finished()
        elif msg.type == Gst.MessageType.ERROR:
            err, _dbg = msg.parse_error()
            self.on_error(str(err))

    def load(self, path):
        self.pb.set_state(Gst.State.NULL)
        self.pb.set_property('uri', Gst.filename_to_uri(path))
        self.play()

    def play(self):
        self.pb.set_state(Gst.State.PLAYING)
        self.playing = True

    def pause(self):
        self.pb.set_state(Gst.State.PAUSED)
        self.playing = False

    def stop(self):
        self.pb.set_state(Gst.State.NULL)
        self.playing = False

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

    def set_volume(self, percent):
        # Cubic curve so each step sounds like an even change.
        self.pb.set_property('volume', (max(0, min(100, percent)) / 100.0) ** 3)


# ------------------------------------------------------------------ window

def make_css(size, dark):
    if dark:
        bg, fg, panel, edge = '#11161c', '#ffffff', '#26303b', '#55606b'
        accent, on_accent, dim = '#ffd21f', '#000000', '#c8d0d8'
    else:
        bg, fg, panel, edge = '#ffffff', '#000000', '#e6e9ee', '#8a929b'
        accent, on_accent, dim = '#0b4bb3', '#ffffff', '#333333'
    big = int(size * 1.6)
    mid = int(size * 1.1)
    small = max(MIN_FONT - 2, int(size * 0.8))
    return f"""
    * {{ font-size: {size}pt; }}
    window, dialog, .page {{ background-color: {bg}; color: {fg}; }}
    label {{ color: {fg}; }}
    .now-title {{ font-size: {big}pt; font-weight: bold; }}
    .now-sub {{ font-size: {mid}pt; color: {dim}; }}
    .dim {{ color: {dim}; }}
    .heading {{ font-weight: bold; }}
    button {{
        background-image: none; background-color: {panel}; color: {fg};
        border: 3px solid {edge}; border-radius: 16px;
        padding: 8px 18px; box-shadow: none; text-shadow: none;
    }}
    button label {{ color: {fg}; }}
    button image {{ color: {fg}; }}
    button:hover {{ border-color: {accent}; }}
    button:checked, button.accent {{
        background-color: {accent}; border-color: {accent};
    }}
    button:checked label, button.accent label,
    button:checked image, button.accent image {{ color: {on_accent}; }}
    button.control {{ padding: 10px 26px; }}
    entry {{
        background-image: none; background-color: {panel}; color: {fg};
        border: 3px solid {edge}; border-radius: 16px; padding: 8px 14px;
        caret-color: {fg};
    }}
    entry image {{ color: {fg}; }}
    treeview.view {{ background-color: {bg}; color: {fg}; }}
    treeview.view:selected {{ background-color: {accent}; color: {on_accent}; }}
    treeview.view header button {{
        font-size: {small}pt; font-weight: bold; border-radius: 0;
        border-width: 0 0 3px 0; padding: 4px 12px;
    }}
    treeview.view header button label {{ font-size: {small}pt; }}
    scale trough {{
        min-height: {max(14, size // 2)}px; border-radius: 12px;
        background-color: {panel}; border: 2px solid {edge};
    }}
    scale highlight {{ background-color: {accent}; border-radius: 12px; }}
    scale slider {{
        min-width: {size * 2}px; min-height: {size * 2}px;
        background-image: none; background-color: {fg};
        border: 3px solid {bg}; border-radius: 50%;
    }}
    scrollbar slider {{ min-width: {max(16, size // 2)}px; min-height: 60px;
                        background-color: {edge}; }}
    separator {{ background-color: {edge}; min-height: 3px; }}
    """


class Jukebox(Gtk.Window):
    def __init__(self):
        super().__init__(title=APP_NAME)
        self.settings = load_settings()
        self.songs = []          # the whole library
        self.queue = []          # list of song dicts being played in order
        self.qpos = -1
        self.current = None
        self.mode = 'artists'    # which tab: artists, albums, songs, genres
        self.group = None        # (field, value) when looking inside one
        self.song_sort = 'title'
        self.group_sort = 'name'
        self.shown_songs = []    # songs in the list, in the order shown
        self.dragging = False
        self.icons = []          # (image, scale) so icons follow text size

        self.player = Player(self.on_song_finished, self.on_play_error)
        self.player.set_volume(self.settings['volume'])

        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), self.css,
            Gtk.STYLE_PROVIDER_PRIORITY_USER)

        self.build()
        self.apply_style()
        self.set_default_size(1280, 900)
        self.maximize()
        self.connect('destroy', self.on_quit)
        self.connect('key-press-event', self.on_key)
        GLib.timeout_add(500, self.tick)

        self.load_cached_library()
        self.start_scan()

    # ------------------------------------------------------------- layout
    def icon_button(self, icon, text, handler, scale=1.6, css=None):
        img = Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG)
        self.icons.append((img, scale))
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
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.get_style_context().add_class('page')
        page.set_border_width(18)
        self.add(page)

        # Now playing
        self.now_title = Gtk.Label(label='Nothing playing yet', xalign=0)
        self.now_title.get_style_context().add_class('now-title')
        self.now_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.now_sub = Gtk.Label(label='Pick a song below to start', xalign=0)
        self.now_sub.get_style_context().add_class('now-sub')
        self.now_sub.set_ellipsize(Pango.EllipsizeMode.END)
        page.pack_start(self.now_title, False, False, 0)
        page.pack_start(self.now_sub, False, False, 0)

        # Progress
        seek_row = Gtk.Box(spacing=16)
        self.pos_label = Gtk.Label(label='0:00')
        self.len_label = Gtk.Label(label='0:00')
        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.seek.set_draw_value(False)
        self.seek.set_hexpand(True)
        self.seek.connect('button-press-event', self.on_seek_press)
        self.seek.connect('button-release-event', self.on_seek_release)
        seek_row.pack_start(self.pos_label, False, False, 0)
        seek_row.pack_start(self.seek, True, True, 0)
        seek_row.pack_start(self.len_label, False, False, 0)
        page.pack_start(seek_row, False, False, 0)

        # Big controls
        controls = Gtk.Box(spacing=18)
        controls.set_halign(Gtk.Align.CENTER)
        self.prev_btn = self.icon_button('media-skip-backward-symbolic',
                                         'Previous', self.on_prev)
        self.play_btn = self.icon_button('media-playback-start-symbolic',
                                         'Play', self.on_play_pause,
                                         scale=2.2, css='accent')
        self.play_btn.set_size_request(260, -1)
        self.next_btn = self.icon_button('media-skip-forward-symbolic',
                                         'Next', self.on_next)
        self.down_btn = self.icon_button('audio-volume-low-symbolic',
                                         'Quieter', self.on_vol_down)
        self.up_btn = self.icon_button('audio-volume-high-symbolic',
                                       'Louder', self.on_vol_up)
        self.vol_label = Gtk.Label()
        self.vol_label.set_width_chars(5)
        for w in (self.prev_btn, self.play_btn, self.next_btn):
            controls.pack_start(w, False, False, 0)
        spacer = Gtk.Box()
        spacer.set_size_request(50, -1)
        controls.pack_start(spacer, False, False, 0)
        for w in (self.down_btn, self.vol_label, self.up_btn):
            controls.pack_start(w, False, False, 0)
        page.pack_start(controls, False, False, 0)
        self.update_volume_label()

        page.pack_start(Gtk.Separator(), False, False, 4)

        # Browse tabs + search
        tabs = Gtk.Box(spacing=10)
        self.tab_buttons = {}
        first = None
        for key, text in (('artists', 'Artists'), ('albums', 'Albums'),
                          ('songs', 'All Songs'), ('genres', 'Genres')):
            b = Gtk.RadioButton.new_with_label_from_widget(first, text)
            b.set_mode(False)  # look like a big button, no dot
            first = first or b
            b.connect('toggled', self.on_tab, key)
            self.tab_buttons[key] = b
            tabs.pack_start(b, False, False, 0)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text('Search…')
        self.search.set_hexpand(True)
        self.search.connect('search-changed', lambda *_: self.refresh())
        tabs.pack_start(self.search, True, True, 8)
        page.pack_start(tabs, False, False, 0)

        # Bar above the list: back / heading / play all / sort buttons
        bar = Gtk.Box(spacing=10)
        self.back_btn = self.text_button('◀  Back', self.on_back)
        self.list_heading = Gtk.Label(xalign=0)
        self.list_heading.get_style_context().add_class('heading')
        self.list_heading.set_ellipsize(Pango.EllipsizeMode.END)
        self.play_all_btn = self.text_button('▶  Play all', self.on_play_all)
        self.play_all_btn.get_style_context().add_class('accent')
        self.shuffle_btn = self.text_button('Shuffle', self.on_shuffle)
        bar.pack_start(self.back_btn, False, False, 0)
        bar.pack_start(self.list_heading, True, True, 6)
        self.sort_box = Gtk.Box(spacing=8)
        sort_lbl = Gtk.Label(label='Sort by:')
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
        bar.pack_end(self.shuffle_btn, False, False, 0)
        bar.pack_end(self.play_all_btn, False, False, 0)
        bar.pack_end(self.sort_box, False, False, 12)
        page.pack_start(bar, False, False, 0)

        # The two list views
        self.stack = Gtk.Stack()
        self.group_store = Gtk.ListStore(str, str, str, int)
        self.group_view = Gtk.TreeView(model=self.group_store)
        self.group_cols = []
        for i, title in enumerate(('Name', 'Artist', 'Songs')):
            col = self.add_column(self.group_view, title, i, expand=(i < 2))
            col.connect('clicked', self.on_group_header, i)
            self.group_cols.append(col)
        self.group_view.connect('row-activated', self.on_group_clicked)
        self.stack.add_named(self.scrolled(self.group_view), 'groups')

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
        self.stack.add_named(self.scrolled(self.song_view), 'songs')
        page.pack_start(self.stack, True, True, 0)

        # Settings along the bottom
        bottom = Gtk.Box(spacing=10)
        lbl = Gtk.Label(label='Text size:')
        lbl.get_style_context().add_class('dim')
        bottom.pack_start(lbl, False, False, 0)
        bottom.pack_start(self.text_button('Smaller', self.on_font_down),
                          False, False, 0)
        bottom.pack_start(self.text_button('Bigger', self.on_font_up),
                          False, False, 0)
        self.colour_btn = self.text_button('', self.on_colours)
        bottom.pack_start(self.colour_btn, False, False, 16)
        self.status = Gtk.Label(xalign=1)
        self.status.get_style_context().add_class('dim')
        self.status.set_ellipsize(Pango.EllipsizeMode.START)
        bottom.pack_end(self.text_button('Music folder…', self.on_folder),
                        False, False, 0)
        bottom.pack_end(self.status, True, True, 10)
        page.pack_start(bottom, False, False, 0)

    def add_column(self, view, title, idx, expand):
        cell = Gtk.CellRendererText()
        cell.set_property('ypad', 10)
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
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.add(view)
        return sw

    def apply_style(self):
        size = self.settings['font_size']
        self.css.load_from_data(
            make_css(size, self.settings['dark']).encode())
        for img, scale in self.icons:
            img.set_pixel_size(int(size * scale * 1.33))
        self.colour_btn.set_label(
            'Light colours' if self.settings['dark'] else 'Dark colours')

    # ------------------------------------------------------------ library
    def load_cached_library(self):
        try:
            with open(LIBRARY_FILE) as f:
                data = json.load(f)
            if data.get('root') == self.settings['music_dir']:
                self.songs = data.get('songs', [])
        except (OSError, ValueError):
            pass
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
        self.songs = songs
        save_json(LIBRARY_FILE, {'root': root, 'songs': songs})
        self.set_status('%d songs in %s' % (len(songs), root))
        self.refresh()
        return False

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

    def refresh(self):
        if self.mode == 'songs' or self.group is not None:
            self.show_songs()
        else:
            self.show_groups()

    def show_groups(self):
        field = {'artists': 'artist', 'albums': 'album',
                 'genres': 'genre'}[self.mode]
        groups = {}
        for s in self.songs:
            key = (s[field], s['artist']) if field == 'album' else (s[field], '')
            g = groups.setdefault(key, [0, set()])
            g[0] += 1
        rows = []
        for (name, artist), (count, _) in groups.items():
            if self.matches(name, artist):
                rows.append((name, artist, count))
        if self.group_sort == 'artist' and field == 'album':
            rows.sort(key=lambda r: (sort_text(r[1]), sort_text(r[0])))
        elif self.group_sort == 'count':
            rows.sort(key=lambda r: (-r[2], sort_text(r[0])))
        else:
            rows.sort(key=lambda r: (sort_text(r[0]), sort_text(r[1])))
        self.group_store.clear()
        for name, artist, count in rows:
            self.group_store.append(
                [name, artist, '%d song%s' % (count, '' if count == 1 else 's'),
                 count])
        names = {'artists': 'Artist', 'albums': 'Album', 'genres': 'Genre'}
        self.group_cols[0].set_title(names[self.mode])
        self.group_cols[1].set_visible(field == 'album')
        self.stack.set_visible_child_name('groups')
        self.back_btn.hide()
        self.sort_box.hide()
        self.play_all_btn.hide()
        self.shuffle_btn.hide()
        what = {'artists': 'artists', 'albums': 'albums',
                'genres': 'genres'}[self.mode]
        if not self.songs:
            self.list_heading.set_text('No music found yet')
        else:
            self.list_heading.set_text('%d %s — click one to see its songs'
                                       % (len(rows), what))

    def show_songs(self):
        if self.group is not None:
            field, value, artist = self.group
            items = [s for s in self.songs if s[field] == value and
                     (not artist or s['artist'] == artist)]
        else:
            items = self.songs
        items = [s for s in items
                 if self.matches(s['title'], s['artist'], s['album'],
                                 s['genre'])]
        items.sort(key=SONG_SORTS[self.song_sort])
        self.shown_songs = items
        self.song_store.clear()
        for i, s in enumerate(items):
            self.song_store.append([
                '▶' if s is self.current else '', s['title'], s['artist'],
                s['album'], fmt_time(s['length']), i])
        self.stack.set_visible_child_name('songs')
        self.back_btn.set_visible(self.group is not None)
        self.sort_box.show()
        self.play_all_btn.set_visible(bool(items))
        self.shuffle_btn.set_visible(len(items) > 1)
        self.sort_buttons[self.song_sort].set_active(True)
        n = '%d song%s' % (len(items), '' if len(items) == 1 else 's')
        if self.group is not None:
            field, value, artist = self.group
            if field == 'album' and artist:
                self.list_heading.set_text('%s  (%s) — %s' % (value, artist, n))
            else:
                self.list_heading.set_text('%s — %s' % (value, n))
        else:
            self.list_heading.set_text(n if self.songs else
                                       'No music found yet')

    def mark_playing(self):
        for row in self.song_store:
            s = self.shown_songs[row[5]] if row[5] < len(self.shown_songs) else None
            row[0] = '▶' if s is not None and s is self.current else ''

    # ----------------------------------------------------------- handlers
    def on_tab(self, button, key):
        if not button.get_active():
            return
        self.mode = key
        self.group = None
        self.group_sort = 'name'
        self.song_sort = 'title'
        self.search.set_text('')
        self.refresh()

    def on_group_clicked(self, view, path, col):
        row = self.group_store[path]
        field = {'artists': 'artist', 'albums': 'album',
                 'genres': 'genre'}[self.mode]
        self.group = (field, row[0], row[1] if field == 'album' else '')
        self.song_sort = 'album' if field != 'genre' else 'artist'
        self.search.set_text('')
        self.refresh()

    def on_back(self, *_):
        self.group = None
        self.search.set_text('')
        self.refresh()

    def on_sort(self, button, key):
        if button.get_active() and key != self.song_sort:
            self.song_sort = key
            self.refresh()

    def on_song_header(self, col, key):
        self.song_sort = key
        self.refresh()

    def on_group_header(self, col, idx):
        self.group_sort = ('name', 'artist', 'count')[idx]
        self.refresh()

    def on_song_clicked(self, view, path, col):
        idx = self.song_store[path][5]
        self.play_list(list(self.shown_songs), idx)

    def on_play_all(self, *_):
        if self.shown_songs:
            self.play_list(list(self.shown_songs), 0)

    def on_shuffle(self, *_):
        import random
        items = list(self.shown_songs)
        random.shuffle(items)
        if items:
            self.play_list(items, 0)

    def play_list(self, items, start):
        self.queue = items
        self.play_index(start)

    def play_index(self, i):
        if not (0 <= i < len(self.queue)):
            self.player.stop()
            self.current = None
            self.qpos = -1
            self.now_title.set_text('Finished')
            self.now_sub.set_text('Pick a song below to play more')
            self.update_play_button()
            self.mark_playing()
            return
        self.qpos = i
        self.current = self.queue[i]
        s = self.current
        self.player.load(s['path'])
        self.now_title.set_text(s['title'])
        self.now_sub.set_text('%s  ·  %s' % (s['artist'], s['album']))
        self.set_title('%s – %s' % (s['title'], APP_NAME))
        self.update_play_button()
        self.mark_playing()

    def on_play_pause(self, *_):
        if self.current is None:
            if self.shown_songs:
                self.play_list(list(self.shown_songs), 0)
            return
        if self.player.playing:
            self.player.pause()
        else:
            self.player.play()
        self.update_play_button()

    def update_play_button(self):
        playing = self.player.playing
        self.play_btn.icon.set_from_icon_name(
            'media-playback-pause-symbolic' if playing
            else 'media-playback-start-symbolic', Gtk.IconSize.DIALOG)
        self.play_btn.text.set_text('Pause' if playing else 'Play')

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
        save_json(SETTINGS_FILE, self.settings)

    def on_vol_down(self, *_):
        self.change_volume(-10)

    def on_vol_up(self, *_):
        self.change_volume(10)

    def update_volume_label(self):
        self.vol_label.set_text('%d%%' % self.settings['volume'])

    def on_seek_press(self, *_):
        self.dragging = True

    def on_seek_release(self, *_):
        self.dragging = False
        if self.current is not None:
            self.player.seek(self.seek.get_value())

    def tick(self):
        if self.current is not None and not self.dragging:
            dur = self.player.duration() or self.current.get('length') or 0
            pos = self.player.position()
            if dur > 0:
                self.seek.set_range(0, dur)
                self.seek.set_value(min(pos, dur))
            self.pos_label.set_text(fmt_time(pos))
            self.len_label.set_text(fmt_time(dur))
        elif self.current is None:
            self.seek.set_value(0)
            self.pos_label.set_text('0:00')
            self.len_label.set_text('0:00')
        return True

    def change_font(self, delta):
        self.settings['font_size'] = max(
            MIN_FONT, min(MAX_FONT, self.settings['font_size'] + delta))
        self.apply_style()
        save_json(SETTINGS_FILE, self.settings)

    def on_font_up(self, *_):
        self.change_font(2)

    def on_font_down(self, *_):
        self.change_font(-2)

    def on_colours(self, *_):
        self.settings['dark'] = not self.settings['dark']
        self.apply_style()
        save_json(SETTINGS_FILE, self.settings)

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
            save_json(SETTINGS_FILE, self.settings)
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

    def on_quit(self, *_):
        self.player.stop()
        save_json(SETTINGS_FILE, self.settings)
        Gtk.main_quit()


def main():
    Gst.init(None)
    GLib.set_application_name(APP_NAME)
    win = Jukebox()
    win.show_all()
    win.refresh()  # hide the buttons that don't apply yet
    Gtk.main()


if __name__ == '__main__':
    main()
