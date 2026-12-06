#!/bin/sh
# Copy the pictures to the web server and rebuild the web gallery there.
#
# The master copies are on this computer (PICTURES, e.g. ~/Pictures, with the
# subfolders FOLDERS, e.g. roll = originals and export = chosen, edited
# pictures with descriptions). They are copied to REMOTE on the server; the
# gallery is made from its GALLERY subfolder into WEBDIR. The web copies are
# separate, so the gallery can be rebuilt any time without touching the
# pictures. Settings are in ~/.config/kuva/settings.conf (model:
# settings.example.conf next to this script).
#
#   kuva-publish
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
SETTINGS=$HOME/.config/kuva/settings.conf
if [ ! -f "$SETTINGS" ]; then
    echo "Settings missing. Make them with:"
    echo "  mkdir -p ~/.config/kuva && cp '$DIR/settings.example.conf' $SETTINGS"
    echo "and fill in your own values."
    exit 1
fi
. "$SETTINGS"
case " $FOLDERS " in
    *" $GALLERY "*) ;;
    *) echo "$SETTINGS: GALLERY ($GALLERY) is not one of FOLDERS."; exit 1 ;;
esac

# -a keeps times and includes hidden folders (.albums, .comments) and the
# folder.txt files. Files deleted or moved here are removed from the copy too
# (so the gallery matches this computer), but nothing is lost: rsync moves
# them, and the old versions of changed files, into REMOTE/deleted/<date>/ on
# the server. rsync sends a file when its size or modification time differs;
# the viewer and fill_xpcomment.py update the modification time when they
# change a file.
STAMP=$(date +%F_%H%M)
for F in $FOLDERS; do
    echo "1/3 Sending $F ($USER_AT_HOST)…"
    rsync -a --mkpath --delete --backup --backup-dir="../deleted/$STAMP/$F" \
          --info=stats1 "$PICTURES/$F/" "$USER_AT_HOST:$REMOTE/$F/"
done

echo "2/3 Updating the program…"
rsync -a --mkpath "$DIR/gallery.py" "$USER_AT_HOST:bin/gallery.py"

echo "3/3 Building the gallery on the server…"
WWW=$(dirname "$WEBDIR")
if ! ssh "$USER_AT_HOST" "test -d '$WWW'"; then
    echo "The web folder $WWW does not exist on the server; the gallery was not built."
    echo "The pictures were sent, though. Run this again once the folder exists."
    exit 0
fi
if ! ssh "$USER_AT_HOST" "test -f '$WEBDIR/.htaccess'"; then
    echo "Password protection ($WEBDIR/.htaccess) is missing; the gallery was not built,"
    echo "so that the pictures don't show to everyone. Set a password first (see the end of publish.sh)."
    exit 1
fi
ssh "$USER_AT_HOST" "nice python3 bin/gallery.py '$REMOTE/$GALLERY' '$WEBDIR' --title '$TITLE' --full-access '$FULL_ACCESS'"

echo "Done: $URL"

# --- Password protection (done once on the server) -----------------------------
# Example for Apache on shared hosting (here Kapsi: S is the site's folder).
# The password file is next to the www folder, not visible on the web.
#   S=/var/www/userhome/ME/sites/ME.kapsi.fi
#   mkdir -p $S/www/kuvat
#   htpasswd -c $S/.htpasswd-kuvat family        # asks the password twice
#   chmod 644 $S/.htpasswd-kuvat
#   cat > $S/www/kuvat/.htaccess <<EOF
#   AuthType Basic
#   AuthName "Photo albums"
#   AuthUserFile $S/.htpasswd-kuvat
#   Require valid-user
#   EOF
# FULL_ACCESS (settings.conf) is then written into this .htaccess on every
# publish.
#
# Album viewers: write the line "Viewers: anna, pekka" into the album file
# (GALLERY/.albums/<name>.txt) and make a password for each login, WITHOUT -c
# (which would empty the file):
#   htpasswd $S/.htpasswd-kuvat anna
# They see only the address <URL>albums/<name>/.
