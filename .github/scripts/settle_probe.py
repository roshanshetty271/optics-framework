"""Experiment, not for merge: how long Optics must wait after Enter Text before pressing a web target on Android.

Every trial types into a field with Optics, waits by one of three strategies, then presses the target with the early
Android blur switched off, so only _uncover's blur (once the keyboard covers the target) remains:
- none:     press at once;
- fixed:    sleep FIXED_S;
- observer: in the page, wait until the keyboard is up (visualViewport below 80% of innerHeight, the threshold
            _KEYBOARD_PENDING_JS uses on iOS) and the viewport and target have held still for QUIET_S; a quiet
            viewport with no keyboard does not count as settled, so without a keyboard it waits the full TIMEOUT_S.
Each strategy meets three keyboard situations: delayed (the field is untouched before typing), visible (the field is
tapped and its keyboard is up before typing) and never (inputmode=none, so no keyboard is raised).
No dumpsys sampling: logcat (epoch timestamps) records ImeTracker's show and hide events as the ground truth.
"""
import functools
import gc
import http.server
import json
import os
import pathlib
import random
import shutil
import subprocess  # nosec
import threading
import time

import optics_framework.engines.elementsources.appium_web as appium_web
from optics_framework.optics import Optics

SERIAL = os.environ["OPTICS_E2E_EMULATOR"]
APPIUM = "http://127.0.0.1:4723"
OUT = pathlib.Path(os.environ["RUNNER_TEMP"]) / "android" / "probe"
SHOP = pathlib.Path("tests/integration/mobile_web_fixture")
FIXED_S = 6.0  # the latest keyboard in the first experiment showed 5.05 s after Enter Text returned
TIMEOUT_S = 6.0
QUIET_S = 0.5
PAGES = {
    "shop": ("index", "#email", "ava@example.com", "//button[@type='submit']"),
    "suggest-long": ("suggest-long", "#search", "ab", "css=#choice"),
    "suggest-short": ("suggest-short", "#search", "ab", "css=#choice"),
}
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
KEYBOARD_UP_JS = "const v = window.visualViewport; return !!v && v.height < innerHeight * 0.8;"
OBSERVER_JS = """
const target = arguments[0], timeoutMs = arguments[1], quietMs = arguments[2], done = arguments[arguments.length - 1];
const v = window.visualViewport, t0 = performance.now(), changes = [];
if (!v) { done({reason: 'no-viewport', ms: 0}); return; }
const up = () => v.height < innerHeight * 0.8;
const snap = () => {
  const r = target.getBoundingClientRect();
  return [v.height, v.offsetTop, v.pageTop, r.top, r.left].map(Math.round).join(' ');
};
const startUp = up(), start = snap();
let last = start, since = t0;
(function tick() {
  const now = performance.now(), s = snap(), keyboard = up();
  if (s !== last) { last = s; since = now; if (changes.length < 60) changes.push([Math.round(now - t0), s, keyboard]); }
  const result = {ms: Math.round(now - t0), startUp, start, end: s, inner: innerHeight, changes};
  if (keyboard && now - since >= quietMs) { done({reason: 'settled', ...result}); return; }
  if (now - t0 >= timeoutMs) { done({reason: 'timeout', up: keyboard, ...result}); return; }
  setTimeout(tick, 50);
})();
"""
OUT.mkdir(parents=True, exist_ok=True)
log = open(OUT / "events.jsonl", "a", encoding="utf-8")


def mark(**event):
    event["t"] = time.time()
    log.write(json.dumps(event) + "\n")
    log.flush()


def adb(*args, check=True):
    return subprocess.run(["adb", "-s", SERIAL, *args], capture_output=True, text=True, check=check).stdout  # nosec


def optics_driver():
    """Optics' Appium driver, for its web context."""
    from optics_framework.engines.drivers.appium import Appium
    return next(o for o in gc.get_objects() if isinstance(o, Appium))


def by(locator):
    return ("css selector", locator[4:]) if locator.startswith("css=") else ("xpath", locator)


def in_page(driver, script, *args, query=None):
    with driver.web_context([query] if query else []) as web:
        return web.execute_script(script, *args)


def wait_in_page(driver, script, want, timeout_s):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if bool(in_page(driver, script)) == want:
            return True
        time.sleep(0.2)
    return False


def observe(driver, target):
    with driver.web_context([by(target)]) as web:
        element = web.find_element(*by(target))
        web.set_script_timeout(TIMEOUT_S + 10)
        return web.execute_async_script(OBSERVER_JS, element, TIMEOUT_S * 1000, QUIET_S * 1000)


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


def trial(optics, driver, site, number, page, situation, strategy):
    name, field, text, target = PAGES[page]
    tags = {"trial": number, "page": page, "situation": situation, "strategy": strategy}
    open_page(f"{site}/{name}.html?trial={number}")
    optics.assert_presence(f"css={field}", "20")
    mark(event="ready", keyboard_down=wait_in_page(driver, KEYBOARD_UP_JS, False, 5), **tags)
    if situation == "never":
        in_page(driver, f"document.querySelector('{field}').setAttribute('inputmode', 'none');")
    elif situation == "visible":
        optics.press_element(f"css={field}")
        up = wait_in_page(driver, KEYBOARD_UP_JS, True, 8)
        time.sleep(1.0)
        mark(event="prepared", keyboard_up=up, **tags)
    mark(event="enter_start", **tags)
    optics.enter_text(f"css={field}", text)
    mark(event="enter_end", **tags)
    observed = None
    if strategy == "fixed":
        time.sleep(FIXED_S)
    elif strategy == "observer":
        try:
            observed = observe(driver, target)
        except Exception as error:
            observed = {"reason": f"error: {type(error).__name__}: {error}"[:300]}
    mark(event="press_start", observed=observed, **tags)
    try:
        optics.press_element(target)
        pressed = None
    except Exception as error:
        pressed = f"{type(error).__name__}: {error}"[:300]
    mark(event="press_end", error=pressed, **outcome(optics, page), **tags)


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
    driver = optics_driver()
    appium_web._KEYBOARD_TO_COME_JS = "return false;"

    plan = [(p, s, w) for p in PAGES for s in ("delayed", "visible", "never") for w in ("none", "fixed", "observer")]
    random.Random(os.environ.get("GITHUB_RUN_ID", "0")).shuffle(plan)
    mark(event="plan", plan=plan, fixed_s=FIXED_S, timeout_s=TIMEOUT_S, quiet_s=QUIET_S)
    for number, (page, situation, strategy) in enumerate(plan):
        try:
            trial(optics, driver, site, number, page, situation, strategy)
        except Exception as error:  # a setup step failed: record it, go on to the next trial
            mark(event="trial_error", trial=number, page=page, situation=situation, strategy=strategy,
                 error=f"{type(error).__name__}: {error}"[:300])
    optics.quit()


if __name__ == "__main__":
    main()
