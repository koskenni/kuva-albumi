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

## Commands

| Command | What it does |
|---|---|
| `kuva-viewer` | Viewer and editor in the browser: captions, places, dates, folder descriptions, albums |
| `kuva-gallery` | Makes a web gallery of a picture folder |
| `kuva-publish` | Copies the pictures to the web server and builds the gallery there |
| `kuva-xpcomment` | Copies the caption into the Windows "Comments" field (XPComment) |
| `kuva-google-upload` | Uploads a folder to Google Photos with its captions |
| `kuva-takeout-import` | Imports Google Photos albums from Takeout with their captions |
| `kuva-faces` | Finds the faces in the pictures, for naming them in the viewer (see [People](#people)) |

`viewer.bat` and `publish.bat` run the viewer and publishing from a Windows
computer over SSH (see [Windows](#windows)).

## Installing

You need Linux (or WSL on Windows), Python 3.9+ and ExifTool. ExifTool is
not a Python program, so it is installed separately:

    sudo apt install pipx libimage-exiftool-perl
    pipx install git+https://github.com/koskenni/kuva-albumi.git

`pipx` puts the commands in `~/.local/bin` (run `pipx ensurepath` once if
they aren't found). Pillow, the only Python library needed, comes along. To
update later: `pipx upgrade kuva-albumi`.

Then make the settings file and put your own values in it:

    mkdir -p ~/.config/kuva
    curl -o ~/.config/kuva/settings.conf https://raw.githubusercontent.com/koskenni/kuva-albumi/main/kuva/settings.example.conf

Without it, the viewer and `kuva-gallery` use the folder
`~/Pictures/export`; `kuva-publish` needs the settings.

### Working on the programs

To change the programs, clone the repository and install it in editable
mode, so the commands use the files you edit:

    git clone https://github.com/koskenni/kuva-albumi.git ~/ai/kuva
    pipx install -e ~/ai/kuva

The programs also run straight from the clone without installing (with
Pillow from `sudo apt install python3-pil`): `python3 ~/ai/kuva/viewer.py`
starts the viewer and `sh ~/ai/kuva/julkaise.sh` publishes.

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
| People | XMP `mwg-rs:Regions` (a named box for each face) and `Iptc4xmpExt:PersonInImage` |

Editing updates the file's modification time, so `kuva-publish` (rsync)
notices the changed pictures.

## The viewer

    kuva-viewer            # view only
    kuva-viewer --edit     # editing on

It opens `http://127.0.0.1:8000/` in the browser and shows the picture
folder of the settings, or the folder given on the command line. The server
is visible only to this computer. You can edit:

- a picture's caption, place and date taken (in the full-size view);
- a folder's name, description and cover picture;
- albums: the 📚 button adds a picture to an album, and the 📚 Albums view
  changes the order (by dragging or with arrows) and adds texts between
  the pictures.
- the people in a picture (see [People](#people)).

Every change is logged with the old values in
`~/.local/share/kuva/edits.jsonl`.

## People

The viewer can find the faces in the pictures and help name them. The
names are written into the picture files, so they show up in the gallery,
where they can be searched, and in other programs.

Finding faces needs two more Python libraries, OpenCV and NumPy. Install
the programs with them:

    pipx install "kuva-albumi[faces] @ git+https://github.com/koskenni/kuva-albumi.git"

(or `pip install opencv-python-headless numpy` when running from a clone).

1. Open **👤 People** in the viewer (`kuva-viewer --edit`) and press
   **Find faces**. It takes about half a second per picture on an ordinary
   computer, and only new and changed pictures are looked at again later.
   `kuva-faces` does the same from the command line.
2. Name a few faces of each person: in the big picture, **👤 Faces** (or
   the P key) shows a box around each face; click a box and type the name.
   On the People page, faces that look alike are shown in groups that can be
   named at once.
3. The viewer then suggests names for the other faces. On a person's page,
   **Is this …?** shows the faces that look like that person: click away the
   wrong ones and confirm the rest. A face that was rejected isn't
   suggested for that person again.

   Each face shows the date the picture was taken. Hovering over a face
   shows the whole picture with the face marked, and ⤢ opens it in full
   size with the naming box ready, so the other people and the setting help
   to recognise it. When you close the picture, a frame marks where you
   were in the list (the next face, if you named the one you opened).

   Every change to faces shows an **Undo** link at the top for a few
   seconds. Boxes marked **Not a face** are hidden; in the big picture,
   **Show hidden** (or the H key) shows them dotted, and clicking one
   offers **It is a face**.

   A box can be moved and resized: click it, then drag its middle or its
   corners. **＋ Add face** (or the A key) draws a box around a face that
   wasn't found; drag over the face and name it. Boxes changed or drawn by
   hand are kept as they are when the picture is looked at again.

Good to know:

- Everything runs on your own computer. The two models (YuNet for finding
  faces and SFace for comparing them, from OpenCV, Apache 2.0 licence) are
  downloaded once into `~/.cache/kuva/models`.
- Faces in small, blurry or faded pictures are not always found, and the
  same person as a child and as an adult is often not recognised. The
  suggestions save work, but nothing is named without your confirmation.
- A name is saved in the picture as a face box (XMP MWG region, the
  standard that digiKam, Lightroom and others use) and in the list of the
  people shown (XMP `PersonInImage`). Boxes and names made in those
  programs are read too.
- The local database `~/.local/share/kuva/faces.sqlite` keeps where the
  faces are, the "face prints" used to compare them, and which faces were
  marked "not a face" or "not this person". It can be deleted; the names
  stay in the pictures.
- Every naming is logged with the old names in the edit log.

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

`kuva-gallery` turns the picture folder into a folder with a page for each
folder and album, a search page, and pictures scaled down for the web (at
most 2000 pixels, without GPS data or other metadata). Running it again
redoes only the pictures that changed.

`kuva-publish` does the whole publishing over SSH:

1. Copies the pictures to the server with rsync. Deleted and changed
   pictures are moved into `deleted/<date>/` on the server, so they aren't
   lost.
2. Copies `gallery.py` to the server (as `~/bin/gallery.py`).
3. Builds the gallery on the server into the web folder.

The server needs Python 3 and Pillow; `kuva` itself isn't installed there.
Always publish from the computer that holds the master copies.

### Passwords (Apache, done once on the server)

The gallery is shown only with a password. Make a password file outside the
web folder and an `.htaccess` file in the gallery folder; the steps are at
the end of [`kuva/publish.sh`](kuva/publish.sh). A new login is added like this (**without** the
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

### Importing from Google Photos: `kuva-takeout-import`

Brings Google Photos albums into the archive with the captions written in
Google Photos. Google's own download (Takeout) leaves the captions in
separate `.json` files; this puts them into the pictures.

1. Order the download at https://takeout.google.com/: choose only
   Google Photos and the `.zip` format.
2. Put the downloaded `takeout-*.zip` files in one folder (no need to
   unpack them).
3. Try it first without writing anything:

       kuva-takeout-import ~/Downloads/takeout ~/Pictures/export/google --dry-run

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

### Uploading to Google Photos: `kuva-google-upload`

Uploads one folder to Google Photos as a new album, with each picture's
caption in Google's own caption field. This is needed because pictures
uploaded in the browser show the caption inside the file only under
"Other" in the picture's details.

    kuva-google-upload ~/Pictures/export/1979c --dry-run
    kuva-google-upload ~/Pictures/export/1979c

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

### Captions for Windows: `kuva-xpcomment`

The viewer already writes the caption into the field that Windows shows as
"Comments" in a file's properties. For pictures captioned earlier or with
other programs, this copies the caption there (subfolders included):

    kuva-xpcomment ~/Pictures/export --dry-run
    kuva-xpcomment ~/Pictures/export

Each change is logged with the old value in
`~/.local/share/kuva/xpcomment.jsonl`.

## Finnish names

The programs were first written in Finnish, and the Finnish names still
work: `kansio.txt` for `folder.txt`, `.albumit/` for `.albums/` (the web
folder is then `albumit/`), `Katsojat:` for `Viewers:` and `Kansikuva:` for
`Cover:`. Files that use the Finnish names keep them when they are rewritten.

## License

MIT, see [LICENSE](LICENSE).
