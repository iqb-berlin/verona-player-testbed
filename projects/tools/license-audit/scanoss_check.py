"""Fingerprint locally and record the coverage of the external SCANOSS response."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def check(source, destination):
    with tempfile.TemporaryDirectory() as temp:
        wfp = Path(temp, "source.wfp")
        subprocess.run(["scanoss-py", "fingerprint", "--skip-settings-file", "--output",
                        str(wfp), "."], cwd=source, check=True)
        requested = {line.split(",", 2)[2] for line in wfp.read_text().splitlines()
                     if line.startswith("file=")}
        raw = destination / "scanoss-antwort.json"
        status = {"client": "1.54.2", "endpoint": "https://api.osskb.org",
                  "fingerprinted_files": len(requested), "status": "incomplete"}
        try:
            result = subprocess.run(
                ["scanoss-py", "scan", "--rest", "--skip-settings-file", "--threads", "1",
                 "--retry", "1", "--timeout", "45", "--wfp", str(wfp), "--output", str(raw)],
                cwd=source, capture_output=True, text=True, timeout=300)
            status["exit_code"] = result.returncode
            diagnostics = [line for line in result.stderr.splitlines()
                           if any(word in line.lower() for word in ("error", "fail", "timeout", "retry", "http 5", "http 4"))]
            if diagnostics:
                status["diagnostics"] = diagnostics[-8:]
        except subprocess.TimeoutExpired:
            status["diagnostics"] = ["Zeitlimit von 300 Sekunden erreicht."]
        answers = {}
        if raw.exists() and raw.stat().st_size:
            try:
                payload = json.loads(raw.read_text())
                if isinstance(payload, dict):
                    answers = payload
            except ValueError:
                status["parse_error"] = "Die Clientausgabe ist kein gültiges JSON."
        elif raw.exists():
            raw.unlink()
        valid = {name: entries for name, entries in answers.items()
                 if isinstance(entries, list) and entries and
                 all(isinstance(e, dict) and e.get("id") in {"none", "file", "snippet"} for e in entries)}
        status["valid_responses"] = len(requested.intersection(valid))
        status["missing_or_invalid"] = sorted(requested.difference(valid))
        status["unexpected_responses"] = sorted(set(answers).difference(requested))
        status["files_with_matches"] = sorted(name for name in requested.intersection(valid)
                                             if any(e["id"] != "none" for e in valid[name]))
        if requested and set(valid) == requested == set(answers) and status.get("exit_code") == 0:
            status["status"] = "complete"
        (destination / "scanoss-status.json").write_text(json.dumps(status, indent=2) + "\n")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
