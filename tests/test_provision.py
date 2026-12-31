"""Tests ohne Geraet:  python -m unittest discover -s tests"""
import hashlib
import os
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import provision as p


def hexzeile(adresse, typ, daten):
    b = bytes([len(daten), adresse >> 8 & 255, adresse & 255, typ]) + daten
    return ":" + (b + bytes([-sum(b) & 255])).hex().upper() + "\n"


class Provision(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = d.name
        self.otp = bytearray(b"\xFF" * 128)
        self.flash = bytes(range(256)) * 512
        self.uid = bytes(range(1, 13))
        self.kurz = False
        self.aufrufe = []
        echt = p.cli_aufruf
        self.addCleanup(setattr, p, "cli_aufruf", echt)
        p.cli_aufruf = self.cli

    def cli(self, _cli, args, dry):
        self.aufrufe.append(args)
        if dry:
            return ""
        if args[0] == "-r":
            daten = {p.OTP_ADDR: bytes(self.otp).ljust(p.OTP_SIZE, b"\xFF"),
                     p.BOOT_ADDR: self.flash,
                     p.UID_ADDR: self.uid}[int(args[1], 16)][:int(args[2], 16)]
            with open(args[3], "wb") as f:
                f.write(daten[:-1] if self.kurz and len(daten) == p.FLASH_SIZE
                        else daten)
        elif args[0] == "-d" and len(args) > 2 and args[2].startswith("0x1FFF"):
            o = int(args[2], 16) - p.OTP_ADDR
            with open(args[1], "rb") as f:
                self.otp[o:o + 8] = f.read()
        return ""

    def datei(self, name, inhalt):
        pfad = os.path.join(self.d, name)
        with open(pfad, "wb") as f:
            f.write(inhalt)
        return pfad

    def test_buchstabe(self):
        self.assertEqual(p.buchstabe(" b "), "B")
        for falsch in ("", None, "1", "\u00c4", "\u00df", "AB", "!"):
            with self.assertRaises(SystemExit):
                p.provisionieren("cli", 1003, falsch, None, None, False)
        self.assertEqual(self.aufrufe, [])          # Geraet nie angefasst
        with self.assertRaises(ValueError):
            p.slot_bytes(1003, ord("1"))

    def test_slot_wird_geschrieben_und_gelesen(self):
        e = p.provisionieren("cli", 1003, "a", None, None, False)
        self.assertEqual((e["kennung"], e["slot"]), ("1003A", 0))
        self.assertIsNone(p.provisionieren("cli", 1003, "A", None, None, False)["slot"])
        self.assertEqual(p.provisionieren("cli", 1003, "B", None, None, False)["slot"], 1)
        self.assertEqual(p.otp_zustand(bytes(self.otp)), ((1003, "B"), 2))

    def test_app_dateien(self):
        roh = bytes(range(200))
        gut = self.datei("LevelSense_v2.3.2_hwv1003.bin", roh)
        p.provisionieren("cli", 1003, "A", None, gut, False)
        self.assertIn(["-d", gut, "0x08008000", "-v"], self.aufrufe)
        self.assertTrue(any(a[-2:] == ["0x0801E800", "-v"] for a in self.aufrufe))
        self.assertEqual(p.meta_bytes(roh)[8:12], zlib.crc32(roh).to_bytes(4, "little"))

        app = hexzeile(0, 4, b"\x08\x00") + hexzeile(0x8000, 0, b"\1\2\3\4")
        meta = hexzeile(0, 4, b"\x08\x01") + hexzeile(0xE800, 0, b"\5" * 16)
        ende = hexzeile(0, 1, b"")
        p.dateien_pruefen(1003, None, self.datei("voll.hex", (app + meta + ende).encode()))
        for name, inhalt in (("nur_app.hex", (app + ende).encode()),
                             ("kaputt.hex", b":0000\n"),
                             ("app.elf", b"\x7fELF"),
                             ("leer.bin", b""),
                             ("gross.bin", bytes(p.APP_MAX + 1)),
                             ("App_hwv1001.bin", roh)):
            self.aufrufe.clear()
            with self.assertRaises(SystemExit, msg=name):
                p.provisionieren("cli", 1003, "A", None, self.datei(name, inhalt), False)
            self.assertEqual(self.aufrufe, [], name)
        with self.assertRaises(SystemExit):
            p.dateien_pruefen(1003, os.path.join(self.d, "fehlt.elf"), None)

    def geschrieben(self):
        return [a for a in self.aufrufe if a[0] == "-d"]

    def test_sicherung_vor_bootloader(self):
        self.otp[:8] = p.slot_bytes(1000, ord("A"))
        boot = self.datei("Bootloader.bin", b"BL")
        ordner = os.path.join(self.d, "neu", "Sicherungen")
        e = p.provisionieren("cli", 1000, "A", boot, None, False, ordner)
        # Nur der Bootloader wird geschrieben, und erst nach dem Lesen.
        self.assertEqual(self.geschrieben(), [["-d", boot, "0x08000000", "-v"]])
        arten = [a[0] for a in self.aufrufe]
        self.assertEqual(arten, ["-r"] * 4 + ["-d", "-rst"])
        self.assertEqual(os.path.dirname(e["sicherung"]), ordner)
        self.assertTrue(e["sicherung"].endswith("_1000A_" + self.uid.hex().upper()))
        inhalt = {}
        for name in ("flash.bin", "otp.bin", "uid.bin"):
            with open(os.path.join(e["sicherung"], name), "rb") as f:
                inhalt[name] = f.read()
        self.assertEqual(inhalt["flash.bin"], self.flash)
        self.assertEqual(inhalt["otp.bin"][:128], bytes(self.otp))
        self.assertEqual(inhalt["uid.bin"], self.uid)
        with open(os.path.join(e["sicherung"], "SHA256.txt")) as f:
            self.assertEqual(f.read().splitlines(), [
                "%s *%s" % (hashlib.sha256(d).hexdigest(), n)
                for n, d in inhalt.items()])

    def test_ohne_sicherung_wird_nichts_geschrieben(self):
        boot = self.datei("Bootloader.bin", b"BL")
        # Ziel ist eine Datei statt eines Ordners
        with self.assertRaises(SystemExit):
            p.provisionieren("cli", 1000, "A", boot, None, False, boot)
        self.assertEqual(self.geschrieben(), [])
        # Flash nur teilweise gelesen
        self.kurz = True
        ordner = os.path.join(self.d, "s")
        with self.assertRaises(SystemExit):
            p.provisionieren("cli", 1000, "A", boot, None, False, ordner)
        self.assertEqual(self.geschrieben(), [])
        self.assertFalse(os.path.exists(ordner))

    def test_sicherung_entfaellt(self):
        ordner = os.path.join(self.d, "s")
        boot = self.datei("Bootloader.bin", b"BL")
        p.provisionieren("cli", 1000, "A", boot, None, True, ordner)   # Trockenlauf
        self.assertNotIn("-r", [a[0] for a in self.aufrufe])
        self.assertFalse(os.path.exists(ordner))
        self.flash = b"\xFF" * p.FLASH_SIZE                            # Neugeraet
        e = p.provisionieren("cli", 1000, "A", boot, None, False, ordner)
        self.assertIsNone(e["sicherung"])
        self.assertFalse(os.path.exists(ordner))


if __name__ == "__main__":
    unittest.main()
