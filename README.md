# Kuva — a family photo archive on the web, from the picture files

Small Python programs for a photo archive, e.g. scanned family pictures:

- **Captions, places and dates are written into the picture files
  themselves**, so they travel with the pictures to other programs
  (Windows Explorer, digiKam, Google Photos, …).
- A **password-protected web gallery** is built from the pictures for
  ordinary shared web hosting.
- Pictures can be gathered into **albums** without copying them.

Some features:

- No database and no server program: the gallery is plain HTML pages and
  pictures. It works on shared hosting that has Python and Apache.
- Albums have their own order, and headings and memories can be written
  between the pictures. An album can be shared with people who can't see
  the rest of the gallery.
- Every edit is logged with the old value, so nothing is lost.

The programs' labels and messages are in English; captions and other texts
can be in any language.

## Programs

| File | What it does |
|---|---|
| `viewer.py` | Viewer and editor in the browser: captions, places, dates, folder descriptions, albums |
| `gallery.py` | Makes a web gallery of a picture folder (also the library the other programs use) |
| `publish.sh` | Copies the pictures to the web server and builds the gallery there |
| `viewer.bat`, `publish.bat` | The same from a Windows computer over SSH |
| `fill_xpcomment.py` | Copies the caption into the Windows "Comments" field (XPComment) |
| `google_upload.py` | Uploads a folder to Google Photos with its captions |
| `takeout_import.py` | Imports Google Photos albums from Takeout with their captions |

## Installing

You need Linux (or WSL on Windows), Python 3.9+, Pillow and ExifTool:

    sudo apt install python3-pil libimage-exiftool-perl
    git clone https://github.com/koskenni/kuva-albumi.git ~/ai/kuva
    cd ~/ai/kuva
    cp settings.example.conf settings.conf

Then put your own values in `settings.conf`. Without it, the viewer and
`gallery.py` use the folder `~/Pictures/export`; `publish.sh` needs the
settings.

## Picture folders

The programs assume that the **master copies** of the pictures are on one
computer (setting `PICTURES`, e.g. `~/Pictures`). The gallery is made of one
of its subfolders (setting `GALLERY`, e.g. `export`) holding the chosen,
edited pictures in subfolders by year or topic. Other subfolders (e.g.
`roll`, the original scans) can be copied to the server as a backup.

The gallery folder also holds:

- `<folder>/folder.txt`: the folder's name on line 1, then a description,
  and optionally a line `Cover: picture.jpg`. It can be edited in the viewer.
- `.albums/<name>.txt`: the albums (see below).
- `.comments/<picture>.xml`: digiKam's old sidecar files are read when the
  picture itself has no text. The viewer moves the text into the picture
  when it is edited.

### Where the data is stored

| Data | Fields |
|---|---|
| Caption | XMP `dc:description`, EXIF `ImageDescription` and `XPComment` (Windows "Comments"); old copies (EXIF `UserComment`, IPTC caption, `.comments`) are cleared |
| Place | XMP `Iptc4xmpCore:Location`, IPTC `Sub-location` |
| Date taken | EXIF `DateTimeOriginal` and the XMP dates |

Editing updates the file's modification time, so `publish.sh` (rsync)
notices the changed pictures.

## The viewer

    python3 viewer.py            # view only
    python3 viewer.py --edit     # editing on

It opens `http://127.0.0.1:8000/` in the browser and shows the picture
folder of the settings, or the folder given on the command line. The server
is visible only to this computer. You can edit:

- a picture's caption, place and date taken (in the full-size view);
- a folder's name, description and cover picture;
- albums: the 📚 button adds a picture to an album, and the 📚 Albums view
  changes the order (by dragging or with arrows) and adds texts between
  the pictures.

Every change is logged with the old values in
`~/.local/share/kuva/edits.jsonl`.

## Albums

An album is a text file `GALLERY/.albums/<name>.txt`. The pictures stay
where they are; the album only lists them:

    Summers at the cottage
    Viewers: anna, pekka
    Cover: 1979c/1979c-001.jpg

    # Summer 1979
    Memories of **the lake**.

    1979c/1979c-001.jpg
    1979c/1979c-002.jpg

- Line 1 is the album's name.
- `Viewers:` (optional): logins that may see this album but nothing else.
- `Cover:` (optional): the cover picture.
- Pictures and texts are shown in the file's order. Texts can use a little
  Markdown: `# ` and `## ` headings, a blank line between paragraphs,
  `**bold**` and `*italic*`.

Albums are easiest to edit in the viewer, but the file can also be edited
with a text editor.

## The web gallery and publishing

`gallery.py` turns the picture folder into a folder with a page for each
folder and album, a search page, and pictures scaled down for the web (at
most 2000 pixels, without GPS data or other metadata). Running it again
redoes only the pictures that changed.

`publish.sh` does the whole publishing:

1. Copies the pictures to the server with rsync. Deleted and changed
   pictures are moved into `deleted/<date>/` on the server, so they aren't
   lost.
2. Copies `gallery.py` to the server.
3. Builds the gallery on the server into the web folder.

Always publish from the computer that holds the master copies.

### Passwords (Apache, done once on the server)

The gallery is shown only with a password. Make a password file outside the
web folder and an `.htaccess` file in the gallery folder; the steps are at
the end of `publish.sh`. A new login is added like this (**without** the
`-c` option, which would empty the file):

    htpasswd /path/.htpasswd-kuvat anna

The logins in the `FULL_ACCESS` setting see the whole gallery; other logins
see only the albums whose `Viewers:` line names them.

## Windows

A Windows computer can use the Linux computer's viewer through an SSH
tunnel, so the pictures don't need to be in two places. The Linux computer
needs an SSH server (`sudo apt install openssh-server`). Put your own login
and the Linux computer's address at the top of `viewer.bat` and
`publish.bat` and copy them to the Windows desktop. A double-click asks for
the password and opens the viewer in the browser.

Another way is to install the programs in Windows' WSL, but then there are
two master copies of the pictures that must be kept the same (e.g. with
Syncthing).

## Other tools

### Importing from Google Photos: `takeout_import.py`

Brings Google Photos albums into the archive with the captions written in
Google Photos. Google's own download (Takeout) leaves the captions in
separate `.json` files; this puts them into the pictures.

1. Order the download at https://takeout.google.com/: choose only
   Google Photos and the `.zip` format.
2. Put the downloaded `takeout-*.zip` files in one folder (no need to
   unpack them).
3. Try it first without writing anything:

       python3 takeout_import.py ~/Downloads/takeout ~/Pictures/export/google --dry-run

4. Then run it without `--dry-run`.

Each album becomes a folder `OUT_DIR/<album>/`. Into each picture it
writes:

- the caption written in Google Photos (comments in shared albums are added
  as `Name: text`);
- the date taken and GPS position, when the file doesn't already have them.

The album's title and description go into the folder's `folder.txt`.

Good to know:

- By default only albums are imported; `--all` also imports the
  "Photos from YYYY" folders.
- A scanned old picture often has the scanning time as Google's "date
  taken". That date is skipped when the file or album name says the
  picture is much older.
- Google's edited copies (`-edited`, `-muokattu`, …) are matched with the
  original's data.
- Pictures already in `OUT_DIR` are not copied again, so the import can be
  re-run.
- BMP pictures are converted to PNG, because BMP can't hold a caption.

### Uploading to Google Photos: `google_upload.py`

Uploads one folder to Google Photos as a new album, with each picture's
caption in Google's own caption field. This is needed because pictures
uploaded in the browser show the caption inside the file only under
"Other" in the picture's details.

    python3 google_upload.py ~/Pictures/export/1979c --dry-run
    python3 google_upload.py ~/Pictures/export/1979c

- The album's name is line 1 of the folder's `folder.txt`, or the folder
  name; `--album NAME` gives another.
- The pictures are uploaded in the order they were taken.
- The files on disk are not changed.
- Pictures already uploaded are remembered in
  `~/.local/share/kuva/google-upload.json`. If the upload is interrupted
  or pictures are added later, just run it again.

It needs a Google Cloud OAuth client, made once (the program prints these
steps if the client is missing):

1. At https://console.cloud.google.com/ create a project and enable the
   **Photos Library API**.
2. Set up the OAuth consent screen (External) and add your own Google
   account as a test user.
3. Create an OAuth client ID of type **Desktop app**, download its JSON
   and save it as `~/.config/kuva/google-client.json`.

On the first run a browser opens for signing in. The permission asked for
only allows adding photos, not reading or deleting them.

### Captions for Windows: `fill_xpcomment.py`

The viewer already writes the caption into the field that Windows shows as
"Comments" in a file's properties. For pictures captioned earlier or with
other programs, this copies the caption there (subfolders included):

    python3 fill_xpcomment.py ~/Pictures/export --dry-run
    python3 fill_xpcomment.py ~/Pictures/export

Each change is logged with the old value in
`~/.local/share/kuva/xpcomment.jsonl`.

## Finnish names

The programs were first written in Finnish, and the Finnish names still
work: `kansio.txt` for `folder.txt`, `.albumit/` for `.albums/` (the web
folder is then `albumit/`), `Katsojat:` for `Viewers:` and `Kansikuva:` for
`Cover:`. Files that use the Finnish names keep them when they are rewritten.

## License

MIT, see [LICENSE](LICENSE).
