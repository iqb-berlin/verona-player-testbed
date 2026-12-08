"""Summarize ScanCode findings and compare the build notices with the shipped HTML."""
import hashlib
import json
import os
from html.parser import HTMLParser
from pathlib import Path
import re
import subprocess
import sys


class DocumentText(HTMLParser):
    """Read HTML text nodes, keeping executable code and styles out of the comparison."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template"}:
            self.hidden_depth += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "template"} and self.hidden_depth:
            self.hidden_depth -= 1

    def handle_data(self, data):
        if not self.hidden_depth:
            self.parts.append(data)


def normalized(text):
    return " ".join(text.split())


def verify_inventory(scan):
    raw = subprocess.check_output(["git", "ls-tree", "-r", "-z", "HEAD"])
    expected = {}
    for entry in raw.rstrip(b"\0").split(b"\0"):
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            raise ValueError(f"Ungeprüfter Git-Eintrag: {name!r} ({mode!r})")
        expected[os.fsdecode(name)] = oid.decode()
    files = [entry for entry in scan["files"] if entry["type"] == "file"]
    empty = hashlib.sha1(b"blob 0\0").hexdigest()
    scanned = {
        f["path"]: (empty if f["size"] == 0 else f["sha1_git"]) for f in files
    }
    if expected != scanned or any(f["scan_errors"] for f in files) or scan["headers"][0]["errors"]:
        raise ValueError("Scan unvollständig, Git-Dateien abweichend oder Scanfehler vorhanden.")
    return files


def review_rows(files):
    rows = []
    for entry in files:
        if not entry["path"].startswith("player/"):
            continue
        for detection in entry["license_detections"]:
            for match in detection["matches"]:
                if "cc-by-sa" in match["license_expression"].lower():
                    rows.append((entry["path"], match["start_line"], match["end_line"],
                                 match["license_expression"]))
    return sorted(set(rows))


def build_notices(text):
    blocks = {}
    # Angular separates full notices by a dashed line followed by a Package header.
    for block in re.split(r"(?m)^-{10,}\s*\n(?=Package: )", text):
        if not block.strip():
            continue
        name, sep, body = block.strip().partition("\n")
        if not name.startswith("Package: ") or not sep or not body.startswith("License: "):
            raise ValueError("Unerwartetes Format in 3rdpartylicenses.txt")
        blocks[name.removeprefix("Package: ")] = normalized(block)
    if not blocks:
        raise ValueError("Leere Angular-Lizenzliste")
    return blocks


def main(directory, html_path):
    scan = json.loads((directory / "scancode.json").read_text())
    files = verify_inventory(scan)
    blocks = build_notices((directory / "3rdpartylicenses.txt").read_text())
    html = html_path.read_bytes()
    parser = DocumentText()
    parser.feed(html.decode())
    parser.close()
    visible = normalized(" ".join(parser.parts))
    project_license = normalized(Path("LICENSE").read_text())
    if not project_license:
        raise ValueError("Leere Projektlizenz")
    project_ok = project_license in visible
    missing = [name for name, block in blocks.items() if block not in visible]
    ok = project_ok and not missing
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    run = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    rows = [
        "# Lizenzbefunde des Testbeds", "",
        f"Geprüfter Commit: `{commit}` · [GitHub-Actions-Lauf]({run}) · Versuch {os.environ['GITHUB_RUN_ATTEMPT']}", "",
        "## Produktionsbuild und Offline-Download", "",
        f"**Download-Test: {'bestanden' if ok else 'fehlgeschlagen'}.**",
        f"Projektlizenz im HTML-Text: {'vollständig gefunden' if project_ok else 'vollständiger Text fehlt'}.",
        f"Vollständige Angular-Pakethinweise im HTML-Text: {len(blocks)-len(missing)} von {len(blocks)}.",
        "", "| Paket im Build | Lizenzblock im Offline-HTML |", "| --- | --- |",
        *[f"| {name} | {'fehlt' if name in missing else 'gefunden'} |" for name in blocks], "",
        f"SHA-256 der frisch gepackten Datei `docs/index.html`: `{hashlib.sha256(html).hexdigest()}`.",
        "Der Test sucht den Projektlizenztext und jeden Angular-Lizenzblock einschließlich Paketkopf in den HTML-Textknoten. Unterschiede bei Leerraum werden ignoriert. Er prüft das neu gebaute Artefakt dieses Commits.", "",
        "## ScanCode im versionierten Quellstand", "",
        f"{len(files)} Dateien gegen die Git-Blob-IDs geprüft. Scanfehler: 0.",
        "Die Rohdaten stehen in `scancode.json`. Die folgende Auswahl enthält die CC-BY-SA-Treffer der mitgelieferten Player.", "",
    ]
    hits = review_rows(files)
    if hits:
        rows.extend(["| Datei | Zeilen | Erkannter Lizenzhinweis |", "| --- | --- | --- |"])
        rows.extend(f"| `{name}` | {start}–{end} | {license_id} |"
                    for name, start, end, license_id in hits)
    else:
        rows.append("Keine CC-BY-SA-Treffer in den Playern.")
    rows.extend(["", "Die Treffer geben Fundstellen für die manuelle Prüfung an."])
    external = directory / "scanoss-status.json"
    if external.exists():
        status = json.loads(external.read_text())
        rows.extend(["", "## Externer SCANOSS-Abgleich", "",
                     f"Gültige Antworten für {status['valid_responses']} von {status['fingerprinted_files']} Dateien mit Fingerabdruck.",
                     f"Dateien mit gemeldeter Übereinstimmung in diesen Antworten: {len(status['files_with_matches'])}.",
                     "Abgleich abgeschlossen." if status["status"] == "complete" else
                     "**Abgleich unvollständig.** Für Dateien ohne gültige Antwort bleibt die Herkunft offen.",
                     "Einzelheiten stehen in `scanoss-status.json`."])
        if "attempts" in status:
            rows.append(f"{len(status['attempts'])} Anfragen für {status['attempted_files']} unterschiedliche "
                        f"Dateien. Noch nicht angefragt: {len(status['not_attempted'])}.")
        for index, attempt in enumerate(status.get("attempts", []), 1):
            rows.append(f"- Paket {index}: {len(attempt['files'])} Datei(en), "
                        f"{attempt['wfp_bytes']} WFP-Bytes, HTTP {attempt.get('http', '–')} "
                        f"{attempt.get('error', '')}".rstrip())
    report = "\n".join(rows) + "\n"
    (directory / "BEFUNDE.md").write_text(report)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(report)
    with open(os.environ["GITHUB_OUTPUT"], "a") as outputs:
        if external.exists():
            outputs.write(f"scanoss_complete={str(status['status'] == 'complete').lower()}\n")
        outputs.write(f"download_ok={str(ok).lower()}\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
