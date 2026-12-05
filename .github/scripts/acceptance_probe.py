"""Experiment, not for merge: acceptance checks every arm runs after the journeys, with the arm's own code, unpatched.

- suggest-long / suggest-short: type into #search, press #choice (removed if the field loses focus); 3 trials each.
- no-keyboard: #field has inputmode=none, so Android raises no keyboard; type, then press #one, #two and #three, which
  keep the field focused and count clicks. Every press is timed, so repeated lookups with a focused field show their cost.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess  # nosec
import threading
import time

from optics_framework.optics import Optics

SERIAL = os.environ["OPTICS_E2E_EMULATOR"]
OUT = pathlib.Path(os.environ["RUNNER_TEMP"]) / "android" / "acceptance"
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
NO_KEYBOARD = """<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<style>body { margin: 0; } button { display: block; margin: 16px 20px; }</style>
<input id="field" inputmode="none" style="margin: 80px 20px 16px">
<button id="one">One</button><button id="two">Two</button><button id="three">Three</button>
<p>clicks: <span id="count">0</span>; focused: <span id="focused">yes</span></p>
<script>
  for (const b of document.querySelectorAll('button')) {
    b.addEventListener('mousedown', event => event.preventDefault());
    b.addEventListener('click', () => {
      document.querySelector('#count').textContent = Number(document.querySelector('#count').textContent) + 1;
      document.querySelector('#focused').textContent = document.activeElement.id === 'field' ? 'yes' : 'no';
    });
  }
</script>
"""
OUT.mkdir(parents=True, exist_ok=True)
log = open(OUT / "events.jsonl", "a", encoding="utf-8")


def mark(**event):
    event["t"] = time.time()
    log.write(json.dumps(event) + "\n")
    log.flush()


def adb(*args):
    return subprocess.run(["adb", "-s", SERIAL, *args], capture_output=True, text=True, check=False).stdout  # nosec


def serve(root):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    adb("reverse", f"tcp:{port}", f"tcp:{port}")
    return f"http://localhost:{port}"


def open_page(url):
    adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", url, "-p", "com.android.chrome")


def timed(step, fn, **tags):
    start = time.time()
    try:
        fn()
        error = None
    except Exception as e:  # record it, keep going
        error = f"{type(e).__name__}: {e}"[:300]
    mark(event="step", step=step, seconds=round(time.time() - start, 2), error=error, **tags)
    return error is None


def main():
    root = OUT / "site"
    root.mkdir(exist_ok=True)
    (root / "suggest-long.html").write_text(SUGGEST.format(height="2400px"), encoding="utf-8")
    (root / "suggest-short.html").write_text(SUGGEST.format(height="100vh"), encoding="utf-8")
    (root / "no-keyboard.html").write_text(NO_KEYBOARD, encoding="utf-8")
    site = serve(root)
    optics = Optics()
    optics.setup(config={
        "driver_sources": [{"appium": {"enabled": True, "url": "http://127.0.0.1:4723", "capabilities": {
            "platformName": "Android", "automationName": "UiAutomator2", "udid": SERIAL, "deviceName": SERIAL}}}],
        "elements_sources": [{"appium_find_element": {"enabled": True}}, {"appium_page_source": {"enabled": True}},
                             {"appium_web": {"enabled": True}}, {"appium_screenshot": {"enabled": True}}],
        "execution_output_path": str(OUT / "execution_output"),
    })
    optics.launch_app("com.android.settings")
    open_page(f"{site}/no-keyboard.html")
    try:  # the journeys normally pass Chrome's first run already; its button as the journeys find it
        optics.detect_and_press(
            "//*[@resource-id='com.android.chrome:id/signin_fre_dismiss_button' or @text='Stay signed out']", "10")
    except Exception:
        pass
    for n, page in enumerate(["suggest-long", "suggest-short"] * 3 + ["no-keyboard"] * 3):
        tags = {"trial": n, "page": page}
        open_page(f"{site}/{page}.html?trial={n}")
        field = "css=#field" if page == "no-keyboard" else "css=#search"
        if not timed("ready", lambda: optics.assert_presence(field, "20"), **tags):
            continue
        timed("enter_text", lambda: optics.enter_text(field, "ab"), **tags)
        if page == "no-keyboard":
            for button in ("one", "two", "three"):
                timed(f"press_{button}", lambda b=button: optics.press_element(f"css=#{b}"), **tags)
            result = {}
            timed("result", lambda: result.update(count=optics.get_text("css=#count"), focused=optics.get_text("css=#focused")), **tags)
            mark(event="outcome", ok=result == {"count": "3", "focused": "yes"}, **result, **tags)
        else:
            timed("press_choice", lambda: optics.press_element("css=#choice"), **tags)
            mark(event="outcome", ok=timed("chosen", lambda: optics.assert_presence("css=#chosen", "5"), **tags), **tags)
    optics.quit()


if __name__ == "__main__":
    main()
