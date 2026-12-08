"""Submit small, whole-file WFP batches and record the coverage of the OSSKB response."""
from collections import deque
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import requests


ENDPOINT = "https://api.osskb.org/scan/direct"
MAX_FILES = 4
TARGET_BYTES = 4096


def read_fingerprints(path):
    blocks = {}
    for block in re.split(rb"(?m)(?=^file=)", path.read_bytes()):
        if not block:
            continue
        header = block.splitlines()[0]
        if not header.startswith(b"file="):
            raise ValueError("Invalid WFP header")
        name = header.split(b",", 2)[2].decode("utf-8")
        if name in blocks:
            raise ValueError(f"Duplicate WFP path: {name}")
        blocks[name] = block
    return blocks


def batches(blocks):
    group = []
    size = 0
    for name in sorted(blocks):
        length = len(blocks[name])
        if group and (len(group) == MAX_FILES or size + length > TARGET_BYTES):
            yield group
            group = []
            size = 0
        group.append(name)
        size += length
    if group:
        yield group


def valid_entries(entries):
    return isinstance(entries, list) and bool(entries) and all(
        isinstance(entry, dict) and entry.get("id") in {"none", "file", "snippet"}
        for entry in entries
    )


def submit(session, payload, evidence):
    try:
        response = session.post(ENDPOINT, files={"file": ("batch.wfp", payload)},
                                data={"format": "plain"}, timeout=(10, 45), allow_redirects=False)
    except requests.RequestException as error:
        return {}, {"error": type(error).__name__}

    detail = {"http": response.status_code}
    if response.ok:
        try:
            answers = response.json()
        except ValueError:
            answers = None
        if response.status_code == 200 and isinstance(answers, dict):
            evidence.with_suffix(".json").write_bytes(response.content)
            return answers, detail

    evidence.with_suffix(".txt").write_bytes(response.content)
    detail["error"] = "OSSKB is at capacity" if "osskb is at capacity" in response.text.lower() else "No valid response"
    return {}, detail


def scan_batches(blocks, destination, session):
    raw = destination / "scanoss-pakete"
    raw.mkdir()
    pending = deque(batches(blocks))
    attempts = []
    attempted = set()
    unexpected = set()
    answers = {}
    while pending:
        group = pending.popleft()
        payload = b"".join(blocks[name] for name in group)
        number = len(attempts) + 1
        data, detail = submit(session, payload, raw / f"{number:03}")
        attempts.append({"files": group, "wfp_bytes": len(payload), **detail})
        attempted.update(group)
        unexpected.update(data.keys() - set(group))
        answers.update({name: data[name] for name in group if valid_entries(data.get(name))})
        missing = [name for name in group if name not in answers]
        if not missing:
            continue
        # A rate limit or access refusal applies regardless of batch size.
        if detail.get("http") in {401, 403, 429}:
            break
        # Retry missing paths individually. Stop on a service failure even at one file.
        if len(group) > 1:
            pending.extendleft([name] for name in reversed(missing))
        elif "http" not in detail or detail["http"] >= 500:
            break

    if answers:
        (destination / "scanoss-antwort.json").write_text(json.dumps(answers, indent=2) + "\n")
    missing = sorted(blocks.keys() - answers.keys())
    status = {
        "client": "1.54.2", "endpoint": ENDPOINT, "max_files": MAX_FILES,
        "target_wfp_bytes": TARGET_BYTES, "attempts": attempts,
        "fingerprinted_files": len(blocks), "attempted_files": len(attempted),
        "not_attempted": sorted(blocks.keys() - attempted), "valid_responses": len(answers),
        "missing_or_invalid": missing, "unexpected_responses": sorted(unexpected),
        "files_with_matches": sorted(name for name, entries in answers.items()
                                     if any(entry["id"] != "none" for entry in entries)),
        "status": "complete" if blocks and not missing and not unexpected else "incomplete",
    }
    (destination / "scanoss-status.json").write_text(json.dumps(status, indent=2) + "\n")


def check(source, destination):
    with tempfile.TemporaryDirectory() as temp, requests.Session() as session:
        wfp = Path(temp, "source.wfp")
        subprocess.run(["scanoss-py", "fingerprint", "--skip-settings-file", "--output",
                        str(wfp), "."], cwd=source, check=True)
        session.headers["User-Agent"] = "verona-player-testbed-license-audit (scanoss-py/1.54.2)"
        scan_batches(read_fingerprints(wfp), destination, session)


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
