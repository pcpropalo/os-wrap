#!/usr/bin/env python3
# os-wrap — bubblewrap app isolation launcher v26.12-alpha
# https://github.com/pcpropalo/os-wrap
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: 2026 pcpropalo
# Developed with AI tools
# deps: bubblewrap gtk3 python-gobject xdg-terminal-exec
# Usage: os-wrap.py with no arguments - GUI launcher; os-wrap.py [<app_name> [args]]


import os
import re
import sys
import json
import shlex
import shutil
import subprocess

try:
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk, Gdk, GLib, Pango
    HAVE_GTK = True
except Exception:
    HAVE_GTK = False

# === Settings (edit by hand) ===
ISOLATE_DIR = "/opt/Isolate"                   # isolator working directories
APPS_DIR = os.path.join(ISOLATE_DIR, "Apps")   # app symlinks/files
DATA_DIR = os.path.join(ISOLATE_DIR, "Data")   # per-app HOME directories
SHARE_DIR = os.path.join(ISOLATE_DIR, "Share") # shared exchange folder
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "os-wrap_config.json")

WINDOW_RATIO = (0.3, 0.8)    # launcher window — fractions of the screen: width, height
TOAST_FONT = 13               # toast font size, px
TOAST_TIMEOUT = 2000          # toast display time, ms

# an app target outside these prefixes is mounted into the sandbox separately
BOUND_PREFIXES = ('/usr/', '/bin/', '/sbin/', '/lib/', '/lib64/', '/lib32/', '/etc/', '/opt/')

EXTENSIONS = ('.appimage', '.run', '.bin', '.sh', '.py', '.exe', '.desktop')
PLATFORM_TOKENS = {'x86_64', 'amd64', 'arm64', 'aarch64', 'i386', 'i686', 'x86',
                   'linux', 'portable', 'static', 'win64'}

# === Config handling ===
def clean_name(path):
    base = os.path.basename(path.rstrip('/')) or 'app'
    while True:
        stem, ext = os.path.splitext(base)
        if stem and ext.lower() in EXTENSIONS:
            base = stem
        else:
            break
    parts = []
    for token in re.split(r'[-_.+]', base):
        if not token:
            continue
        if re.fullmatch(r'v?\d+(\.\d+)*', token.lower()) or token.lower() in PLATFORM_TOKENS:
            break
        parts.append(token)
    return '-'.join(parts) or base

def sanitize_name(text):
    name = re.sub(r'[/\\\s]+', '-', text.strip()).strip('.')
    return name

def load_config():
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            config = json.load(f)
    except Exception:
        config = {}
    if not isinstance(config.get('apps'), dict):
        config['apps'] = {}
    return config

def save_config(config):
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def default_entry(name, target=''):
    return {'target': target, 'term': False, 'folders': [], 'gui': True, 'net': True, 'args': ''}

def app_entry(config, name, target=''):
    entry = config['apps'].get(name)
    if not isinstance(entry, dict):
        entry = default_entry(name, target)
        config['apps'][name] = entry
    entry.setdefault('target', target)
    entry.setdefault('term', False)
    if not isinstance(entry.get('folders'), list):
        entry['folders'] = []
    if not isinstance(entry.get('args'), str):
        entry['args'] = ''
    for key in ('command', 'root'):
        entry.pop(key, None)
    return entry

def split_args(text): # launch args from the config are split by shell rules; None — an unclosed quote
    try:
        return shlex.split(text)
    except ValueError:
        return None

def entry_args(entry):
    text = entry.get('args', '')
    if not isinstance(text, str) or not text.strip():
        return []
    return split_args(text)

# === Directories ===
def terminal_command(argv):
    exec_xdg = shutil.which('xdg-terminal-exec')
    if exec_xdg:
        return [exec_xdg] + list(argv)
    pref = shlex.split(os.environ.get('TERMINAL', ''))
    if pref and shutil.which(pref[0]):
        return pref + ['-e'] + list(argv)
    path = shutil.which('gnome-terminal')
    if path:
        return [path, '--'] + list(argv)
    return None

def chown_root(path, recursive=False):
    if not os.path.exists(path):
        return
    cmd = ['chown'] + (['-R'] if recursive else []) + ['0:0', path]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except Exception:
        pass

def ensure_dirs(name=None):
    for path in (APPS_DIR, DATA_DIR, SHARE_DIR):
        os.makedirs(path, exist_ok=True)
    if name:
        os.makedirs(os.path.join(DATA_DIR, name), exist_ok=True)
    if os.geteuid() == 0:
        for path in (ISOLATE_DIR, DATA_DIR):
            chown_root(path)
        for path in (APPS_DIR, SHARE_DIR):
            chown_root(path, recursive=True)
        if name:
            chown_root(os.path.join(DATA_DIR, name), recursive=True)

# === Access to the graphical session ===
def xauthority_path():
    candidates = []
    for value in os.environ.get('XAUTHORITY', '').split(':'):
        if value:
            candidates.append(value)
    home = os.environ.get('HOME', '')
    if home:
        candidates.append(os.path.join(home, '.Xauthority'))
    candidates += ['/run/user/0/gdm/Xauthority', '/run/user/0/sddm/Xauthority']
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None

# === Building the sandbox ===
# host secrets: an app running as root does not need them
SECRET_FILES = ('/etc/shadow', '/etc/shadow-', '/etc/gshadow', '/etc/gshadow-',
                '/etc/sudoers', '/etc/krb5.keytab', '/etc/crypttab')
SECRET_DIRS = ('/etc/ssh', '/etc/sudoers.d', '/etc/NetworkManager/system-connections',
               '/etc/wpa_supplicant', '/etc/iwd')

def secret_masks():
    # stubs instead of secrets; a non-existent path cannot be bound over a ro-bind
    masks = []
    for path in SECRET_FILES:
        if os.path.exists(path):
            masks += ['--ro-bind', '/dev/null', path]
    for path in SECRET_DIRS:
        if os.path.isdir(path):
            masks += ['--tmpfs', path]
    return masks

def build_bwrap_args(name, entry, app_path=None):
    app_data = os.path.join(DATA_DIR, name)
    gui = entry.get('gui', True)
    net = entry.get('net', True)
    args = [
        # 0. Environment — only what is set explicitly
        '--clearenv',
        # 1. Base isolation
        '--unshare-user',
        '--unshare-ipc',
        '--unshare-pid',
        '--unshare-cgroup',
        '--unshare-uts',
        # the hostname is not replaced — the X11 cookie is tied to it
        '--new-session',
        # 2. Network — by the checkbox in the launcher
        '--share-net' if net else '--unshare-net',
        # 3. Filesystem (read-only)
        '--ro-bind', '/usr', '/usr',
        '--ro-bind', '/etc', '/etc',
        *secret_masks(),  # host secrets are not needed by an app running as root
        '--ro-bind', '/opt', '/opt',
        '--ro-bind-try', '/bin', '/bin',
        '--ro-bind-try', '/sbin', '/sbin',
        '--ro-bind-try', '/lib', '/lib',
        '--ro-bind-try', '/lib64', '/lib64',
        '--ro-bind-try', '/lib32', '/lib32',
        # 4. Drivers and hardware
        '--ro-bind', '/sys', '/sys',
        '--proc', '/proc',
        '--dev', '/dev',
        '--tmpfs', '/dev/shm',
        '--dev-bind-try', '/dev/dri', '/dev/dri',
        '--dev-bind-try', '/dev/fuse', '/dev/fuse',
    ]
    target = os.path.realpath(app_path) if app_path else ''
    if target and not target.startswith(BOUND_PREFIXES):
        args += ['--ro-bind-try', target, target]
    args += [
        # 5. Home directory and shared exchange folder
        '--tmpfs', DATA_DIR,
        '--ro-bind-try', '/dev/null', CONFIG_PATH,
        '--bind', app_data, app_data,
        '--bind', SHARE_DIR, SHARE_DIR,
        '--chdir', app_data,
        '--setenv', 'HOME', app_data,
        '--setenv', 'XDG_CONFIG_HOME', os.path.join(app_data, '.config'),
        '--setenv', 'XDG_DATA_HOME', os.path.join(app_data, '.local/share'),
        '--setenv', 'XDG_CACHE_HOME', os.path.join(app_data, '.cache'),
        '--setenv', 'XDG_STATE_HOME', os.path.join(app_data, '.local/state'),
        '--tmpfs', '/tmp',
        '--tmpfs', '/var/tmp',
    ]
    for folder in entry.get('folders', []):
        if os.path.isdir(folder):
            args += ['--bind', folder, folder]
    bus = os.environ.get('DBUS_SESSION_BUS_ADDRESS', '')
    if bus:
        args += ['--setenv', 'DBUS_SESSION_BUS_ADDRESS', bus]
        for part in bus.split(','):
            if part.startswith('unix:path='):
                path = part.split('=', 1)[1]
                if os.path.exists(path):
                    args += ['--ro-bind-try', path, path]
    if net and os.path.exists('/run/dbus/system_bus_socket'):
        args += ['--ro-bind-try', '/run/dbus', '/run/dbus',
                 '--setenv', 'DBUS_SYSTEM_BUS_ADDRESS', 'unix:path=/run/dbus/system_bus_socket']
    # 6. Graphical session — by the checkbox in the launcher
    if gui:
        if os.path.isdir('/tmp/.X11-unix') and os.environ.get('DISPLAY'):
            args += ['--ro-bind', '/tmp/.X11-unix', '/tmp/.X11-unix']
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        if runtime and os.path.isdir(runtime):
            args += ['--bind', runtime, runtime, '--setenv', 'XDG_RUNTIME_DIR', runtime]
        else:
            args += ['--setenv', 'XDG_RUNTIME_DIR', '/tmp/run', '--dir', '/tmp/run']
        args += [
            '--setenv', 'DISPLAY', os.environ.get('DISPLAY', ''),
            '--setenv', 'WAYLAND_DISPLAY', os.environ.get('WAYLAND_DISPLAY', ''),
            '--setenv', 'PULSE_SERVER', os.environ.get('PULSE_SERVER', ''),
        ]
        xauth = xauthority_path()
        if xauth:
            args += ['--ro-bind-try', xauth, xauth, '--setenv', 'XAUTHORITY', xauth]
    else:
        args += ['--setenv', 'XDG_RUNTIME_DIR', '/tmp/run', '--dir', '/tmp/run']
    args += [
        '--setenv', 'HOSTNAME', 'os-wrap',
    ]
    for key in ('PATH', 'LANG', 'LANGUAGE', 'TZ', 'USER', 'LOGNAME',
                'XDG_SESSION_TYPE', 'XDG_CURRENT_DESKTOP'):
        if os.environ.get(key):
            args += ['--setenv', key, os.environ[key]]
    if os.environ.get('TERM'):
        args += ['--setenv', 'TERM', os.environ['TERM']]
    elif entry.get('term'):
        args += ['--setenv', 'TERM', 'xterm-256color']
    for key, value in os.environ.items():
        if key.startswith('LC_'):
            args += ['--setenv', key, value]
    return args

def run_isolated(name, app_path, entry, extra=(), detached=True):
    if not os.path.isfile(app_path):
        return 'App not found: %s' % app_path
    if shutil.which('bwrap') is None:
        return 'Bubblewrap (bwrap) is not installed'
    try:
        ensure_dirs(name)
    except OSError as e:
        return 'No access to %s: %s' % (ISOLATE_DIR, e)
    cmd = ['bwrap']
    if not detached or entry.get('term'):
        # otherwise the launcher parent exits right after launch and the sandbox dies at start
        cmd += ['--die-with-parent']
    cmd += build_bwrap_args(name, entry, app_path) + ['--', app_path] + list(extra)
    if detached:
        launch = terminal_command(cmd) if entry.get('term') else cmd
        try:
            subprocess.Popen(launch, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            return 'Launch error: %s' % e
        return None
    rc = subprocess.call(cmd)
    return None if rc == 0 else 'App exit code: %d' % rc

def scan_apps(config):
    try:
        names = sorted(os.listdir(APPS_DIR))
    except OSError:
        names = []
    apps = []
    for name in names:
        if name.startswith('.'):
            continue
        path = os.path.join(APPS_DIR, name)
        target = os.path.realpath(path) if os.path.exists(path) else path
        entry = app_entry(config, name, target)
        entry['target'] = target
        apps.append((name, target, not os.path.exists(path)))
    return apps

# === GUI launcher ===
class Isolator:
    def __init__(self):
        self.app = Gtk.Application()
        self.app.connect('activate', self.on_activate)
        self.config = load_config()
        self.suppress = False
        self.folders_buttons = {}
        self.args_buttons = {}

    def run(self):
        self.app.run(None)

    def on_activate(self, app):
        self.window = Gtk.ApplicationWindow(application=app, title='os-wrap')
        self.window.set_icon_name('security-high')
        monitor = Gdk.Display.get_default().get_primary_monitor()
        geometry = monitor.get_geometry()
        self.window.set_default_size(int(geometry.width * WINDOW_RATIO[0]),
                                     int(geometry.height * WINDOW_RATIO[1]))
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.connect('key-press-event', self.on_key_press)
        self.overlay = Gtk.Overlay()
        self.window.add(self.overlay)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vbox.set_margin_top(10)
        vbox.set_margin_bottom(10)
        vbox.set_margin_start(10)
        vbox.set_margin_end(10)
        self.overlay.add(vbox)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for label, callback in (('Add…', self.on_add),
                                ('Refresh', self.on_refresh),
                                ('Quit', self.on_quit)):
            button = Gtk.Button.new_with_label(label)
            button.connect('clicked', lambda b, cb=callback: cb())
            toolbar.pack_start(button, False, False, 0)
        vbox.pack_start(toolbar, False, False, 0)
        hint = Gtk.Label(xalign=0)
        hint.set_markup('<small>    Add — creates a symlink to the app with an arbitrary name in `/opt/Isolate/Apps` \n    with a home folder in `/opt/Isolate/Data/[Name]` and a shared folder `/opt/Isolate/Share` \n    Double click — rename  +Term — run in a terminal  +Dir — rw access to folders \n    +GUI — access to the graphical session  +Net — access to the network  +Args — launch arguments </small>')
        hint.get_style_context().add_class('dim-label')
        vbox.pack_start(hint, False, False, 0)
        self.scrolled = Gtk.ScrolledWindow()
        self.scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        vbox.pack_start(self.scrolled, True, True, 0)
        self.grid = Gtk.Grid(column_spacing=16, row_spacing=6)
        self.grid.set_margin_top(4)
        self.scrolled.add(self.grid)
        self.refresh()
        self.window.show_all()

    def refresh(self):
        for child in self.grid.get_children():
            self.grid.remove(child)
        self.folders_buttons = {}
        self.args_buttons = {}
        for col, text in enumerate(('      App   ', '+Term', '+Dir', '+GUI', '+Net', '   +Args', '')):
            label = Gtk.Label(xalign=0, yalign=0.5)
            label.set_markup('<b>%s</b>' % text)
            self.grid.attach(label, col, 0, 1, 1)
        apps = scan_apps(self.config)
        visible = set(name for name, _, _ in apps)
        for name in list(self.config['apps']):
            if name not in visible:
                del self.config['apps'][name]
        save_config(self.config)
        if not apps:
            label = Gtk.Label(label='No apps in %s yet. Click "Add…".' % APPS_DIR, xalign=0)
            self.grid.attach(label, 0, 1, 7, 1)
        for row, (name, target, broken) in enumerate(apps, start=1):
            self.attach_row(row, name, target, broken)
        self.grid.show_all()       
        self.window.set_size_request(self.grid.get_preferred_width()[1] + 24, -1)
        self.window.set_title('os-wrap — app isolator (%d)' % len(apps))

    def attach_row(self, row, name, target, broken):
        entry = self.config['apps'][name]
        name_box = Gtk.EventBox()
        label = Gtk.Label(label=name, xalign=0, yalign=0.5)
        label.set_tooltip_text(target + ('  (broken link)' if broken else ''))
        name_box.add(label)
        name_box.connect('button-press-event', self.on_name_press, name)
        self.grid.attach(name_box, 0, row, 1, 1)
        term = Gtk.CheckButton()
        term.set_halign(Gtk.Align.CENTER)
        term.set_sensitive(not broken)
        self.suppress = True
        term.set_active(bool(entry.get('term')))
        self.suppress = False
        term.connect('toggled', self.on_toggle, name, 'term')
        self.grid.attach(term, 1, row, 1, 1)
        folder = Gtk.CheckButton()
        folder.set_halign(Gtk.Align.CENTER)
        folder.set_sensitive(not broken)
        self.suppress = True
        folder.set_active(bool(entry.get('folders')))
        self.suppress = False
        folder.connect('toggled', self.on_folders, name)
        self.folders_buttons[name] = folder
        self.grid.attach(folder, 2, row, 1, 1)
        self.sync_folders(name)
        for col, key, tip in ((3, 'gui', 'Access to the graphical session'),
                              (4, 'net', 'Access to the network')):
            check = Gtk.CheckButton()
            check.set_halign(Gtk.Align.CENTER)
            check.set_sensitive(not broken)
            check.set_tooltip_text(tip)
            self.suppress = True
            check.set_active(bool(entry.get(key, True)))
            self.suppress = False
            check.connect('toggled', self.on_toggle, name, key)
            self.grid.attach(check, col, row, 1, 1)
        args_button = Gtk.Button.new_with_label('Args')
        args_button.connect('clicked', lambda b, n=name: self.prompt_args(n))
        self.args_buttons[name] = args_button
        self.grid.attach(args_button, 5, row, 1, 1)
        self.sync_args(name)
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        run_button = Gtk.Button.new_with_label('Run')
        run_button.set_sensitive(not broken)
        run_button.connect('clicked', lambda b, n=name: self.on_run(n))
        delete_button = Gtk.Button.new_with_label('×')
        delete_button.connect('clicked', lambda b, n=name: self.on_delete(n))
        actions.pack_start(run_button, False, False, 0)
        actions.pack_start(delete_button, False, False, 0)
        self.grid.attach(actions, 6, row, 1, 1)

    def sync_folders(self, name):
        button = self.folders_buttons.get(name)
        entry = self.config['apps'].get(name)
        if button is None or entry is None:
            return
        folders = entry.get('folders', [])
        self.suppress = True
        button.set_active(bool(folders))
        button.set_label(str(len(folders)) if folders else '')
        button.set_tooltip_text('\n'.join(folders) or 'No extra folders')
        self.suppress = False

    def sync_args(self, name):
        button = self.args_buttons.get(name)
        entry = self.config['apps'].get(name)
        if button is None or entry is None:
            return
        text = entry.get('args', '')
        button.set_label('Args•' if text else 'Args')
        button.set_tooltip_text(text or 'No arguments')

    def on_toggle(self, button, name, key):
        if self.suppress:
            return
        entry = self.config['apps'].get(name)
        if entry is None:
            return
        entry[key] = button.get_active()
        save_config(self.config)

    def on_folders(self, button, name):
        if self.suppress:
            return
        entry = self.config['apps'].get(name)
        if entry is None:
            return
        if not button.get_active():
            if entry.get('folders'):
                entry['folders'] = []
                save_config(self.config)
            self.sync_folders(name)
            return
        self.manage_folders(name)
        self.sync_folders(name)

    def manage_folders(self, name):
        entry = self.config['apps'][name]
        window = Gtk.Window(transient_for=self.window, modal=True,
                            title='Folder access — %s' % name,
                            default_width=560, default_height=240)
        window.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        vbox.set_margin_top(10)
        vbox.set_margin_bottom(10)
        vbox.set_margin_start(10)
        vbox.set_margin_end(10)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        listbox = Gtk.ListBox()
        scrolled.add(listbox)
        vbox.pack_start(scrolled, True, True, 0)

        def fill():
            for child in listbox.get_children():
                listbox.remove(child)
            folders = entry.get('folders', [])
            if not folders:
                label = Gtk.Label(label='No folders')
                label.set_margin_top(10)
                label.set_margin_bottom(10)
                listbox.add(label)
            for folder in folders:
                rowbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                rowbox.set_margin_top(3)
                rowbox.set_margin_bottom(3)
                label = Gtk.Label(label=folder, xalign=0)
                label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                rowbox.pack_start(label, True, True, 0)
                remove_button = Gtk.Button.new_with_label('×')
                remove_button.connect('clicked', lambda b, f=folder: remove(f))
                rowbox.pack_end(remove_button, False, False, 0)
                listbox.add(rowbox)
            listbox.show_all()

        def remove(folder):
            entry['folders'] = [f for f in entry.get('folders', []) if f != folder]
            save_config(self.config)
            fill()
            self.sync_folders(name)

        def add(button):
            chooser = Gtk.FileChooserDialog(title='Folder to access', parent=window,
                                            action=Gtk.FileChooserAction.SELECT_FOLDER)
            chooser.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Add', Gtk.ResponseType.OK)
            chooser.set_select_multiple(True)
            response = chooser.run()
            if response == Gtk.ResponseType.OK:
                for path in chooser.get_filenames():
                    if path not in entry['folders']:
                        entry['folders'].append(path)
                save_config(self.config)
                fill()
                self.sync_folders(name)
            chooser.destroy()

        add_button = Gtk.Button.new_with_label('Add folder…')
        add_button.connect('clicked', add)
        vbox.pack_start(add_button, False, False, 0)
        done_button = Gtk.Button.new_with_label('Done')
        done_button.connect('clicked', lambda b: window.destroy())
        vbox.pack_start(done_button, False, False, 0)
        window.add(vbox)
        fill()
        window.show_all()

    def on_name_press(self, widget, event, name):
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS and event.button == Gdk.BUTTON_PRIMARY:
            self.on_rename(name)
            return True
        return False

    def on_rename(self, name):
        entry = self.config['apps'].get(name)
        if entry is None:
            return
        new_name = self.prompt_name(name, entry.get('target', ''))
        if not new_name or new_name == name:
            return
        if new_name in self.config['apps'] or os.path.lexists(os.path.join(APPS_DIR, new_name)):
            self.toast('Name already in use: %s' % new_name)
            return
        old_link = os.path.join(APPS_DIR, name)
        if os.path.islink(old_link):
            try:
                os.rename(old_link, os.path.join(APPS_DIR, new_name))
            except OSError as e:
                self.toast('Failed to rename the link: %s' % e)
                return
        old_data = os.path.join(DATA_DIR, name)
        new_data = os.path.join(DATA_DIR, new_name)
        if os.path.isdir(old_data) and not os.path.exists(new_data):
            try:
                os.rename(old_data, new_data)
            except OSError:
                pass
        self.config['apps'][new_name] = self.config['apps'].pop(name)
        save_config(self.config)
        self.refresh()
        self.toast('Renamed: %s → %s' % (name, new_name))

    def on_add(self):
        chooser = Gtk.FileChooserDialog(title='Pick an app to isolate', parent=self.window,
                                        action=Gtk.FileChooserAction.OPEN)
        chooser.add_buttons('Cancel', Gtk.ResponseType.CANCEL, 'Add', Gtk.ResponseType.OK)
        if self.config.get('last_dir') and os.path.isdir(self.config['last_dir']):
            chooser.set_current_folder(self.config['last_dir'])
        any_filter = Gtk.FileFilter()
        any_filter.set_name('All files')
        any_filter.add_pattern('*')
        chooser.add_filter(any_filter)
        response = chooser.run()
        path = chooser.get_filename() if response == Gtk.ResponseType.OK else None
        chooser.destroy()
        if not path:
            return
        self.config['last_dir'] = os.path.dirname(path)
        if not os.access(path, os.X_OK):
            if not self.confirm('The file is not executable:\n%s\n\nMake it executable?' % path):
                return
            try:
                os.chmod(path, os.stat(path).st_mode | 0o111)
            except OSError as e:
                self.toast('Failed: %s' % e)
                return
        name = self.prompt_name(clean_name(path), path)
        if not name:
            return
        if name in self.config['apps'] or os.path.lexists(os.path.join(APPS_DIR, name)):
            self.toast('Name already in use: %s' % name)
            return
        try:
            ensure_dirs()
            os.symlink(path, os.path.join(APPS_DIR, name))
        except OSError as e:
            self.toast('Failed to create the link: %s' % e)
            return
        self.config['apps'][name] = default_entry(name, os.path.realpath(path))
        save_config(self.config)
        self.refresh()
        self.toast('Added: %s' % name)

    def on_delete(self, name):
        data = os.path.join(DATA_DIR, name)
        link = os.path.join(APPS_DIR, name)
        if not self.confirm('Delete "%s"?\n\nThis will remove:\n• %s\n• settings\n• data %s'
                            % (name, link, data)):
            return
        if os.path.lexists(link):
            try:
                if os.path.isdir(link) and not os.path.islink(link):
                    shutil.rmtree(link, ignore_errors=True)
                else:
                    os.remove(link)
            except OSError as e:
                self.toast('Failed to delete %s: %s' % (link, e))
                return
        if os.path.isdir(data):
            shutil.rmtree(data, ignore_errors=True)
        self.config['apps'].pop(name, None)
        save_config(self.config)
        self.refresh()
        self.toast('Deleted: %s' % name)

    def on_run(self, name):
        entry = self.config['apps'].get(name, default_entry(name))
        extra = entry_args(entry)
        if extra is None:
            self.toast('Arguments: unclosed quote')
            return
        error = run_isolated(name, os.path.join(APPS_DIR, name), entry, extra, detached=True)
        if error:
            self.toast(error)
            return
        if entry.get('gui', True) and os.environ.get('DISPLAY') and not xauthority_path():
            self.toast('X: authorization file (XAUTHORITY) not found — the window may not open',
                       timeout=8000)
            return
        self.window.destroy()

    def on_refresh(self):
        self.refresh()
        self.toast('List refreshed')

    def on_quit(self):
        self.window.destroy()

    def prompt_name(self, initial, target=''):
        dialog = Gtk.Dialog(title='App name', transient_for=self.window, modal=True)
        dialog.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dialog.add_button('OK', Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        if target:
            label = Gtk.Label(label=target, xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            box.pack_start(label, False, False, 0)
        entry = Gtk.Entry()
        entry.set_text(initial)
        entry.select_region(0, -1)
        entry.set_activates_default(True)
        box.pack_start(entry, False, False, 0)
        dialog.show_all()
        response = dialog.run()
        value = sanitize_name(entry.get_text()) if response == Gtk.ResponseType.OK else ''
        dialog.destroy()
        return value or None

    def prompt_args(self, name):
        entry = self.config['apps'].get(name)
        if entry is None:
            return
        dialog = Gtk.Dialog(title='Launch arguments — %s' % name, transient_for=self.window, modal=True)
        dialog.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
        dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dialog.add_button('OK', Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        label = Gtk.Label(label=entry.get('target', ''), xalign=0)
        label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        box.pack_start(label, False, False, 0)
        field = Gtk.Entry()
        field.set_width_chars(56)
        field.set_placeholder_text('e.g. --no-sandbox')
        field.set_text(entry.get('args', ''))
        field.select_region(0, -1)
        field.set_activates_default(True)
        box.pack_start(field, False, False, 0)
        dialog.show_all()
        response = dialog.run()
        text = field.get_text().strip() if response == Gtk.ResponseType.OK else None
        dialog.destroy()
        if text is None:
            return
        if split_args(text) is None:
            self.toast('Arguments: unclosed quote')
            return
        entry['args'] = text
        save_config(self.config)
        self.sync_args(name)

    def confirm(self, text):
        dialog = Gtk.MessageDialog(transient_for=self.window, modal=True,
                                   message_type=Gtk.MessageType.QUESTION, text=text)
        dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dialog.add_button('Yes', Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def toast(self, text, timeout=TOAST_TIMEOUT):
        if getattr(self, 'toast_frame', None) is None:
            self.toast_frame = Gtk.Frame(shadow_type=Gtk.ShadowType.OUT)
            self.toast_label = Gtk.Label()
            provider = Gtk.CssProvider()
            provider.load_from_data(('label { font-size: %dpx; }' % TOAST_FONT).encode())
            self.toast_label.get_style_context().add_provider(provider,
                                                              Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.toast_label.set_margin_top(6)
            self.toast_label.set_margin_bottom(6)
            self.toast_label.set_margin_start(12)
            self.toast_label.set_margin_end(12)
            self.toast_frame.add(self.toast_label)
            self.toast_frame.set_halign(Gtk.Align.END)
            self.toast_frame.set_valign(Gtk.Align.START)
            self.toast_frame.set_margin_top(16)
            self.toast_frame.set_margin_end(16)
            self.overlay.add_overlay(self.toast_frame)
        self.toast_label.set_text(text)
        self.toast_frame.show_all()
        GLib.timeout_add(timeout, self.hide_toast)

    def hide_toast(self):
        self.toast_frame.hide()
        return False

    def on_key_press(self, widget, event):
        control = event.state & Gdk.ModifierType.CONTROL_MASK
        if event.keyval == Gdk.KEY_Escape or (control and event.keyval == Gdk.KEY_q):
            self.on_quit()
            return True
        if event.keyval == Gdk.KEY_F5:
            self.on_refresh()
            return True
        if control and event.keyval == Gdk.KEY_n:
            self.on_add()
            return True
        return False


def main():
    if len(sys.argv) > 1:
        target = sys.argv[1]
        config = load_config()
        if os.path.isabs(target):
            app_path = target
            name = clean_name(app_path)
        else:
            app_path = os.path.join(APPS_DIR, target)
            name = target if target in config['apps'] else clean_name(app_path)
        if os.path.exists(app_path):
            entry = app_entry(config, name, os.path.realpath(app_path))
        else:
            entry = default_entry(name, app_path)
        save_config(config)
        extra = entry_args(entry)
        if extra is None:
            print('Arguments: unclosed quote', file=sys.stderr)
            return 1
        error = run_isolated(name, app_path, entry, extra + sys.argv[2:], detached=False)
        if error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if not HAVE_GTK:
        print('GTK is not available: give an app name to launch.', file=sys.stderr)
        return 1
    Isolator().run()
    return 0

if __name__ == '__main__':
    sys.exit(main())
