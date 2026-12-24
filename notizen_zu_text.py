#!/usr/bin/env python3
"""Wandelt gescannte Notizseiten über den lokalen Privatemode-Proxy in Text um.

Aufruf:  python notizen_zu_text.py               (scans -> Obsidian-Ordner aus ziel.txt)
         python notizen_zu_text.py scans texte   (scans -> Textdateien)
Braucht nur Python ab 3.9; für PDF zusätzlich: pip install pypdfium2 pillow
"""
import argparse
import base64
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp"}
PROMPT = """Transkribiere diese handschriftliche Notizseite wortgetreu. Die Sprache ist meist Deutsch.
- Behalte Zeilen, Absätze und Listen bei.
- Übernimm die Zeichen ☐ (Aufgabe), ! (wichtig) und ? (offene Frage).
- Rate nicht: Schreibe [unleserlich] für unlesbare Stellen und [?] hinter unsichere Wörter.
- Beschreibe Skizzen kurz in eckigen Klammern.
- Gib nur die Transkription aus, ohne Einleitung oder Kommentar."""
# Das OCR-Modell erwartet laut Privatemode-Doku genau diesen kurzen Prompt.
OCR_PROMPT = "Free OCR."

HIER = Path(__file__).resolve().parent
ZIEL_DATEI = HIER / "ziel.txt"  # enthält den Pfad zum Obsidian-Ordner

# System-Proxys umgehen: Die Bilder dürfen nur an den lokalen Proxy gehen.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Fehler(Exception):
    pass


def lokale_url(url):
    teile = urllib.parse.urlsplit(url)
    if teile.scheme not in ("http", "https") or teile.hostname not in (
            "localhost", "127.0.0.1", "::1"):
        raise argparse.ArgumentTypeError(
            "nur localhost ist erlaubt, denn erst der Privatemode-Proxy verschlüsselt")
    return url.rstrip("/")


def seiten(datei):
    """Liefert (MIME-Typ, Bilddaten) für jede Seite der Datei."""
    if datei.suffix.lower() != ".pdf":
        yield MIME[datei.suffix.lower()], datei.read_bytes()
        return
    try:
        import pypdfium2
        import PIL  # noqa: F401
    except ImportError:
        raise Fehler("für PDF bitte installieren: pip install pypdfium2 pillow")
    try:
        pdf = pypdfium2.PdfDocument(datei)
    except pypdfium2.PdfiumError as e:
        raise Fehler(f"PDF nicht lesbar: {e}")
    with pdf:
        for seite in pdf:
            puffer = io.BytesIO()
            seite.render(scale=200 / 72).to_pil().convert("RGB").save(
                puffer, "JPEG", quality=90)
            yield "image/jpeg", puffer.getvalue()


def transkribiere(url, modell, mime, daten, timeout):
    prompt = OCR_PROMPT if "ocr" in modell.lower() else PROMPT
    bild = f"data:{mime};base64,{base64.b64encode(daten).decode()}"
    inhalt = {
        "model": modell,
        "temperature": 0,
        "max_tokens": 8000,  # bremst Endlosschleifen, reicht für jede Notizseite
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": bild}},
            {"type": "text", "text": prompt},
        ]}],
    }
    if modell.lower().startswith("glm"):
        # GLM denkt sonst mit Stufe "max" nach und braucht Minuten pro Seite.
        inhalt["reasoning_effort"] = "none"
    anfrage = urllib.request.Request(
        url + "/chat/completions", json.dumps(inhalt).encode(), {"Content-Type": "application/json"})
    try:
        with OPENER.open(anfrage, timeout=timeout) as antwort:
            wahl = json.load(antwort)["choices"][0]
        # Falls doch Denktext im Ergebnis landet: nur den Teil danach behalten.
        text = (wahl["message"]["content"] or "").rpartition("</think>")[2].strip()
    except urllib.error.HTTPError as e:
        detail = e.read(500).decode("utf-8", "replace").strip()
        raise Fehler(f"HTTP {e.code}: {detail}")
    except TimeoutError:
        raise Fehler(f"nach {timeout} s keine Antwort, Seite abgebrochen")
    except OSError as e:
        raise Fehler(f"keine Antwort von {url} ({e}). Läuft der Privatemode-Proxy?")
    except (ValueError, KeyError, IndexError, TypeError):
        raise Fehler("unerwartete Antwort vom Server")
    if wahl.get("finish_reason") == "length":
        raise Fehler("Antwort wurde abgeschnitten, Seite nicht gespeichert")
    if not text:
        raise Fehler("leere Antwort")
    return text


def als_obsidian(text, quelle):
    """Macht aus dem Text eine Obsidian-Notiz mit Eigenschaften und Aufgaben."""
    text = re.sub(r"^([ \t]*)(?:[-*][ \t]+)?☐[ \t]*", r"\1- [ ] ", text, flags=re.M)
    text = re.sub(r"^([ \t]*)(?:[-*][ \t]+)?[☑☒][ \t]*", r"\1- [x] ", text, flags=re.M)
    text = re.sub(r"^--- Seite (\d+) ---$", r"## Seite \1", text, flags=re.M)
    return (f"---\nquelle: {json.dumps(quelle, ensure_ascii=False)}\n"
            f"importiert: {date.today().isoformat()}\ngeprüft: false\ntags:\n  - handschrift\n---\n\n{text}")


def speichere(ziel, text):
    # Erst daneben schreiben, dann tauschen: Ein Abbruch zerstört keine Notiz.
    tmp = ziel.with_name(ziel.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    tmp.replace(ziel)


def nach_erledigt(datei):
    """Verschiebt den Scan nach erledigt, ohne dort etwas zu überschreiben."""
    ordner = datei.parent / "erledigt"
    try:
        ordner.mkdir(exist_ok=True)
        ziel, n = ordner / datei.name, 2
        while ziel.exists():
            ziel, n = ordner / f"{datei.stem} ({n}){datei.suffix}", n + 1
        datei.rename(ziel)
    except OSError as e:
        print(f"        Scan konnte nicht verschoben werden: {e}")


def lege_bilder_ab(notiz, bilder):
    """Speichert die Seitenbilder im Unterordner Scans, liefert die Obsidian-Links."""
    ordner = notiz.parent / "Scans"
    ordner.mkdir(exist_ok=True)
    links = []
    for n, (mime, daten) in enumerate(bilder, 1):
        # Diese Zeichen haben in Obsidian-Links eine Sonderbedeutung.
        stamm = re.sub(r"[#|^\[\]]", "_", notiz.stem)
        name = f"{stamm} S{n}.{mime.split('/')[1].replace('jpeg', 'jpg')}"
        (ordner / name).write_bytes(daten)
        links.append(f"![[{name}|700]]")
    return links


def mit_bildern(text, links):
    """Fügt jedes Bild unter seiner Seitenüberschrift ein; sonst bleibt alles gleich."""
    for n, link in enumerate(links, 1):
        if link.split("|")[0] in text:
            continue
        kopf = re.search(rf"^## Seite {n}[ \t]*$", text, flags=re.M)
        if not kopf and len(links) == 1:
            kopf = re.match(r"---\n.*?\n---(?=\n)", text, flags=re.S)
        if kopf:
            text = f"{text[:kopf.end()]}\n{link}\n{text[kopf.end():]}"
        else:
            text = f"{text.rstrip()}\n\n{link}\n"
    return text


def obsidian_ziel():
    try:
        pfad = ZIEL_DATEI.read_text(encoding="utf-8-sig").strip().strip('"')
    except FileNotFoundError:
        raise Fehler(f"{ZIEL_DATEI} fehlt. Dort muss der Pfad zum Obsidian-Ordner stehen.")
    except UnicodeDecodeError:
        raise Fehler(f"{ZIEL_DATEI} bitte als UTF-8 speichern")
    ziel = Path(pfad)
    if not pfad or not ziel.is_absolute():
        raise Fehler(f"in {ZIEL_DATEI} muss ein vollständiger Pfad stehen")
    if not ziel.parent.is_dir():
        raise Fehler(f"Vault nicht gefunden: {ziel.parent}. Pfad in {ZIEL_DATEI} prüfen.")
    return ziel


def main():
    p = argparse.ArgumentParser(description="Notiz-Scans per Privatemode in Text umwandeln")
    p.add_argument("eingang", type=Path, nargs="?", default=HIER / "scans",
                   help="Ordner mit PNG, JPG, WEBP oder PDF (Standard: scans)")
    p.add_argument("ausgang", type=Path, nargs="?",
                   help="Zielordner (Standard: Obsidian-Ordner aus ziel.txt)")
    p.add_argument("--modell", default="glm-flash-latest",
                   help="Standard: glm-flash-latest, Alternative: deepseek-ocr-2")
    p.add_argument("--url", type=lokale_url, default="http://127.0.0.1:8080/v1")
    p.add_argument("--timeout", type=int, default=300, help="Sekunden pro Seite")
    p.add_argument("--max-seiten", type=int, metavar="N",
                   help="pro PDF nur die ersten N Seiten umwandeln")
    p.add_argument("--obsidian", action="store_true",
                   help="Markdown für Obsidian schreiben; nimmt auch fertige .txt als Eingang")
    p.add_argument("--bilder-nachtragen", action="store_true",
                   help="Scans in vorhandene Obsidian-Notizen einfügen, Text bleibt")
    p.add_argument("--neu", action="store_true", help="vorhandene Texte überschreiben")
    a = p.parse_args()
    if a.bilder_nachtragen and a.neu:
        p.error("--bilder-nachtragen und --neu schließen sich aus")
    if a.ausgang is None:
        try:
            a.ausgang = obsidian_ziel()
        except Fehler as e:
            p.error(str(e))
        a.obsidian = True
    if a.bilder_nachtragen and not a.obsidian:
        p.error("--bilder-nachtragen geht nur mit Obsidian-Ziel")

    if not a.eingang.is_dir():
        p.error(f"Ordner nicht gefunden: {a.eingang}")
    dateien = sorted(d for d in a.eingang.iterdir()
                     if d.is_file() and not d.name.startswith("."))
    if not dateien:
        p.error(f"keine Dateien in {a.eingang}")
    a.ausgang.mkdir(parents=True, exist_ok=True)

    fertig = vorhanden = fehler = 0
    for datei in dateien:
        fertiger_text = a.obsidian and datei.suffix.lower() == ".txt"
        if not fertiger_text and datei.suffix.lower() not in {*MIME, ".pdf"}:
            print(f"FEHLER  {datei.name}: Format nicht unterstützt (bitte JPG oder PNG)")
            fehler += 1
            continue
        quelle = Path(datei.stem if fertiger_text else datei.name)
        if a.obsidian:
            endung = f" ({quelle.suffix[1:]})" if quelle.suffix else ""
            ziel = a.ausgang / f"{quelle.stem}{endung}.md"
        else:
            ziel = a.ausgang / (datei.name + ".txt")
        if a.bilder_nachtragen:
            if fertiger_text:
                continue
            if not ziel.exists():
                print(f"fehlt   {ziel.name}: keine Notiz, übersprungen")
                continue
            try:
                alt = ziel.read_text(encoding="utf-8")
                neu = mit_bildern(alt, lege_bilder_ab(ziel, seiten(datei)))
                if neu != alt:
                    speichere(ziel, neu)
            except (Fehler, OSError, UnicodeDecodeError) as e:
                print(f"FEHLER  {datei.name}: {e}")
                fehler += 1
                continue
            print(f"{'Bild +' if neu != alt else 'da    '}  {ziel.name}")
            nach_erledigt(datei)
            fertig += neu != alt
            vorhanden += neu == alt
            continue
        if ziel.exists() and not a.neu:
            print(f"da      {ziel.name}")
            vorhanden += 1
            continue
        start = time.monotonic()
        try:
            gekuerzt = False
            texte = [datei.read_text(encoding="utf-8-sig").strip()] if fertiger_text else []
            bilder = []
            for n, (mime, daten) in enumerate([] if fertiger_text else seiten(datei), 1):
                if a.max_seiten and n > a.max_seiten:
                    print(f"        nur die ersten {a.max_seiten} Seiten umgewandelt")
                    gekuerzt = True
                    break
                print(f"...     {datei.name}, Seite {n} ({len(daten) / 1e6:.1f} MB)",
                      flush=True)
                bilder.append((mime, daten))
                texte.append(transkribiere(a.url, a.modell, mime, daten, a.timeout))
            if len(texte) > 1:
                texte = [f"--- Seite {n} ---\n{t}" for n, t in enumerate(texte, 1)]
            ergebnis = "\n\n".join(texte) + "\n"
            if a.obsidian:
                ergebnis = als_obsidian(ergebnis, quelle.name)
                if bilder:
                    ergebnis = mit_bildern(ergebnis, lege_bilder_ab(ziel, bilder))
            speichere(ziel, ergebnis)
        except (Fehler, OSError, UnicodeDecodeError) as e:
            print(f"FEHLER  {datei.name}: {e}")
            fehler += 1
            continue
        print(f"ok      {ziel.name} ({time.monotonic() - start:.0f} s)")
        if a.obsidian and not fertiger_text and not gekuerzt:
            nach_erledigt(datei)
        fertig += 1
    print(f"\n{fertig} {'ergänzt' if a.bilder_nachtragen else 'umgewandelt'}, {vorhanden} schon vorhanden, {fehler} Fehler")
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
