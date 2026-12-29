"""Safe names and safe writing."""
import json
import os
import re
import secrets
import shutil
import time
import unicodedata

RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d|conin\$|conout\$)(\.|$)", re.IGNORECASE)


class Problem(Exception):
    """Something to explain to the user in plain words."""


def clean_name(name, longest=60):
    """Turn what the user typed into something Windows accepts as a file name, or ''."""
    name = unicodedata.normalize("NFC", str(name))
    name = "".join(" " if c in '<>:"/\\|?*' or unicodedata.category(c)[0] == "C" else c for c in name)
    name = " ".join(name.split())[:longest].strip(" .")
    return "" if RESERVED.match(name) else name


def patiently(action, tries=50):
    """Antivirus and players can hold a file for a moment on Windows, so try again briefly."""
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.1)


def write_json(path, value):
    """Write to a temporary file first, so a shutdown can never leave half a file."""
    temporary = path.with_name(path.name + ".new")
    with patiently(lambda: open(temporary, "w", encoding="utf-8")) as file:
        json.dump(value, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    patiently(lambda: os.replace(temporary, path))


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def place_without_overwriting(temporary, folder, stem, suffix=".wav", taken=()):
    """Move a finished file into a folder. os.rename refuses to replace an existing file on Windows.

    taken: lower-case names that must stay unused, even if no such file exists now.
    """
    number = 1
    while True:
        path = folder / f"{stem}{'' if number == 1 else f'_{number}'}{suffix}"
        if path.name.lower() in taken:
            number += 1
            continue
        try:
            patiently(lambda: os.rename(temporary, path))
            return path
        except FileExistsError:
            number += 1
        except OSError as error:
            if getattr(error, "winerror", None) != 17:  # 17: the folder is on another drive
                raise
            near = folder / f"{secrets.token_hex(6)}.partial"
            try:
                shutil.copyfile(temporary, near)
            except BaseException:
                near.unlink(missing_ok=True)
                raise
            temporary.unlink()
            temporary = near
