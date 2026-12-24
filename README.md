# Handschriftliche Notizen in Text umwandeln

`notizen_zu_text.py` schickt gescannte Seiten an den lokalen Privatemode-Proxy
und speichert pro Datei einen Text. Der Proxy verschlüsselt die Daten, bevor sie
den Rechner verlassen.

## Einrichten

1. Python ab 3.9 und Docker installieren, API-Key bei Privatemode anlegen.
2. Proxy starten und laufen lassen:

   ```
   docker run -p 127.0.0.1:8080:8080 ghcr.io/edgelesssys/privatemode/privatemode-proxy:latest --api-key DEIN_KEY
   ```

3. Nur für PDF: `pip install pypdfium2 pillow`

## Benutzen

Scans (JPG, PNG, WEBP, PDF) in den Ordner `scans` legen, dann:

```
python notizen_zu_text.py scans texte
```

Nur die erste Seite eines PDFs testen:

```
python notizen_zu_text.py scans texte/test --max-seiten 1
```

Zum Vergleich mit dem OCR-Modell:

```
python notizen_zu_text.py scans texte/ocr --modell deepseek-ocr-2
```

Vorhandene Texte werden übersprungen; `--neu` überschreibt sie, auch von Hand
korrigierte. Unleserliches steht als `[unleserlich]` oder `[?]` im Text (nur beim
Standardmodell). Trotzdem immer gegenlesen, vor allem Namen, Daten und Zahlen.

## Direkt nach Obsidian

Einmalig neben dem Skript eine Datei `ziel.txt` anlegen, die nur den Pfad zum
Zielordner im Vault enthält, z. B. `C:\Vault\Handschrift`. Danach genügt:

```
python notizen_zu_text.py
```

Aus jedem Scan wird eine Notiz mit dem Feld `geprüft: false` zum Abhaken nach dem
Korrigieren. `☐` wird zu einer Aufgabe. Vorhandene Notizen bleiben unverändert;
`--neu` überschreibt sie samt Korrekturen.

Über jedem Seitentext steht das Bild der Seite (Kopie im Unterordner `Scans`).
In ältere Notizen fügt `--bilder-nachtragen` die Bilder ein, ohne den Text zu ändern.

Ist die Notiz gespeichert, wandert der Scan nach `scans/erledigt`. Gelöscht wird
nichts; den Ordner nach dem Korrigieren selbst leeren.

`scans/` und `texte/` sind von Git ausgeschlossen. Notizen nicht einchecken.
Doku: https://docs.privatemode.ai/getting-started/api/
