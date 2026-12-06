# Kuva — perhealbumi kuvatiedostoista verkkoon

*English summary at the end.*

Pienet Python-ohjelmat, joilla kuva-arkiston (esim. skannatut perhekuvat)
kuvatekstit, paikat ja kuvausajat kirjoitetaan **kuvatiedostoihin itseensä**,
kuvista tehdään **salasanalla suojattu verkkogalleria** tavalliselle
webhotellille ja kuvia kootaan **albumeiksi** ilman kopioita.

- Ei tietokantaa eikä palvelinohjelmaa: galleria on tavallisia HTML-sivuja ja
  kuvia, ja se toimii esimerkiksi Kapsin kaltaisessa webhotellissa, jossa on
  Python ja Apache.
- Kuvatekstit kulkevat kuvien mukana muihin ohjelmiin (Windowsin
  Resurssienhallinta, digiKam, Google Kuvat jne.), koska ne ovat tiedostojen
  omissa kentissä (XMP, EXIF, IPTC).
- Albumeilla on oma järjestys ja kuvien väliin voi kirjoittaa otsikoita ja
  muistoja. Albumin voi jakaa ihmisille, jotka eivät näe muuta galleriaa.
- Käyttöliittymä ja viestit ovat suomeksi.

## Ohjelmat

| Tiedosto | Tehtävä |
|---|---|
| `viewer.py` | Katselin ja muokkain selaimessa: kuvatekstit, paikat, kuvausajat, kansioiden kuvaukset, albumit |
| `gallery.py` | Tekee kuvakansiosta verkkogallerian (myös muiden ohjelmien yhteinen kirjasto) |
| `julkaise.sh` | Kopioi kuvat palvelimelle ja rakentaa gallerian siellä |
| `katselin.bat`, `julkaise.bat` | Samat Windows-koneelta SSH:n kautta |
| `fill_xpcomment.py` | Kopioi kuvatekstin Windowsin Kommentit-kenttään (XPComment) |
| `google_upload.py` | Lähettää kansion Google Kuviin kuvateksteineen |
| `takeout_import.py` | Tuo Google Kuvien albumit Takeoutista kuvateksteineen |

## Asennus

Tarvitaan Linux (tai Windowsin WSL), Python 3.9+, Pillow ja ExifTool:

    sudo apt install python3-pil libimage-exiftool-perl
    git clone https://github.com/koskenni/kuva.git ~/ai/kuva
    cd ~/ai/kuva
    cp asetukset.esimerkki.conf asetukset.conf

ja muuta `asetukset.conf`-tiedostoon omat tietosi. Ilman asetustiedostoa
katselin ja `gallery.py` käyttävät kansiota `~/Pictures/export`;
`julkaise.sh` tarvitsee asetukset.

## Kuvakansiot

Ohjelmat olettavat, että kuvien **pääkopiot** ovat yhdellä koneella
(asetus `KUVAT`, esim. `~/Pictures`). Galleria tehdään sen yhdestä
alikansiosta (asetus `GALLERIA`, esim. `export`), jossa on valitut, käsitellyt
kuvat vuosittain tai aiheittain alikansioissa. Muut alikansiot (esim. `roll`,
alkuperäiset skannaukset) voidaan kopioida palvelimelle varmuuskopioksi.

Galleriakansiossa on lisäksi:

- `<kansio>/kansio.txt` — kansion nimi ensimmäisellä rivillä, sen jälkeen
  kuvaus ja halutessa rivi `Kansikuva: tiedosto.jpg`. Katselimella
  muokattavissa.
- `.albumit/<nimi>.txt` — albumit (ks. alla).
- `.comments/<kuva>.xml` — digiKamin vanhat sivutiedostot luetaan, jos
  kuvassa itsessään ei ole tekstiä; katselin siirtää tekstin kuvaan, kun
  sitä muokataan.

### Mihin tiedot tallennetaan

| Tieto | Kentät |
|---|---|
| Kuvateksti | XMP `dc:description`, EXIF `ImageDescription` ja `XPComment` (Windowsin Kommentit); vanhat kopiot (EXIF `UserComment`, IPTC-kuvateksti, `.comments`) tyhjennetään |
| Paikka | XMP `Iptc4xmpCore:Location`, IPTC `Sub-location` |
| Kuvausaika | EXIF `DateTimeOriginal` ja XMP-päivämäärät |

Muokkaus päivittää tiedoston muutosajan, joten `julkaise.sh` (rsync)
huomaa muuttuneet kuvat.

## Katselin

    python3 viewer.py            # vain katselu
    python3 viewer.py --edit     # muokkaus käytössä

Avaa selaimeen osoitteen `http://127.0.0.1:8000/` ja näyttää asetusten
kuvakansion (tai komennolla annetun kansion). Palvelin näkyy vain omalle
koneelle. Muokattavat asiat:

- kuvateksti, paikka ja kuvausaika (koko kuvan näkymässä)
- kansion nimi, kuvaus ja kansikuva
- albumit: 📚-painikkeella kuva albumiin, 📚 Albumit -näkymässä kuvien
  järjestys (vetämällä tai nuolilla) sekä tekstit kuvien väliin

Jokainen muutos kirjataan vanhoine arvoineen tiedostoon
`~/.local/share/kuva/muokkaukset.jsonl`, joten mitään ei menetetä.

## Albumit

Albumi on tekstitiedosto `GALLERIA/.albumit/<nimi>.txt`. Kuvat pysyvät
paikallaan; albumi vain luettelee ne:

    Mökkikesät 1979–1985
    Katsojat: anna, pekka
    Kansikuva: 1979c/1979c-001.jpg

    # Kesä 1979
    Muistoja **Lintukodosta**.

    1979c/1979c-001.jpg
    1979c/1979c-002.jpg

- 1. rivi on albumin nimi.
- `Katsojat:` (valinnainen) — tunnukset, jotka näkevät tämän albumin
  mutta eivät mitään muuta.
- `Kansikuva:` (valinnainen).
- Kuvat ja tekstit näytetään tiedoston järjestyksessä. Teksteissä toimii
  pieni osa Markdownia: `# ` ja `## ` otsikot, tyhjä rivi kappaleiden
  välissä, `**lihavointi**`, `*kursiivi*`.

Albumia on helpointa muokata katselimella, mutta tiedostoa voi muokata myös
tekstieditorilla.

## Verkkogalleria ja julkaisu

`gallery.py` tekee kuvakansiosta kansion, jossa on sivu kustakin kansiosta
ja albumista, hakusivu sekä verkkoon pienennetyt kuvat (enintään 2000
pikseliä, ilman GPS-tietoja ym.). Uudelleenajo käsittelee vain muuttuneet
kuvat.

`julkaise.sh` tekee koko julkaisun:

1. kopioi kuvat palvelimelle rsyncillä (poistetut ja muuttuneet kuvat
   siirtyvät palvelimella kansioon `poistetut/<päivä>/`, eivät katoa)
2. kopioi `gallery.py`:n palvelimelle
3. rakentaa gallerian palvelimella verkkosivun kansioon

Julkaise aina samalta koneelta, jossa pääkopiot ovat.

### Salasanat (Apache, tehdään kerran palvelimella)

Galleria näkyy vain salasanalla. Tee palvelimelle salasanatiedosto
verkkosivun kansion ulkopuolelle ja `.htaccess` gallerian kansioon; ohjeet
ovat `julkaise.sh`-tiedoston lopussa. Uusi tunnus lisätään näin
(**ilman** `-c`-valitsinta, joka tyhjentäisi tiedoston):

    htpasswd /polku/.htpasswd-kuvat anna

Asetuksen `KAIKKI` tunnukset näkevät koko gallerian; muut tunnukset vain
ne albumit, joiden `Katsojat:`-rivillä ne ovat.

## Windows

Windows-koneelta voi käyttää Linux-koneen katselinta SSH-tunnelin kautta,
jolloin kuvia ei tarvitse kopioida kahteen paikkaan. Linux-koneella pitää
olla SSH-palvelin (`sudo apt install openssh-server`). Muuta
`katselin.bat`- ja `julkaise.bat`-tiedostojen alkuun oma tunnus ja
Linux-koneen osoite ja kopioi ne Windowsin työpöydälle. Kaksoisnapsautus
kysyy salasanan ja avaa katselimen selaimeen.

Toinen tapa on asentaa ohjelmat Windowsin WSL:ään, mutta silloin kuvista on
kaksi pääkopiota, jotka pitää pitää samoina (esim. Syncthingillä).

---

## English summary

**Kuva** is a small set of Python tools for a family photo archive:

- **viewer.py** — a local web app to browse pictures and edit captions,
  places and dates. They are written into the picture files themselves
  (XMP/EXIF/IPTC, via ExifTool), so they travel with the pictures. Every
  edit is logged with the old value.
- **gallery.py** — builds a static, password-protected web gallery (plain
  HTML, no database) that runs on ordinary shared hosting with Apache.
- **Albums** — text files listing pictures from anywhere in the archive, in
  their own order, with Markdown texts between pictures. Pictures aren't
  copied (hard links on the server). An album can be shared with logins
  that see nothing else (Apache Basic Auth, per-album `.htaccess`).
- **julkaise.sh** — publishes with rsync, keeping deleted and changed files
  in a dated backup folder on the server.

Requirements: Linux or WSL, Python 3.9+, Pillow, ExifTool. Copy
`asetukset.esimerkki.conf` to `asetukset.conf` and edit it. The user
interface and messages are in Finnish.

## Lisenssi / License

MIT, ks. [LICENSE](LICENSE).
