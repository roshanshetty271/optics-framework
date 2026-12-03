"""Experiment, not for merge: what Android reports between Enter Text and the keyboard it raises seconds later.

Every trial types into a field with Optics, then for OBSERVE_S seconds samples, with host timestamps:
- `adb shell dumpsys input_method`: each sample's latency, and the IME lines whenever they change;
- Appium's is_keyboard_shown, which Optics can reach without adb or insecure features;
while logcat (epoch timestamps) records ImeTracker's own request, fail and show events.
Then it presses the target with the early Android blur switched off, as a perfect wait would.
"""
import functools
import gc
import hashlib
import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess  # nosec
import threading
import time
import urllib.request

import optics_framework.engines.elementsources.appium_web as appium_web
from optics_framework.optics import Optics

SERIAL = os.environ["OPTICS_E2E_EMULATOR"]
APPIUM = "http://127.0.0.1:4723"
OUT = pathlib.Path(os.environ["RUNNER_TEMP"]) / "android" / "probe"
SHOP = pathlib.Path("tests/integration/mobile_web_fixture")
OBSERVE_S = 8.0
TRIALS = [("shop", "css=#email", "ava@example.com", "//button[@type='submit']")] * 3 + \
         [("suggest-long", "css=#search", "ab", "css=#choice")] * 3 + \
         [("suggest-short", "css=#search", "ab", "css=#choice")] * 3
SUGGEST = """<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<style>body {{ margin: 0; height: {height}; }} #search {{ position: fixed; top: 55vh; left: 20px; }}
#choice {{ position: fixed; top: 65vh; left: 20px; }}</style>
<input id="search"><button id="choice">Choice</button>
<script>
  const input = document.querySelector('#search'), option = document.querySelector('#choice');
  input.addEventListener('blur', () => option.remove());
  option.addEventListener('mousedown', event => event.preventDefault());
  option.addEventListener('click', () => document.body.insertAdjacentHTML('beforeend', '<p id="chosen">chosen</p>'));
</script>
"""
IME_LINE = re.compile(r"Shown|Show|Visib|Vis=|Requested|ImeTracker|mLiveEntries|STATUS_|isInputViewShown", re.I)
OUT.mkdir(parents=True, exist_ok=True)
log = open(OUT / "events.jsonl", "a", encoding="utf-8")


def mark(**event):
    event["t"] = time.time()
    log.write(json.dumps(event) + "\n")
    log.flush()


def adb(*args, check=True):
    return subprocess.run(["adb", "-s", SERIAL, *args], capture_output=True, text=True, check=check).stdout  # nosec


class Sampler(threading.Thread):
    """Samples `dumpsys input_method` back to back; keeps the IME lines when they change and the full dump once per change."""

    def __init__(self):
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.samples = open(OUT / "dumpsys.jsonl", "w", encoding="utf-8")
        (OUT / "dumps").mkdir(exist_ok=True)

    def run(self):
        last = None
        while not self.stop.is_set():
            t0 = time.time()
            text = adb("shell", "dumpsys", "input_method", check=False)
            t1 = time.time()
            lines = [line.strip() for line in text.splitlines() if IME_LINE.search(line)]
            digest = hashlib.sha1("\n".join(lines).encode()).hexdigest()[:12]
            row = {"t0": t0, "t1": t1, "digest": digest}
            if digest != last:
                row["lines"] = lines
                (OUT / "dumps" / f"{t0:.3f}-{digest}.txt").write_text(text, encoding="utf-8")
                last = digest
            self.samples.write(json.dumps(row) + "\n")
            self.samples.flush()


def appium_session():
    """Optics' session: Appium 3 lists sessions only with the session_discovery insecure feature."""
    from appium.webdriver.webdriver import WebDriver
    return next(o for o in gc.get_objects() if isinstance(o, WebDriver)).session_id


def keyboard_shown(session):
    t0 = time.time()
    request = urllib.request.Request(f"{APPIUM}/session/{session}/appium/device/is_keyboard_shown")
    with urllib.request.urlopen(request, timeout=10) as response:  # nosec
        value = json.load(response)["value"]
    return t0, time.time(), value


def serve(root):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    adb("reverse", f"tcp:{port}", f"tcp:{port}")
    return f"http://localhost:{port}"


def open_page(url):
    adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url, "-p", "com.android.chrome")


def outcome(optics, page):
    try:
        if page == "shop":
            optics.assert_presence("css=#welcome", "10")
            return {"welcome": optics.get_text("css=#welcome")}
        optics.assert_presence("css=#chosen", "5")
        return {"chosen": True}
    except Exception as error:  # the press missed: record it, keep going
        return {"error": f"{type(error).__name__}: {error}"[:300]}


def main():
    root = OUT / "site"
    shutil.copytree(SHOP, root, dirs_exist_ok=True)
    (root / "suggest-long.html").write_text(SUGGEST.format(height="2400px"), encoding="utf-8")
    (root / "suggest-short.html").write_text(SUGGEST.format(height="100vh"), encoding="utf-8")
    site = serve(root)
    adb("shell", "pm", "grant", "com.android.chrome", "android.permission.POST_NOTIFICATIONS", check=False)
    host0 = time.time(); device = float(adb("shell", "date", "+%s.%N")); host1 = time.time()
    mark(event="clock", device_minus_host=device - (host0 + host1) / 2, uncertainty=(host1 - host0) / 2)

    optics = Optics()
    optics.setup(config={
        "driver_sources": [{"appium": {"enabled": True, "url": APPIUM, "capabilities": {
            "platformName": "Android", "automationName": "UiAutomator2", "udid": SERIAL, "deviceName": SERIAL}}}],
        "elements_sources": [{"appium_find_element": {"enabled": True}}, {"appium_page_source": {"enabled": True}},
                             {"appium_web": {"enabled": True}}, {"appium_screenshot": {"enabled": True}}],
        "execution_output_path": str(OUT / "execution_output"),
    })
    # Chrome opens on its first-run screen, not the activity Appium waits for, so start elsewhere, as the journeys do.
    optics.launch_app("com.android.settings")
    open_page(f"{site}/index.html")
    optics.detect_and_press("Stay signed out", "40")
    session = appium_session()
    # What a perfect wait leaves: no early blur, only _uncover's blur once the keyboard covers the target.
    appium_web._KEYBOARD_TO_COME_JS = "return false;"

    sampler = Sampler()
    sampler.start()
    for number, (page, field, text, target) in enumerate(TRIALS):
        name = "index" if page == "shop" else page
        open_page(f"{site}/{name}.html?trial={number}")
        optics.assert_presence(field, "20")
        mark(trial=number, page=page, event="enter_start")
        optics.enter_text(field, text)
        mark(trial=number, page=page, event="enter_end")
        end = time.time() + OBSERVE_S
        while time.time() < end:
            t0, t1, shown = keyboard_shown(session)
            mark(trial=number, page=page, event="appium_keyboard", t0=t0, t1=t1, shown=shown)
            time.sleep(0.2)
        mark(trial=number, page=page, event="press_start")
        try:
            optics.press_element(target)
            pressed = None
        except Exception as error:
            pressed = f"{type(error).__name__}: {error}"[:300]
        mark(trial=number, page=page, event="press_end", error=pressed, **outcome(optics, page))
    sampler.stop.set()
    sampler.join()
    optics.quit()


if __name__ == "__main__":
    main()
