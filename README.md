# LevelSense-Provision

Erstinbetriebnahme des NMEA2000-Fuellstandsensors: `provision.py` flasht
per ST-Link den Bootloader (optional dazu die App) und schreibt die
Hardware-Kennung (Variante + Platinen-Buchstabe, z. B. `1003A`) in den
OTP-Bereich des STM32G0B1.

Das Tool gehoerte bis 1.1.3 als `tools/provision/` zum Repository
`BootloaderCube` und lief unter dessen Versionsnummer mit. Seit 2.0.0
liegt es hier und zaehlt eigene Versionen.

Voraussetzungen: Python 3, STM32CubeProgrammer (`STM32_Programmer_CLI`
wird automatisch gesucht; sonst `--cli` oder Umgebungsvariable
`STM32_CLI`), ST-Link am Geraet.

Aufruf ohne Argumente startet die Oberflaeche:

    python provision.py

Automatisiert:

    python provision.py --variant 1003 --rev A \
        --boot Bootloader_v1.1.3.bin --dry-run

Als Bootloader- und App-Datei gehen `.elf`, `.hex` und `.bin`. Eine
`.elf` oder `.hex` bringt ihre Zieladresse mit; fuer eine `.bin` setzt das
Tool sie selbst ein (Bootloader 0x08000000, App 0x08008000). Zu einer
App-`.bin` schreibt es zusaetzlich die Metadaten-Seite (0x0801E800) mit
Groesse und CRC32 - ohne die startet der Bootloader die App nicht. Ein
kombiniertes App+Meta-Hex bringt sie schon mit.

`--dry-run` zeigt alle Aufrufe, schreibt aber nichts - zum Kennenlernen
empfohlen. Das OTP ist unwiderruflich: jedes Doppelwort nur EINMAL
beschreibbar. Das Tool schreibt deshalb immer in den ersten leeren
Slot, ueberspringt das Schreiben, wenn der Wunschzustand schon gilt,
und legt bei Abweichung einen Korrektur-Slot an (16 Slots insgesamt).

## Variantenliste

Die auswaehlbaren Hardware-Varianten stehen in `varianten.txt` neben der
exe (beim Start aus dem Quelltext: neben `provision.py`). Je Zeile eine
Variante:

    1004 = Drucksensor V3 +/-2 kPa

Alles ab `#` ist Kommentar. Fehlt die Datei, legt das Tool sie beim Start
aus der eingebauten Liste an. Eine neue Platine braucht damit keine neue
exe - Zeile anhaengen, Tool neu starten. Ein anderer Pfad geht per
`--varianten DATEI`.

Die Nummer landet unwiderruflich im OTP und muss zu der Variante passen,
fuer die die Firmware gebaut wurde (`Core/Inc/variants/<Nummer>/` im
Repository `CAN_FuellstandsensorBLE`). Deshalb bricht das Tool bei einer
unverstandenen Zeile mit Zeilennummer ab, statt den Rest zu verwenden.

## Konstanten aus den anderen Repositories

Zwei Bloecke am Anfang von `provision.py` sind Kopien und muessen mit den
Originalen uebereinstimmen:

- Flash-Layout (`BOOT_ADDR`, `APP_ADDR`, `META_ADDR`, `META_MAGIC`) aus
  `Core/Inc/dfu_common.h` in `BootloaderCube`
- OTP-Layout (`OTP_ADDR`, `OTP_SLOTS`, `OTP_MAGIC`, `SLOT_SIZE`) aus
  `Core/Inc/hw_otp.h` in `CAN_FuellstandsensorBLE`

Beide sind seit der ersten Fassung unveraendert. Aendert sich dort etwas,
gehoert es hier nachgezogen, und das ist eine groessere Aenderung im Sinne
der Versionsnummer. Details zum OTP: Issue djalex95/LevelsensorV1#2.

## Versionsnummern

Die Nummer hat drei Stellen, X.Y.Z, und jede Stelle hat eine feste
Bedeutung: **X** steigt bei einer groesseren Aenderung, **Y** wenn ein
kleineres Feature dazukommt, **Z** bei Bugfixes. Das gilt gleich in allen
Repositories des Projekts.

Die Nummer steht in `TOOL_VERSION` in `provision.py`. Freigegeben wird
ueber einen Tag `vX.Y.Z`; die CI baut daraufhin die `.exe` und bricht ab,
wenn Tag und `TOOL_VERSION` nicht zusammenpassen.
