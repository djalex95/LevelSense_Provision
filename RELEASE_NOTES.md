# LevelSense-Provision

Das Tool liegt seit 2.0.0 in einem eigenen Repository und zaehlt eigene
Versionen. Bis `LevelSense-Provision_v1.1.3.exe` lag es als
`tools/provision/` im Repository `BootloaderCube` und lief unter dessen
Versionsnummer mit, obwohl es sich unabhaengig vom Bootloader-Binary
aendert. Freigabe per Tag `vX.Y.Z`.

## 2.1.0

**Sicherung vor dem Schreiben.** Das Tool liest jetzt vor dem ersten
Schreibzugriff Flash, OTP und UID aus und legt sie mit Pruefsummen im Ordner
`Sicherungen` neben der exe ab. Schlaegt das fehl, schreibt es nichts auf das
Geraet. Ordner und Abschalten: in der Oberflaeche oder per `--sicherung
ORDNER` und `--ohne-sicherung`. Die Dateien enthalten Kalibrierung und
moeglicherweise die PIN, also vertraulich behandeln.

## 2.0.1

**Platinen-Buchstabe.** Die Oberflaeche nahm jedes Zeichen an und schrieb
es ins OTP. Der Eintrag war fuer die Firmware ungueltig, der Platz aber
verbraucht. Jetzt geht nur A bis Z, geprueft vor dem ersten Zugriff auf
das Geraet.

**App-Dateien.** Eine `.elf` oder ein Hex ohne Metadaten liess sich als App
flashen, der Bootloader startete sie danach nicht. Beides wird abgelehnt,
ebenso eine zu grosse Datei und eine `.bin`, deren Name eine andere
Hardware-Variante nennt.

**Tests** ohne Geraet: `python -m unittest discover -s tests`. Sie laufen
auch vor jeder Freigabe.

## 2.0.0

**Bin-Dateien liessen sich nicht flashen.** Das Tool reichte die Datei
ohne Zieladresse an STM32_Programmer_CLI weiter. Bei einer `.elf` oder
`.hex` geht das, weil die Adresse darin steht - eine `.bin` wies das CLI
mit "You must enter the write address" ab, betraf also genau die Dateien
aus den Releases. Das Tool setzt die Adressen jetzt selbst ein
(Bootloader 0x08000000, App 0x08008000, aus `dfu_common.h`).

**Metadaten-Seite zu einer App-.bin.** Eine `.bin` enthaelt nur die App;
ohne die Metadaten haelt der Bootloader sie fuer ungueltig und startet
sie nicht. Beim Update ueber Funk schreibt der Bootloader die Seite
selbst, beim Flashen per ST-Link bisher niemand. Das Tool berechnet
Groesse und CRC32 jetzt aus der Datei und schreibt die Seite mit. Ein
kombiniertes App+Meta-Hex bringt sie weiterhin selbst mit.

**Eigene Versionsnummer.** Das Tool meldet seine Version beim Start und
per `--version`, die Oberflaeche zeigt sie im Fenstertitel. Die 2.0.0
liegt bewusst ueber allen bisher ausgelieferten exe-Nummern, damit die
Reihenfolge eindeutig bleibt.

**Eigenes Repository.** Der Bootloader wird per ST-Link geflasht und
aendert sich selten, das Tool haeufiger - zusammen in einem Repository
haetten beide entweder dieselbe Nummer tragen oder sich die Release-Liste
teilen muessen. Die Flash- und OTP-Adressen bleiben Kopien aus den
anderen beiden Repositories und sind im Quelltext als solche
gekennzeichnet.

## In LevelSense-Provision_v1.1.3.exe (unter Bootloader-Version)

**Variantenliste in einer Textdatei.** Die moeglichen Hardware-Varianten
standen bisher im Quelltext; jede neue Platine haette eine neue exe
gebraucht. Sie stehen jetzt in `varianten.txt` neben der exe, eine Zeile
je Variante (`1004 = Beschreibung`). Das Tool legt die Datei beim ersten
Start selbst an, liest sie bei jedem Start neu und zeigt unten im
Fenster, welche Liste gerade gilt. Kaputte Zeilen brechen mit Angabe der
Zeilennummer ab, statt eine halb gelesene Liste zu verwenden - am Ende
steht ein unwiderruflicher OTP-Eintrag. Aus demselben Grund laesst sich
die Variante in der Oberflaeche nicht mehr frei hineintippen, sondern nur
noch aus der Liste waehlen, und die Kommandozeile akzeptiert keine
abgekuerzten Optionen mehr.

**Variante 1000 in der Auswahl.** Die Auswahl kannte nur die beiden
V2-Varianten; eine V1-Platine liess sich damit nicht in Betrieb nehmen.

## In LevelSense-Provision_v1.1.2.exe

Erste Fassung: flasht per ST-Link den Bootloader (optional das
kombinierte App+Meta-Hex) und schreibt die Hardware-Kennung ins OTP -
mit Ist-Zustands-Pruefung, Korrektur-Slots und Kontroll-Lesen.
Oberflaeche oder Kommandozeile, `--dry-run` zum Kennenlernen.
