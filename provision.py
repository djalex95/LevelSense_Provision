#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
provision.py - Erstinbetriebnahme des Fuellstandsensors (Issue
djalex95/LevelsensorV1#2, Paket d).

Flasht per ST-Link den Bootloader (und optional die App) und
schreibt die Hardware-Kennung (Variante + Platinen-
Buchstabe, z. B. 1003A) in den OTP-Bereich des STM32G0B1. Setzt auf
STM32_Programmer_CLI (STM32CubeProgrammer) auf und sucht das Programm
selbst; alternativ Pfad per --cli oder Umgebungsvariable STM32_CLI.

Ohne Argumente startet eine kleine Oberflaeche (tkinter). Fuer
Automatisierung: provision.py --variant 1003 --rev A [--boot X.elf]
[--app X.hex] [--dry-run].

Vor dem ersten Schreibzugriff sichert das Tool Flash, OTP und UID in den
Ordner "Sicherungen" neben der exe (--sicherung / --ohne-sicherung).

elf und hex bringen ihre Zieladresse mit, eine .bin nicht - fuer .bin
setzt das Tool die Adressen aus dfu_common.h ein (Bootloader 0x08000000,
App 0x08008000). Zu einer App-.bin schreibt es zusaetzlich die
Metadaten-Seite, ohne die der Bootloader die App nicht startet.

Die Liste der Hardware-Varianten steht in varianten.txt NEBEN der exe (bzw.
neben diesem Skript). Eine neue Platine braucht damit keine neue exe: Zeile
"1004 = Beschreibung" anhaengen und das Tool neu starten. Fehlt die Datei,
legt das Tool sie beim Start aus der eingebauten Liste an; geht auch das
nicht, gilt die eingebaute Liste. Anderer Pfad per --varianten.

OTP-Layout: dokumentierte Kopie aus hw_otp.h (Firmware-Repo,
Core/Inc/hw_otp.h - DIE Quelle der Wahrheit):
  Basis 0x1FFF7000, 16 Slots a 8 Byte, letzter gueltiger Slot gilt.
  Slot: magic u16 = 0x4857, variant u16, rev u8 ('A'..'Z'),
        check u8 = ~(XOR der 5 Nutzbytes), reserved u16 = 0.
Jedes OTP-Doppelwort ist wegen der Flash-ECC nur EINMAL beschreibbar.
Eine Korrektur ist deshalb ein NEUER Slot; dieses Tool schreibt immer
in den ersten leeren Slot und prueft vorher, ob der Wunschzustand
schon gilt (dann schreibt es nichts).
"""

import argparse
import datetime
import glob
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

# ---- Version des Tools ----
# Das Tool zaehlt seit dieser Nummer getrennt vom Bootloader: bis
# LevelSense-Provision_v1.1.3.exe lief es unter BL_VERSION mit, obwohl es
# sich unabhaengig vom Bootloader-Binary aendert. Die 2.0.0 markiert den
# Wechsel und liegt ueber allen bisher ausgelieferten exe-Nummern, damit
# die Reihenfolge eindeutig bleibt. Freigabe per Tag vX.Y.Z in diesem
# Repository; die CI prueft, dass Tag und diese Zahl zusammenpassen.
TOOL_VERSION = "2.1.0"

# ---- Flash-Layout ----
# Kopie aus Core/Inc/dfu_common.h im Repository BootloaderCube. Die vier
# Werte muessen mit dem Bootloader uebereinstimmen - sonst landet die App
# an der falschen Stelle oder der Bootloader findet ihre Metadaten nicht.
# Aendert sich das Layout dort, gehoert die Aenderung hier nachgezogen
# und ist eine groessere Aenderung im Sinne der Versionsnummer.
BOOT_ADDR = 0x08000000
APP_ADDR = 0x08008000
META_ADDR = 0x0801E800
META_MAGIC = 0xB007A99C
APP_MAX = 90 * 1024
FLASH_SIZE = 128 * 1024

# ---- OTP-Konstanten ----
# Kopie aus Core/Inc/hw_otp.h im Repository CAN_FuellstandsensorBLE,
# dieselbe Bedingung wie beim Flash-Layout.
OTP_ADDR = 0x1FFF7000
OTP_SLOTS = 16
OTP_MAGIC = 0x4857
SLOT_SIZE = 8
OTP_SIZE = 1024         # ganzer OTP-Bereich, die Slots belegen nur den Anfang

# ---- Sicherung ----
UID_ADDR = 0x1FFF7590
UID_SIZE = 12
SICHERUNG_ORDNER = "Sicherungen"

# ---- Hardware-Varianten ----
# Nur der Ausgangspunkt: diese Liste gilt, solange keine varianten.txt
# daneben liegt, und liefert den Inhalt, wenn das Tool die Datei anlegt.
# Die gueltige Liste kommt zur Laufzeit aus varianten_lesen().
VARIANTEN_EINGEBAUT = {
    1000: "Drucksensor V1 (24 Bit)",
    1001: "Drucksensor V2 +/-10 kPa",
    1003: "Drucksensor V2 +/-1 kPa",
}

VARIANTEN_DATEI = "varianten.txt"

VARIANTEN_KOPF = """\
# Hardware-Varianten fuer die Erstinbetriebnahme.
#
# Je Zeile eine Variante:  <Nummer> = <Beschreibung>
# Alles ab '#' ist Kommentar, Leerzeilen werden ueberlesen.
#
# Eine neue Platine wird hier einfach angehaengt - das Tool muss dafuer
# nicht neu gebaut werden. Nach dem Bearbeiten das Tool neu starten.
#
# Die Nummer landet UNWIDERRUFLICH im OTP des Controllers und muss zu der
# Variante passen, fuer die die Firmware gebaut wurde (HW_VARIANT bzw.
# Core/Inc/variants/<Nummer>/ im Firmware-Repo). Eine falsche Nummer
# stellt das Geraet auf NMEA2000 stumm und laesst sich nicht zuruecknehmen.
"""


def basis_verzeichnis():
    """Ordner, in dem varianten.txt gesucht wird: bei der PyInstaller-exe
    der Ordner der exe. NICHT sys._MEIPASS - das ist das temporaere
    Entpackverzeichnis und beim naechsten Start wieder weg."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def sicherung_standard():
    return os.path.join(basis_verzeichnis(), SICHERUNG_ORDNER)


def varianten_zerlegen(text, pfad):
    """Dateiinhalt -> dict. Bricht bei der ersten unverstandenen Zeile ab:
    eine halb gelesene Liste waere hier gefaehrlicher als gar keine, weil
    am Ende ein unwiderruflicher OTP-Eintrag steht."""
    varianten = {}
    for nr, zeile in enumerate(text.splitlines(), 1):
        roh = zeile.split("#", 1)[0].strip()
        if not roh:
            continue
        if "=" not in roh:
            raise SystemExit(
                "%s, Zeile %d: erwartet wird '<Nummer> = <Beschreibung>', "
                "gelesen wurde: %s" % (pfad, nr, zeile.strip()))
        links, rechts = roh.split("=", 1)
        links, rechts = links.strip(), rechts.strip()
        if not links.isdigit():
            raise SystemExit("%s, Zeile %d: '%s' ist keine Variantennummer."
                             % (pfad, nr, links))
        nummer = int(links)
        if not 0 < nummer <= 0xFFFF:
            raise SystemExit(
                "%s, Zeile %d: Nummer %d liegt ausserhalb 1..65535 - im OTP "
                "steht ein 16-Bit-Wert." % (pfad, nr, nummer))
        if not rechts:
            raise SystemExit("%s, Zeile %d: Variante %d hat keine "
                             "Beschreibung." % (pfad, nr, nummer))
        if nummer in varianten:
            raise SystemExit("%s, Zeile %d: Variante %d steht doppelt in "
                             "der Liste." % (pfad, nr, nummer))
        varianten[nummer] = rechts
    if not varianten:
        raise SystemExit("%s enthaelt keine einzige Variante." % pfad)
    return varianten


def varianten_anlegen(pfad):
    """Datei aus der eingebauten Liste erzeugen. Schlaegt das fehl - etwa
    weil die exe in einem schreibgeschuetzten Ordner liegt -, ist das kein
    Grund abzubrechen."""
    try:
        with open(pfad, "w", encoding="utf-8") as f:
            f.write(VARIANTEN_KOPF)
            for k, v in sorted(VARIANTEN_EINGEBAUT.items()):
                f.write("%d = %s\n" % (k, v))
        return True
    except OSError:
        return False


def varianten_lesen(pfad=None):
    """Liefert (dict, Herkunft als Text fuer die Anzeige)."""
    ausdruecklich = pfad is not None
    if pfad is None:
        pfad = os.path.join(basis_verzeichnis(), VARIANTEN_DATEI)
    if os.path.isfile(pfad):
        try:
            roh = open(pfad, "rb").read()
        except OSError as fehler:
            raise SystemExit("%s ist nicht lesbar: %s" % (pfad, fehler))
        try:
            # utf-8-sig: der Editor unter Windows setzt gern eine BOM davor.
            text = roh.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = roh.decode("cp1252", errors="replace")
        return varianten_zerlegen(text, pfad), pfad
    if ausdruecklich:
        raise SystemExit("Variantenliste nicht gefunden: %s" % pfad)
    if varianten_anlegen(pfad):
        return dict(VARIANTEN_EINGEBAUT), "%s (neu angelegt)" % pfad
    return (dict(VARIANTEN_EINGEBAUT),
            "eingebaute Liste (%s liess sich nicht anlegen)" % pfad)


# ---- STM32_Programmer_CLI finden ----
CLI_KANDIDATEN = [
    r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin\STM32_Programmer_CLI.exe",
    r"C:\Program Files (x86)\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin\STM32_Programmer_CLI.exe",
]
CLI_GLOBS = [
    r"C:\ST\STM32CubeIDE_*\STM32CubeIDE\plugins\com.st.stm32cube.ide.mcu.externaltools.cubeprogrammer.*\tools\bin\STM32_Programmer_CLI.exe",
]


def cli_suchen(explizit=None):
    if explizit:
        if os.path.isfile(explizit):
            return explizit
        raise SystemExit("STM32_Programmer_CLI nicht gefunden: %s" % explizit)
    env = os.environ.get("STM32_CLI")
    if env and os.path.isfile(env):
        return env
    im_pfad = shutil.which("STM32_Programmer_CLI")
    if im_pfad:
        return im_pfad
    for k in CLI_KANDIDATEN:
        if os.path.isfile(k):
            return k
    for g in CLI_GLOBS:
        treffer = sorted(glob.glob(g))
        if treffer:
            return treffer[-1]  # neueste Version
    raise SystemExit(
        "STM32_Programmer_CLI nicht gefunden. STM32CubeProgrammer "
        "installieren oder Pfad per --cli / STM32_CLI angeben.")


def cli_aufruf(cli, args, dry):
    cmd = [cli, "-c", "port=SWD"] + args
    print(">", " ".join(cmd))
    if dry:
        return ""
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout or "") + (p.stderr or "")
    # Komplette Ausgabe zeigen - das CLI meldet Fehler teils NUR als
    # Text und liefert trotzdem Exit-Code 0.
    sys.stdout.write(out)
    if p.returncode != 0 or "Error" in out or "error" in out:
        raise SystemExit("STM32_Programmer_CLI meldet Fehler (Code %d)."
                         % p.returncode)
    return out


# ---- Slot-Logik (Spiegel von hw_otp.h) ----
def slot_check(magic, variant, rev):
    x = (magic & 0xFF) ^ (magic >> 8) ^ (variant & 0xFF) ^ (variant >> 8) ^ rev
    return (~x) & 0xFF


def buchstabe(text):
    """Platinen-Buchstabe pruefen. Alles ausser A..Z liest die Firmware als
    ungueltigen Slot - der Platz im OTP waere unwiderruflich verbraucht und
    das Geraet trotzdem ohne Kennung."""
    rev = (text or "").strip().upper()
    if len(rev) != 1 or not "A" <= rev <= "Z":
        raise SystemExit("Platinen-Buchstabe muss genau ein Buchstabe A..Z "
                         "sein, eingegeben ist: '%s'" % text)
    return rev


def slot_bytes(variant, rev):
    if not ord("A") <= rev <= ord("Z") or not 0 < variant <= 0xFFFF:
        raise ValueError("ungueltige Kennung %r/%r" % (variant, rev))
    return struct.pack("<HHBBH", OTP_MAGIC, variant, rev,
                       slot_check(OTP_MAGIC, variant, rev), 0)


def slot_parse(b):
    """(variant, rev) eines gueltigen Slots, None wenn leer/ungueltig."""
    magic, variant, rev, check, _res = struct.unpack("<HHBBH", b)
    if magic != OTP_MAGIC or not (ord('A') <= rev <= ord('Z')):
        return None
    if check != slot_check(magic, variant, rev):
        return None
    return variant, chr(rev)


def otp_lesen(cli, dry):
    """Liest die 128 Slot-Bytes; im Trockenlauf gilt das OTP als leer."""
    if dry:
        return b"\xFF" * (OTP_SLOTS * SLOT_SIZE)
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "otp.bin")
        cli_aufruf(cli, ["-r", "0x%08X" % OTP_ADDR,
                         "0x%X" % (OTP_SLOTS * SLOT_SIZE), f], dry)
        return open(f, "rb").read()


def otp_zustand(daten):
    """(letzter gueltiger Slot oder None, Index des ersten leeren Slots
    oder None)."""
    gueltig, frei = None, None
    for i in range(OTP_SLOTS):
        b = daten[i * SLOT_SIZE:(i + 1) * SLOT_SIZE]
        s = slot_parse(b)
        if s is not None:
            gueltig = s
        if b == b"\xFF" * SLOT_SIZE and frei is None:
            frei = i
    return gueltig, frei


def bereich_lesen(cli, adresse, laenge):
    """Liest einen Speicherbereich und prueft, dass er vollstaendig ist."""
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "bereich.bin")
        cli_aufruf(cli, ["-r", "0x%08X" % adresse, "0x%X" % laenge, f], False)
        try:
            with open(f, "rb") as datei:
                daten = datei.read()
        except OSError as fehler:
            raise SystemExit("Lesen @ 0x%08X fehlgeschlagen: %s"
                             % (adresse, fehler))
    if len(daten) != laenge:
        raise SystemExit("Lesen @ 0x%08X unvollstaendig: %d statt %d Byte."
                         % (adresse, len(daten), laenge))
    return daten


def sichern(cli, ordner, kennung):
    """Legt Flash, OTP und UID samt Pruefsummen in einem neuen Unterordner
    ab und liefert dessen Pfad - None bei einem leeren Neugeraet. Jeder
    Fehler bricht ab, damit nie ohne Sicherung geschrieben wird."""
    print("Sicherung lesen ...")
    teile = {
        "flash.bin": bereich_lesen(cli, BOOT_ADDR, FLASH_SIZE),
        "otp.bin": bereich_lesen(cli, OTP_ADDR, OTP_SIZE),
        "uid.bin": bereich_lesen(cli, UID_ADDR, UID_SIZE),
    }
    if not (teile["flash.bin"] + teile["otp.bin"]).strip(b"\xFF"):
        print("Flash und OTP sind leer - nichts zu sichern.")
        return None
    ziel = os.path.join(os.path.abspath(ordner), "%s_%s_%s" % (
        datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S"),
        "%u%s" % kennung if kennung else "ohne-Kennung",
        teile["uid.bin"].hex().upper()))
    try:
        os.makedirs(ziel)
        for name, daten in teile.items():
            with open(os.path.join(ziel, name), "wb") as f:
                f.write(daten)
            with open(os.path.join(ziel, name), "rb") as f:
                if f.read() != daten:
                    raise OSError("%s falsch zurueckgelesen" % name)
        with open(os.path.join(ziel, "SHA256.txt"), "w",
                  encoding="ascii", newline="\n") as f:
            for name, daten in teile.items():
                f.write("%s *%s\n" % (hashlib.sha256(daten).hexdigest(), name))
    except OSError as fehler:
        raise SystemExit("Sicherung nicht moeglich, es wurde nichts auf das "
                         "Geraet geschrieben: %s" % fehler)
    print("Gesichert: %s" % ziel)
    return ziel


def ist_bin(pfad):
    return os.path.splitext(pfad)[1].lower() == ".bin"


def flashen(cli, pfad, adresse, was, dry):
    """elf und hex bringen ihre Zieladresse mit, eine .bin nicht - ohne
    Adresse bricht STM32_Programmer_CLI mit "You must enter the write
    address" ab. Die Adressen stehen in dfu_common.h."""
    if ist_bin(pfad):
        print("%s flashen: %s -> 0x%08X" % (was, pfad, adresse))
        cli_aufruf(cli, ["-d", pfad, "0x%08X" % adresse, "-v"], dry)
    else:
        print("%s flashen: %s" % (was, pfad))
        cli_aufruf(cli, ["-d", pfad, "-v"], dry)


def hex_adressen(pfad):
    """(Startadresse, Laenge) aller Datensaetze einer Intel-Hex-Datei."""
    basis, bereiche = 0, []
    with open(pfad, "r", encoding="ascii", errors="replace") as f:
        for nr, zeile in enumerate(f, 1):
            zeile = zeile.strip()
            if not zeile:
                continue
            try:
                if zeile[0] != ":":
                    raise ValueError
                b = bytes.fromhex(zeile[1:])
                if len(b) != b[0] + 5 or sum(b) & 0xFF:
                    raise ValueError
            except (ValueError, IndexError):
                raise SystemExit("%s, Zeile %d ist kein gueltiges Intel-Hex."
                                 % (pfad, nr))
            if b[3] == 0:
                bereiche.append((basis + (b[1] << 8 | b[2]), b[0]))
            elif b[3] == 2:
                basis = (b[4] << 8 | b[5]) << 4
            elif b[3] == 4:
                basis = (b[4] << 8 | b[5]) << 16
    return bereiche


def dateien_pruefen(variant, boot, app):
    """Alles, was sich ohne Geraet pruefen laesst, bevor irgendetwas
    geschrieben wird."""
    for pfad in (boot, app):
        if pfad and not os.path.isfile(pfad):
            raise SystemExit("Datei nicht gefunden: %s" % pfad)
    if not app:
        return
    name = os.path.basename(app)
    treffer = re.search(r"hwv?[_-]?(\d{4})(?!\d)", name, re.IGNORECASE)
    if treffer and int(treffer.group(1)) != variant:
        raise SystemExit(
            "Die App-Datei ist fuer Variante %s, gewaehlt ist %d: %s"
            % (treffer.group(1), variant, name))
    endung = os.path.splitext(app)[1].lower()
    if endung == ".bin":
        groesse = os.path.getsize(app)
        if not 0 < groesse <= APP_MAX:
            raise SystemExit("App hat %d Byte, erlaubt sind 1..%d."
                             % (groesse, APP_MAX))
    elif endung == ".hex":
        # Ohne Metadaten-Seite startet der Bootloader die App nicht.
        if not any(a <= META_ADDR < a + n for a, n in hex_adressen(app)):
            raise SystemExit(
                "%s enthaelt keine Metadaten, der Bootloader wuerde die App "
                "nicht starten. Bitte die .bin oder das kombinierte "
                "App+Meta-Hex verwenden." % name)
    else:
        raise SystemExit(
            "Als App gehen nur .bin oder App+Meta-Hex. Einer %s fehlen die "
            "Metadaten, der Bootloader wuerde die App nicht starten."
            % (endung or "Datei ohne Endung"))


def meta_bytes(roh):
    """Metadaten-Seite zu einer App-.bin: magic, Groesse, CRC32, reserved.
    Layout und CRC (IEEE/zlib) wie in dfu_common.h bzw. main.c."""
    return struct.pack("<IIII", META_MAGIC, len(roh),
                       zlib.crc32(roh) & 0xFFFFFFFF, 0xFFFFFFFF)


def provisionieren(cli, variant, rev, boot, app, dry, sicherung=None):
    """Fuehrt alles aus und liefert ein Ergebnis-Dict fuer die Anzeige:
    kennung, vorher (Tupel oder None), slot (Index oder None wenn nichts
    geschrieben wurde), boot/app (geflasht ja/nein), sicherung (Pfad oder
    None). sicherung = Ordner fuer die Sicherung vor dem Schreiben, None =
    keine."""
    rev = buchstabe(rev)
    dateien_pruefen(variant, boot, app)
    print("Geraet verbinden und OTP lesen ...")
    daten = otp_lesen(cli, dry)
    gilt, frei = otp_zustand(daten)
    vorher = gilt

    if gilt == (variant, rev):
        print("OTP meldet bereits %u%s - nichts zu schreiben." % gilt)
        schreiben = False
    else:
        if gilt is not None:
            print("ACHTUNG: OTP meldet bisher %u%s, es wird ein "
                  "Korrektur-Slot geschrieben." % gilt)
        if frei is None:
            raise SystemExit("Alle %d OTP-Slots sind belegt - keine "
                             "Korrektur mehr moeglich." % OTP_SLOTS)
        schreiben = True

    gesichert = None
    if sicherung and dry:
        print("Trockenlauf: Sicherung nach %s entfaellt." % sicherung)
    elif sicherung and (boot or app or schreiben):
        gesichert = sichern(cli, sicherung, gilt)

    if boot:
        flashen(cli, boot, BOOT_ADDR, "Bootloader", dry)
    if app:
        flashen(cli, app, APP_ADDR, "App", dry)
        if ist_bin(app):
            # Eine .bin ist nur die App. Ohne Metadaten-Seite haelt der
            # Bootloader sie fuer ungueltig und startet sie nicht - beim
            # Update ueber Funk schreibt er die Seite selbst, hier muss
            # das Tool es tun. Ein App+Meta-Hex bringt sie schon mit.
            roh = open(app, "rb").read()
            print("Metadaten @ 0x%08X: %d Byte, CRC32 0x%08X"
                  % (META_ADDR, len(roh), zlib.crc32(roh) & 0xFFFFFFFF))
            with tempfile.TemporaryDirectory() as d:
                f = os.path.join(d, "meta.bin")
                open(f, "wb").write(meta_bytes(roh))
                cli_aufruf(cli, ["-d", f, "0x%08X" % META_ADDR, "-v"], dry)

    slot_geschrieben = None
    if schreiben:
        adr = OTP_ADDR + frei * SLOT_SIZE
        print("OTP-Slot %d @ 0x%08X schreiben: %u%s (unwiderruflich!)"
              % (frei, adr, variant, rev))
        # Bewusst als Bin-Datei statt -w64: das CLI legte beim -w64 die
        # obere 32-Bit-Haelfte an die niedrige Adresse (beobachtet mit
        # v2.23.0) - der Datei-Download schreibt bytegenau.
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "slot.bin")
            open(f, "wb").write(slot_bytes(variant, ord(rev)))
            cli_aufruf(cli, ["-d", f, "0x%08X" % adr], dry)
        # Kontrolle durch Zuruecklesen
        daten = otp_lesen(cli, dry)
        gilt, _ = otp_zustand(daten)
        if not dry and gilt != (variant, rev):
            raise SystemExit("Kontroll-Lesen widerspricht: OTP meldet %r."
                             % (gilt,))
        print("Kontrolle ok: OTP meldet jetzt %u%s." % (variant, rev))
        slot_geschrieben = frei

    print("Reset ...")
    cli_aufruf(cli, ["-rst"], dry)
    print("Fertig.")
    return {
        "kennung": "%u%s" % (variant, rev),
        "vorher": vorher,
        "slot": slot_geschrieben,
        "boot": bool(boot),
        "app": bool(app),
        "sicherung": gesichert,
    }


# ---- Oberflaeche ----
def gui(cli, varianten, quelle, sicherung):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    win = tk.Tk()
    win.title("LevelSense provisionieren %s" % TOOL_VERSION)

    tk.Label(win, text="Hardware-Variante:").grid(row=0, column=0, sticky="w",
                                                  padx=8, pady=4)
    var_wahl = ttk.Combobox(win, width=32, state="readonly", values=[
        "%d  -  %s" % (k, v) for k, v in sorted(varianten.items())])
    var_wahl.current(len(varianten) - 1)
    var_wahl.grid(row=0, column=1, padx=8, pady=4)

    tk.Label(win, text="Platinen-Buchstabe:").grid(row=1, column=0, sticky="w",
                                                   padx=8, pady=4)
    rev_wahl = ttk.Combobox(win, width=4, state="readonly",
                            values=[chr(c) for c in range(ord('A'), ord('Z') + 1)])
    rev_wahl.current(0)
    rev_wahl.grid(row=1, column=1, sticky="w", padx=8, pady=4)

    pfade = {"boot": None, "app": None}

    def datei(schluessel, knopf, muster):
        p = filedialog.askopenfilename(filetypes=muster)
        if p:
            pfade[schluessel] = p
            knopf.config(text=os.path.basename(p))

    boot_knopf = tk.Button(win, text="Bootloader waehlen (elf/hex/bin) ...",
                           command=lambda: datei("boot", boot_knopf,
                           [("Firmware", "*.elf *.hex *.bin"), ("alle", "*")]))
    boot_knopf.grid(row=2, column=0, columnspan=2, sticky="we", padx=8, pady=4)
    app_knopf = tk.Button(win, text="Optional: App waehlen (hex/bin) ...",
                          command=lambda: datei("app", app_knopf,
                          [("App", "*.hex *.bin"), ("alle", "*")]))
    app_knopf.grid(row=3, column=0, columnspan=2, sticky="we", padx=8, pady=4)

    # Bestaetigung mit "in dieser Sitzung nicht mehr fragen" (bewusst
    # nur im Speicher - beim naechsten Start fragt das Tool wieder).
    nicht_fragen = {"aktiv": False}

    def bestaetigen(variant, rev):
        if nicht_fragen["aktiv"]:
            return True
        dlg = tk.Toplevel(win)
        dlg.title("OTP schreiben?")
        dlg.grab_set()
        tk.Label(dlg, justify="left", padx=12, pady=8, text=(
            "Variante %d%s wird UNWIDERRUFLICH in das OTP geschrieben\n"
            "(bzw. als Korrektur-Slot ergaenzt).\n\n"
            "Ist der Wunschzustand schon gesetzt, wird nichts geschrieben."
            % (variant, rev))).grid(row=0, column=0, columnspan=2)
        haken = tk.BooleanVar(value=False)
        tk.Checkbutton(dlg, text="In dieser Sitzung nicht mehr fragen",
                       variable=haken).grid(row=1, column=0, columnspan=2,
                                            sticky="w", padx=12)
        antwort = {"ok": False}

        def ok():
            antwort["ok"] = True
            nicht_fragen["aktiv"] = haken.get()
            dlg.destroy()

        tk.Button(dlg, text="Fortfahren", command=ok).grid(
            row=2, column=0, pady=8, padx=12, sticky="e")
        tk.Button(dlg, text="Abbrechen", command=dlg.destroy).grid(
            row=2, column=1, pady=8, padx=12, sticky="w")
        win.wait_window(dlg)
        return antwort["ok"]

    # Ergebnis des letzten Sensors
    tk.Label(win, text="Letzter Sensor:", anchor="w").grid(
        row=5, column=0, sticky="w", padx=8)
    ergebnis_feld = tk.Label(win, justify="left", anchor="w", relief="sunken",
                             padx=8, pady=6, text="- noch keiner -")
    ergebnis_feld.grid(row=6, column=0, columnspan=2, sticky="we",
                       padx=8, pady=(0, 8))

    # Protokoll im Fenster statt Terminal: die exe wird ohne Konsole
    # gebaut (--windowed), alle print()-Ausgaben inkl. der
    # CubeProgrammer-Meldungen landen hier.
    tk.Label(win, text="Protokoll:", anchor="w").grid(
        row=7, column=0, sticky="w", padx=8)
    log_feld = tk.Text(win, height=14, width=72, state="disabled",
                       font=("Consolas", 8))
    log_feld.grid(row=8, column=0, columnspan=2, sticky="nsew",
                  padx=8, pady=(0, 8))

    # Damit im Zweifel sichtbar ist, WELCHE Liste gerade gilt - die Datei
    # neben der exe oder die eingebaute.
    tk.Label(win, text="Variantenliste: %s" % quelle, anchor="w",
             fg="#555555").grid(row=9, column=0, columnspan=2, sticky="we",
                                padx=8, pady=(0, 6))

    class FensterLog:
        def write(self, s):
            log_feld.config(state="normal")
            log_feld.insert("end", s)
            log_feld.see("end")
            log_feld.config(state="disabled")
            win.update_idletasks()

        def flush(self):
            pass

    sys.stdout = FensterLog()
    sys.stderr = sys.stdout

    def ergebnis_text(e):
        zeilen = ["Kennung: %s" % e["kennung"]]
        if e["vorher"] is None:
            zeilen.append("Zustand vorher: OTP leer (Neugeraet)")
        elif e["slot"] is None:
            zeilen.append("Zustand vorher: %u%s - war schon richtig gesetzt"
                          % e["vorher"])
        else:
            zeilen.append("Zustand vorher: %u%s - korrigiert" % e["vorher"])
        if e["slot"] is None:
            zeilen.append("Geschriebener Slot: keiner (nichts zu tun)")
        else:
            zeilen.append("Geschriebener Slot: %d (Kontroll-Lesen ok)"
                          % e["slot"])
        zeilen.append("Bootloader geflasht: %s"
                      % ("ja" if e["boot"] else "nein"))
        zeilen.append("App+Meta geflasht: %s" % ("ja" if e["app"] else "nein"))
        zeilen.append("Sicherung: %s" % (
            os.path.basename(e["sicherung"]) if e["sicherung"] else "keine"))
        return "\n".join(zeilen)

    def los():
        variant = int(var_wahl.get().split()[0])
        try:
            rev = buchstabe(rev_wahl.get())
            dateien_pruefen(variant, pfade["boot"], pfade["app"])
        except SystemExit as fehler:
            messagebox.showerror("Eingabe pruefen", str(fehler))
            return
        if not bestaetigen(variant, rev):
            return
        start_knopf.config(state="disabled", text="Laeuft ...")
        win.update()
        try:
            e = provisionieren(cli, variant, rev, pfade["boot"],
                               pfade["app"], dry=False,
                               sicherung=ziel["ordner"] if sichern_an.get()
                               else None)
            ergebnis_feld.config(text=ergebnis_text(e))
        except SystemExit as fehler:
            ergebnis_feld.config(text="FEHLER: %s" % fehler)
            messagebox.showerror("Fehler", str(fehler))
        finally:
            start_knopf.config(state="normal", text="Provisionieren")

    # Sicherung: Haken steht bei jedem Start wieder, ausser das Tool wurde
    # mit --ohne-sicherung aufgerufen.
    ziel = {"ordner": sicherung or sicherung_standard()}
    sichern_an = tk.BooleanVar(value=sicherung is not None)

    def ordner_waehlen():
        p = filedialog.askdirectory(initialdir=os.path.dirname(ziel["ordner"]))
        if p:
            ziel["ordner"] = os.path.normpath(p)
            ordner_feld.config(text=ziel["ordner"])

    aktion = tk.Frame(win)
    aktion.grid(row=4, column=0, columnspan=2, sticky="we", padx=8, pady=4)
    aktion.columnconfigure(0, weight=1)
    tk.Checkbutton(aktion, text="Vorher Flash, OTP und UID sichern nach:",
                   variable=sichern_an).grid(row=0, column=0, sticky="w")
    tk.Button(aktion, text="Ordner ...", command=ordner_waehlen).grid(
        row=0, column=1, sticky="e")
    ordner_feld = tk.Label(aktion, text=ziel["ordner"], anchor="w",
                           justify="left", wraplength=500, fg="#555555")
    ordner_feld.grid(row=1, column=0, columnspan=2, sticky="we", padx=20)
    start_knopf = tk.Button(aktion, text="Provisionieren", command=los)
    start_knopf.grid(row=2, column=0, columnspan=2, pady=8)
    win.mainloop()


def main():
    # In der --windowed-exe gibt es keine Konsole: sys.stdout/err sind
    # dort None. Damit print() im Kommandozeilen-Betrieb der exe nicht
    # stolpert, notfalls ins Leere schreiben (die GUI leitet ohnehin
    # in ihr Protokollfeld um).
    if sys.stdout is None or sys.stderr is None:
        class _Leer:
            def write(self, s):
                pass

            def flush(self):
                pass
        if sys.stdout is None:
            sys.stdout = _Leer()
        if sys.stderr is None:
            sys.stderr = _Leer()

    # --varianten muss vor dem Aufbau des Parsers bekannt sein, damit --help
    # die tatsaechlich geltende Liste zeigt und nicht die eingebaute.
    # allow_abbrev=False in beiden Parsern: sonst versteht argparse
    # "--variant 1003" als Abkuerzung von "--varianten" und sucht eine
    # Datei namens 1003.
    vorab = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    vorab.add_argument("--varianten")
    varianten, quelle = varianten_lesen(vorab.parse_known_args()[0].varianten)

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[2],
                                 allow_abbrev=False)
    ap.add_argument("--version", action="version",
                    version="Provisionierungs-Tool %s" % TOOL_VERSION)
    ap.add_argument("--variant", type=int,
                    help="Hardware-Variante; zur Auswahl stehen %s"
                         % ", ".join(str(k) for k in sorted(varianten)))
    ap.add_argument("--varianten", metavar="DATEI",
                    help="andere Variantenliste statt %s neben dem Programm"
                         % VARIANTEN_DATEI)
    ap.add_argument("--rev", default="A", help="Platinen-Buchstabe (A..Z)")
    ap.add_argument("--boot", help="Bootloader-Datei (elf/hex/bin)")
    ap.add_argument("--app", help="App: App+Meta-Hex oder .bin (dann "
                                    "schreibt das Tool die Metadaten)")
    ap.add_argument("--cli", help="Pfad zu STM32_Programmer_CLI")
    sich = ap.add_mutually_exclusive_group()
    sich.add_argument("--sicherung", metavar="ORDNER",
                      default=sicherung_standard(),
                      help="Ordner fuer die Sicherung vor dem Schreiben "
                           "(sonst %s neben dem Programm)" % SICHERUNG_ORDNER)
    sich.add_argument("--ohne-sicherung", action="store_true",
                      help="vor dem Schreiben nicht sichern")
    ap.add_argument("--dry-run", action="store_true",
                    help="nur anzeigen, nichts schreiben")
    a = ap.parse_args()

    print("Provisionierungs-Tool %s" % TOOL_VERSION)
    print("Variantenliste: %s" % quelle)
    print("Varianten: %s" % ", ".join("%d (%s)" % (k, varianten[k])
                                      for k in sorted(varianten)))

    # Bewusst kein argparse-choices: die Liste steht erst zur Laufzeit fest,
    # und die Fehlermeldung soll sagen, WO sie ergaenzt wird. Geprueft wird
    # vor der Suche nach dem CLI - ein Tippfehler soll nicht erst nach dem
    # Anstoepseln auffallen.
    if a.variant is not None and a.variant not in varianten:
        raise SystemExit(
            "Variante %d steht nicht in der Liste (%s). Bekannt sind: %s. "
            "Neue Hardware wird in dieser Datei ergaenzt, das Tool muss "
            "dafuer nicht neu gebaut werden."
            % (a.variant, quelle, ", ".join(str(k) for k in sorted(varianten))))

    cli = cli_suchen(a.cli)
    print("STM32_Programmer_CLI: %s" % cli)

    sicherung = None if a.ohne_sicherung else a.sicherung
    if a.variant is None:
        gui(cli, varianten, quelle, sicherung)
        return

    provisionieren(cli, a.variant, a.rev, a.boot, a.app, a.dry_run,
                   sicherung)


if __name__ == "__main__":
    main()
