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
set -e

# -a keeps times and includes hidden .comments folders and kansio.txt files.
# Files deleted or moved here are removed from the copy too (so the gallery
# matches this computer), but nothing is lost: rsync moves them, and the old
# versions of changed files, into ~/siilo/Kuvia/poistetut/<date>/ on lakka.
#
# The viewer and fill_xpcomment.py keep a picture's modification time when
# they change its description, and rsync normally skips files whose time and
# size are unchanged. So the pictures they have logged as edited since the
# last publish (plus their .comments files) are sent again regardless.
STAMP=$(date +%F_%H%M)
LOGS=$HOME/.local/share/kuva
LAST=$LOGS/julkaistu                         # time of the last successful publish
NOW=$(date +%Y-%m-%dT%H:%M:%S)
for F in $FOLDERS; do
    echo "1/3 Lähetetään $F ($HOST)…"
    rsync -a --mkpath --delete --backup --backup-dir="../poistetut/$STAMP/$F" \
          --info=stats1 "$LOCAL/$F/" "$TUNNUS@$HOST:$REMOTE/$F/"
    EDITED=$(mktemp)
    python3 - "$LOCAL/$F" "$LAST" "$LOGS/muokkaukset.jsonl" "$LOGS/xpcomment.jsonl" > "$EDITED" <<'EOF'
import json, sys
from pathlib import Path
base, last = Path(sys.argv[1]), sys.argv[2]
since = Path(last).read_text().strip() if Path(last).exists() else ""
out = set()
for log in sys.argv[3:]:
    try:
        lines = open(log, encoding="utf-8")
    except OSError:
        continue
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        p = Path(e.get("file", ""))
        if e.get("time", "") >= since and base in p.parents and p.exists():
            out.add(str(p.relative_to(base)))
            side = p.parent / ".comments" / (p.name + ".xml")
            if side.exists():
                out.add(str(side.relative_to(base)))
if out:
    print("\n".join(sorted(out)))
EOF
    if [ -s "$EDITED" ]; then
        echo "    + $(grep -c . "$EDITED") muokattua tiedostoa lähetetään varmuuden vuoksi uudelleen"
        rsync -a --ignore-times --files-from="$EDITED" --backup \
              --backup-dir="../poistetut/$STAMP/$F" "$LOCAL/$F/" "$TUNNUS@$HOST:$REMOTE/$F/"
    fi
    rm -f "$EDITED"
done
mkdir -p "$LOGS" && echo "$NOW" > "$LAST"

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
ssh "$TUNNUS@$HOST" "nice python3 bin/gallery.py '$REMOTE/export' '$WEB' --title '$TITLE'"

echo "Valmis: https://$TUNNUS.kapsi.fi/kuvat/"

# --- Salasanasuojaus (tehdään kerran lakassa) ---------------------------------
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
