#!/bin/sh
# Copy the pictures to the server and rebuild the web gallery there.
#
# The master copies are on this computer (KUVAT, e.g. ~/Pictures, with the
# subfolders KANSIOT, e.g. roll = originals and export = chosen, edited
# pictures with descriptions). They are copied to ETAKOPIO on the server;
# the gallery is made from its GALLERIA subfolder into VERKKOKANSIO. The web
# copies are separate, so the gallery can be rebuilt any time without
# touching the pictures. Settings are in asetukset.conf next to this script
# (model: asetukset.esimerkki.conf).
#
#   sh ~/ai/kuva/julkaise.sh
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
if [ ! -f "$DIR/asetukset.conf" ]; then
    echo "Asetukset puuttuvat: kopioi $DIR/asetukset.esimerkki.conf"
    echo "tiedostoksi $DIR/asetukset.conf ja muuta siihen omat tietosi."
    exit 1
fi
. "$DIR/asetukset.conf"
case " $KANSIOT " in
    *" $GALLERIA "*) ;;
    *) echo "asetukset.conf: GALLERIA ($GALLERIA) puuttuu KANSIOT-luettelosta."; exit 1 ;;
esac

# -a keeps times and includes hidden .comments folders and kansio.txt files.
# Files deleted or moved here are removed from the copy too (so the gallery
# matches this computer), but nothing is lost: rsync moves them, and the old
# versions of changed files, into ETAKOPIO/poistetut/<date>/ on the server.
# rsync sends a file when its size or modification time differs; the viewer
# and fill_xpcomment.py update the modification time when they change a file.
STAMP=$(date +%F_%H%M)
for F in $KANSIOT; do
    echo "1/3 Lähetetään $F ($PALVELIN)…"
    rsync -a --mkpath --delete --backup --backup-dir="../poistetut/$STAMP/$F" \
          --info=stats1 "$KUVAT/$F/" "$TUNNUS@$PALVELIN:$ETAKOPIO/$F/"
done

echo "2/3 Päivitetään ohjelma…"
rsync -a --mkpath "$DIR/gallery.py" "$TUNNUS@$PALVELIN:bin/gallery.py"

echo "3/3 Rakennetaan galleria palvelimella…"
WWW=$(dirname "$VERKKOKANSIO")
if ! ssh "$TUNNUS@$PALVELIN" "test -d '$WWW'"; then
    echo "Verkkosivukansiota $WWW ei ole palvelimella; galleriaa ei rakennettu."
    echo "Kuvat on kuitenkin lähetetty. Aja tämä uudelleen, kun kansio on olemassa."
    exit 0
fi
if ! ssh "$TUNNUS@$PALVELIN" "test -f '$VERKKOKANSIO/.htaccess'"; then
    echo "Salasanasuojaus ($VERKKOKANSIO/.htaccess) puuttuu; galleriaa ei rakennettu, jotta kuvat"
    echo "eivät näy kaikille. Tee ensin salasana (ohjeet: julkaise.sh-tiedoston lopussa)."
    exit 1
fi
ssh "$TUNNUS@$PALVELIN" "nice python3 bin/gallery.py '$ETAKOPIO/$GALLERIA' '$VERKKOKANSIO' --title '$OTSIKKO' --full-access '$KAIKKI'"

echo "Valmis: $OSOITE"

# --- Salasanasuojaus (tehdään kerran lakassa) ---------------------------------
# Albumin katsojat: kirjoita albumitiedostoon (export/.albumit/<nimi>.txt) rivi
# "Katsojat: anna, pekka" ja tee jokaiselle tunnukselle salasana lakassa:
#   htpasswd /var/www/userhome/TUNNUS/sites/TUNNUS.kapsi.fi/.htpasswd-kuvat anna
# He näkevät vain osoitteen https://TUNNUS.kapsi.fi/kuvat/albumit/<nimi>/.
# KAIKKI-tunnukset (asetukset.conf) näkevät kaiken.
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
