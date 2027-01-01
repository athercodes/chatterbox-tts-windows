"""The whole journey with the real models, in a real browser: speak, draw, clone, act it out.

python -m pip install playwright
python tests/end_to_end.py pictures        (slow; writes screenshots and sounds to that folder)

Needs the Turbo model and Microsoft Edge. Uses its own folders (data/end-to-end), so your voices and history stay as they are.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
from voiceapp.settings import Settings

TEXT = "I found an old box under the floor. Nobody knew what was inside it, and then it moved."
out = Path(sys.argv[1] if len(sys.argv) > 1 else "pictures").resolve()
out.mkdir(parents=True, exist_ok=True)
real = Settings()
root = real.data / "end-to-end"
shutil.rmtree(root, ignore_errors=True)
root.mkdir(parents=True)
(root / "settings.json").write_text(json.dumps({
    "voices_folder": "voices", "results_folder": "outputs", "data_folder": "data", "listener": real.listener,
    "engines": [{"connector": e.connector, "folder": str(e.folder)} for e in real.engines.values()]}), encoding="utf-8")


def step(text):
    print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)


def launch(play, sound=None):
    """Edge, with a sound file in place of the microphone."""
    flags = ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"]
    browser = play.chromium.launch(channel="msedge", args=flags + ([f"--use-file-for-fake-audio-capture={sound}%noloop"] if sound else []))
    page = browser.new_page(viewport={"width": 1240, "height": 940}, color_scheme="light")
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.goto(address)
    return browser, page


def picture(page, name):
    page.evaluate("""document.querySelectorAll('.hint').forEach((e) => {  // no folder names in the picture
        if (!e.children.length) e.textContent = e.textContent.replace(/[A-Z]:\\\\.*\\\\/g, 'outputs\\\\'); })""")
    page.screenshot(path=out / f"{name}.png")


def finished(page, before):
    """Wait for a new sound in the results folder."""
    end = time.time() + 900
    while time.time() < end:
        new = set((root / "outputs").glob("*.wav")) - before
        if new and page.locator(":text('Ready to play'):visible").count():
            return new.pop()
        note = page.locator(".job .note:visible")
        assert not note.count(), note.first.inner_text()
        page.wait_for_timeout(500)
    raise AssertionError("took too long")


def agree(page):
    if page.locator("#dialog[open]").count():
        page.click("#dialog-yes")


problems = []
app = subprocess.Popen([sys.executable, "start.pyw", "--no-window"], cwd=APP,
                       env={**os.environ, "VOICEAPP_SETTINGS": str(root / "settings.json")})
try:
    running = root / "data" / "running.json"
    while not running.exists():
        assert app.poll() is None, "the app did not start"
        time.sleep(0.2)
    address = f"http://127.0.0.1:{json.loads(running.read_text())['port']}/"
    with sync_playwright() as play:
        browser, page = launch(play)
        page.fill("#text", TEXT)
        page.wait_for_timeout(1000)
        page.click("#generate")
        page.wait_for_timeout(1000)
        agree(page)
        step("speaking")
        spoken = finished(page, set())
        step(f"made {spoken.name}")
        picture(page, "speak")

        page.get_by_role("button", name="Shape how it's said").first.click()
        graph = page.locator(".shaper svg.graph")
        graph.wait_for()
        page.get_by_text("Finding the exact word positions").wait_for(state="hidden", timeout=120000)
        page.wait_for_timeout(1000)
        graph.scroll_into_view_if_needed()
        box = graph.bounding_box()
        points = [(0.05, 0.5), (0.2, 0.42), (0.35, 0.2), (0.5, 0.3), (0.65, 0.62), (0.8, 0.72), (0.92, 0.5)]
        for n, (x, y) in enumerate(points):
            page.mouse.move(box["x"] + x * box["width"], box["y"] + y * box["height"], steps=12)
            if n == 0:
                page.mouse.down()
        page.mouse.up()
        page.wait_for_timeout(3000)
        page.evaluate("document.querySelector('.shaper').scrollIntoView({block: 'start'})")
        picture(page, "shape")
        before = set((root / "outputs").glob("*.wav"))
        page.get_by_role("button", name="Save shaped version").click()
        for _ in range(120):
            shaped = set((root / "outputs").glob("*.wav")) - before
            if shaped:
                break
            page.wait_for_timeout(500)
        assert shaped, "the shaped version was not saved"
        assert shaped.copy().pop().read_bytes() != spoken.read_bytes(), "the drawing changed nothing"
        step("drawn and saved")

        page.click("#nav-clone")
        page.set_input_files("#file", spoken)
        page.fill("#voice-name", "Robin")
        page.click("#save-voice")
        page.get_by_text("Saved “Robin”").wait_for()
        step("voice cloned")
        browser.close()

        browser, page = launch(play, spoken)
        page.click("#nav-act")
        picture(page, "act")
        page.click("#record")
        page.wait_for_timeout(8000)
        page.click("#record")
        page.get_by_role("button", name="Write down my words").click()
        page.locator("#my-words").wait_for(timeout=180000)
        page.locator(".words-panel svg.graph").wait_for()
        page.wait_for_timeout(1500)
        heard = page.input_value("#my-words")
        step(f"heard: {heard}")
        plain = lambda text: re.findall(r"[a-z']+", text.lower())
        assert difflib.SequenceMatcher(None, plain(TEXT), plain(heard)).ratio() > 0.8, heard
        page.evaluate("document.querySelector('.words-panel').scrollIntoView({block: 'start'})")
        picture(page, "act-words")
        page.select_option("#act-voice", label="Robin")
        page.get_by_role("radio", name="Chatterbox Turbo").click()
        before = set((root / "outputs").glob("*.wav"))
        page.get_by_role("button", name="Say it in this voice").click()
        page.wait_for_timeout(1000)
        agree(page)
        step("acting")
        acted = finished(page, before)
        step(f"made {acted.name}")
        picture(page, "acted")
        browser.close()
    for name, path in (("spoken", spoken), ("shaped", shaped.pop()), ("acted", acted)):
        shutil.copyfile(path, out / f"{name}.wav")
    assert not problems, problems
    app.wait(60)
    step("everything worked, and the app closed by itself")
finally:
    if app.poll() is None:
        app.kill()
    for log in (root / "data").glob("*.log"):
        shutil.copyfile(log, out / log.name)
