## os-wrap

os-wrap runs applications inside a bubblewrap sandbox. Each application has
its own home folder, separate from the others. It is meant for programs you
do not want to install on your system: large or single-file programs you use
only sometimes, programs you want to test before you install them, or
programs you do not trust — especially when you work as root. You add a
program through the launcher, and it runs in isolation from the rest of the
system, with access only to the files you allow.

> Status **Alpha** (v26.12). Interfaces and CLI flags may change.

#### How it works

All files are kept under /opt/Isolate. The launcher creates this directory
automatically when you add the first program (run the launcher as root).
When you add a program, os-wrap places a link to it in Apps/ under a name
you choose, and creates a private home folder for it in Data/<name>. This
home folder is where the program keeps its settings and data — it works
like the home folder of a separate, limited user. The home folder is tied
to the link name, not to the program file. If you keep the same name when
you switch to a newer version of the program, or rename it in the launcher,
the program keeps its settings.

Each run places the program inside a bubblewrap sandbox. The system is
read-only to the program; it writes mainly to its own home folder, to the
shared Share/ folder and to the extra folders you add. Sensitive files —
passwords, ssh keys, network credentials — are hidden from it. Network
access and graphical access can be turned on or off for each program. To
give a program access to more of your files, open its folder list in the
launcher and add the folders you want to share, read-write.

When you remove a program from the launcher, os-wrap deletes its link, its
home folder and its entry, after you confirm. The home folders of the other
programs are left untouched.

#### Per-app options

Each program in the launcher has its own set of switches. They are set per
program and remembered:

- Graphical session — on by default. Turn it off for programs that do not
  need a window, so they cannot access your display.
- Network — on by default. Turn it off to stop a program from accessing the
  network and the system bus.
- Folder access — add extra folders the program can read and write, on top of
  its own home folder and the shared Share/ folder.
- Run in a terminal — start the program inside a terminal emulator. This is
  useful even for graphical programs, to read their text output and error
  messages.
- Launch arguments — pass any arguments to the program, for example
  --no-sandbox or a configuration flag.

#### Demo
![screenshot](demo/os-wrap.png)

#### Run
```shell
curl -O https://raw.githubusercontent.com/pcpropalo/os-wrap/main/os-wrap.py
chmod +x os-wrap.py
sudo ./os-wrap.py                 # open the launcher
sudo ./os-wrap.py <name> [args]   # run an isolated program by name
```
Run it as root: it writes under /opt/Isolate and may change file ownership
there.

#### Dependencies

Not all of them are in your distribution's base set; install the missing
ones separately:

Required:

- `gtk3`
- `python-gobject`
- `bubblewrap` — the sandbox

Optional:

- `xdg-terminal-exec` — run a program in a terminal; without it os-wrap
  falls back to `$TERMINAL` or `gnome-terminal`.

#### Usage / Options

```
os-wrap.py                 open the launcher
os-wrap.py <name> [args]   run the program <name> isolated, with optional args
```

In the launcher: Add… picks a program and names it; double-click a name to
rename it; the per-app switches are listed above.

#### Desktop integration

To launch from the menu, save the text below as
`~/.local/share/applications/os-wrap.desktop` and replace
**`/absolute/path/to/...`** with the real full path — `~` and relative
paths are not expanded in `Exec`. The entry runs the launcher with
`pkexec`, which asks for the password in a separate dialog. If the entry
does not appear, log out and back in.

```ini
[Desktop Entry]
Type=Application
Name=os-wrap
Comment=Run applications in a bubblewrap sandbox
Exec=pkexec /absolute/path/to/os-wrap.py
Icon=security-high
Terminal=false
Categories=System;Security;
```

#### Configuration

The isolator root folder, launcher window size and recognized program
types are in the settings block at the top of the script; edit in place.
Per-program switches and extra folders are stored in the JSON file next to
the script and managed by the launcher.

#### License
MIT — see [LICENSE](LICENSE).
