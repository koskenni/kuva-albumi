#!/bin/sh
# Copy the pictures to Kapsi and rebuild the web gallery there.
#
# Master copies are on this computer (~/Pictures/roll = originals and TIFFs,
# ~/Pictures/export = chosen, edited pictures with descriptions). They are
# copied to ~/siilo/Kuvia/{roll,export} on lakka; the gallery is made from
# siilo/Kuvia/export into the web folder. The web copies are separate, so
# the gallery can be rebuilt any time without touching the pictures.
#
#   sh ~/ai/kuva/julkaise.sh
#
# Settings — check these once:
TUNNUS=koskenni                              # Kapsi username
HOST=lakka.kapsi.fi
LOCAL=$HOME/Pictures                         # master copies on this computer
REMOTE=siilo/Kuvia                           # copy on lakka (relative to home)
FOLDERS="roll export"                        # subfolders to copy; the gallery uses export
SITE=/var/www/userhome/$TUNNUS/sites/$TUNNUS.kapsi.fi  # Kapsi web site (not ~/sites)
WEB=$SITE/www/kuvat                          # gallery folder → https://$TUNNUS.kapsi.fi/kuvat/
TITLE="Kuva-albumit"                         # front page title
KAIKKI="family"                                # logins that see everything (others only their albums)
set -e

# -a keeps times and includes hidden .comments folders and kansio.txt files.
# Files deleted or moved here are removed from the copy too (so the gallery
# matches this computer), but nothing is lost: rsync moves them, and the old
# versions of changed files, into ~/siilo/Kuvia/poistetut/<date>/ on lakka.
# rsync sends a file when its size or modification time differs; the viewer
# and fill_xpcomment.py update the modification time when they change a file.
STAMP=$(date +%F_%H%M)
for F in $FOLDERS; do
    echo "1/3 Lähetetään $F ($HOST)…"
    rsync -a --mkpath --delete --backup --backup-dir="../poistetut/$STAMP/$F" \
          --info=stats1 "$LOCAL/$F/" "$TUNNUS@$HOST:$REMOTE/$F/"
done

echo "2/3 Päivitetään ohjelma…"
rsync -a --mkpath "$(dirname "$0")/gallery.py" "$TUNNUS@$HOST:bin/gallery.py"

echo "3/3 Rakennetaan galleria palvelimella…"
WWW=$(dirname "$WEB")
if ! ssh "$TUNNUS@$HOST" "test -d '$WWW'"; then
    echo "Verkkosivukansiota $WWW ei vielä ole lakassa; galleriaa ei rakennettu."
    echo "Kuvat on kuitenkin lähetetty. Aja tämä uudelleen, kun Kapsin ylläpito on tehnyt kansion."
    exit 0
fi
if ! ssh "$TUNNUS@$HOST" "test -f '$WEB/.htaccess'"; then
    echo "Salasanasuojaus ($WEB/.htaccess) puuttuu; galleriaa ei rakennettu, jotta kuvat"
    echo "eivät näy kaikille. Tee ensin salasana (ohjeet: julkaise.sh-tiedoston lopussa)."
    exit 1
fi
ssh "$TUNNUS@$HOST" "nice python3 bin/gallery.py '$REMOTE/export' '$WEB' --title '$TITLE' --full-access '$KAIKKI'"

echo "Valmis: https://$TUNNUS.kapsi.fi/kuvat/"

# --- Salasanasuojaus (tehdään kerran lakassa) ---------------------------------
# Albumin katsojat: kirjoita albumitiedostoon (export/.albumit/<nimi>.txt) rivi
# "Katsojat: anna, pekka" ja tee jokaiselle tunnukselle salasana lakassa:
#   htpasswd /var/www/userhome/TUNNUS/sites/TUNNUS.kapsi.fi/.htpasswd-kuvat anna
# He näkevät vain osoitteen https://TUNNUS.kapsi.fi/kuvat/albumit/<nimi>/.
# KAIKKI-tunnukset (yllä) näkevät kaiken.
#
# Salasanatiedosto on sivuston kansiossa www-kansion vieressä, ei verkossa näkyvissä.
#   S=/var/www/userhome/TUNNUS/sites/TUNNUS.kapsi.fi
#   mkdir -p $S/www/kuvat
#   htpasswd -c $S/.htpasswd-kuvat family          # kysyy salasanan kahdesti
#   chmod 644 $S/.htpasswd-kuvat
#   cat > $S/www/kuvat/.htaccess <<EOF
#   AuthType Basic
#   AuthName "Kuva-albumit"
#   AuthUserFile $S/.htpasswd-kuvat
#   Require valid-user
#   EOF
