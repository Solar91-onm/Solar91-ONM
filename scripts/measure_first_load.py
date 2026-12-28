"""Field first-load measurement: throttled cold load, then a warm navigation. Loopback only.

Boots the same throwaway local server as scripts/loadtest_loopback.py (synthetic SQLite fixture,
127.0.0.1, no host argument) and drives Chromium through Playwright with the network throttled.

Honesty about what "TTI" means here: this reports a long-task quiet-window approximation computed
in the page, not a Lighthouse score. Lighthouse was not run. First Contentful Paint, DOMContentLoaded
and the load event are browser-reported and exact; the transfer total is Chromium's own
encodedDataLength per response, which is what actually crossed the link.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

HOST = "127.0.0.1"

# Chrome DevTools "Slow 4G". The brief names 400 ms RTT, so that is what is applied; the throughput
# figures are DevTools' own for that preset. Recorded here so the number can be reproduced.
THROTTLE = {"offline": False, "latency": 400, "downloadThroughput": 1_600_000 // 8,
            "uploadThroughput": 750_000 // 8}

TTI_SCRIPT = """
() => new Promise(resolve => {
  const paint = performance.getEntriesByType('paint')
      .find(e => e.name === 'first-contentful-paint');
  const nav = performance.getEntriesByType('navigation')[0] || {};
  const fcp = paint ? paint.startTime : null;
  let lastLongTask = fcp || 0;
  try {
    new PerformanceObserver(list => {
      for (const entry of list.getEntries()) lastLongTask = entry.startTime + entry.duration;
    }).observe({ type: 'longtask', buffered: true });
  } catch (e) { /* longtask unsupported: lastLongTask stays at FCP */ }
  // TTI per the quiet-window idea: the end of the last long task, once 5 s have passed with none.
  const started = performance.now();
  const check = () => {
    if (performance.now() - lastLongTask >= 5000 || performance.now() - started > 20000) {
      resolve({
        fcp_ms: fcp,
        dom_content_loaded_ms: nav.domContentLoadedEventEnd ?? null,
        load_event_ms: nav.loadEventEnd ?? null,
        dom_interactive_ms: nav.domInteractive ?? null,
        tti_approx_ms: Math.max(lastLongTask, fcp || 0),
      });
    } else {
      setTimeout(check, 250);
    }
  };
  check();
})
"""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def collect(page, cdp):
    """Per-response encodedDataLength, grouped by what the browser actually fetched."""
    sizes: list[dict] = []
    pending: dict[str, dict] = {}

    def on_response(event):
        response = event["response"]
        pending[event["requestId"]] = {"url": response["url"], "status": response["status"],
                                       "type": event.get("type", "Other"),
                                       "from_cache": response.get("fromDiskCache", False)}

    def on_finished(event):
        record = pending.pop(event["requestId"], None)
        if record is not None:
            record["bytes"] = int(event.get("encodedDataLength") or 0)
            sizes.append(record)

    cdp.on("Network.responseReceived", on_response)
    cdp.on("Network.loadingFinished", on_finished)
    return sizes


def summarise(sizes, base):
    by_type: dict[str, dict] = {}
    for record in sizes:
        kind = record["type"]
        slot = by_type.setdefault(kind, {"files": 0, "bytes": 0})
        slot["files"] += 1
        slot["bytes"] += record["bytes"]
    biggest = sorted(sizes, key=lambda r: -r["bytes"])[:10]
    return {
        "requests": len(sizes),
        "transfer_bytes": sum(r["bytes"] for r in sizes),
        "by_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1]["bytes"])),
        "largest": [{"bytes": r["bytes"], "url": r["url"].replace(base, "")} for r in biggest],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Throttled cold and warm first-load measurement.")
    parser.add_argument("--db", required=True)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--no-throttle", action="store_true", help="Measure without network emulation")
    args = parser.parse_args()

    db = Path(args.db).resolve()
    if not db.is_file() or db.suffix.lower() != ".sqlite3" or not db.is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error("--db must be an existing .sqlite3 fixture inside the system temporary directory")

    import httpx
    from playwright.sync_api import sync_playwright

    port = free_port()
    base = f"http://{HOST}:{port}"
    driver = Path(__file__).resolve().parent / "loadtest_loopback.py"
    child = subprocess.Popen(
        [sys.executable, "-u", str(driver), "--serve", "--db", str(db), "--port", str(port)],
        cwd=str(Path(__file__).resolve().parents[1]),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    result: dict = {"base": base, "throttle": None if args.no_throttle else THROTTLE}
    try:
        for _ in range(240):
            if child.poll() is not None:
                print(child.stdout.read())
                raise SystemExit("server exited during boot")
            try:
                if httpx.get(base + "/health", timeout=2.0).status_code < 500:
                    break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("server never became ready")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            try:
                for label, reuse in (("cold", False), ("warm", True)):
                    context = browser.new_context(viewport={"width": 1366, "height": 900})
                    page = context.new_page()
                    cdp = context.new_cdp_session(page)
                    cdp.send("Network.enable")
                    if not args.no_throttle:
                        cdp.send("Network.emulateNetworkConditions", THROTTLE)
                    if reuse:
                        # Warm: load once so the service worker and the HTTP cache are populated,
                        # then measure the second navigation.
                        page.goto(base + "/", wait_until="load", timeout=180_000)
                        page.wait_for_timeout(4000)
                    sizes = collect(page, cdp)
                    started = time.monotonic()
                    page.goto(base + "/", wait_until="load", timeout=180_000)
                    timings = page.evaluate(TTI_SCRIPT)
                    wall = (time.monotonic() - started) * 1000
                    result[label] = {"wall_ms": round(wall), **{k: (round(v) if isinstance(v, (int, float)) else v)
                                                                for k, v in timings.items()},
                                     **summarise(sizes, base)}
                    print(label, json.dumps({k: v for k, v in result[label].items() if k != "largest"}), flush=True)
                    context.close()
            finally:
                browser.close()
    finally:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()

    if args.json:
        args.json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
