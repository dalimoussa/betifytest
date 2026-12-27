
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

DEFAULT_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


def load_config(path: str = DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    defaults: Dict[str, Any] = {
        "target_url": "https://betify10.sh/fr/sport",
        "lang": "fr",
        "cdp_port": 9222,
        "mode": "fast",
        "include_prematch": True,
        "include_live": True,
        "fetch_event_descriptions": True,
        "concurrency": 2,
        "request_delay_ms": 350,
        "max_retries": 1,
        "max_consecutive_blocks": 3,
        "output_file": "all_matches.json",
        "sports_filter": [],
        "proxy": "",
        "fallback_brand_id": "2245581113223421952",
        "fallback_api_base": "https://api-h-c7818b61-608.sptpub.com",
        "keep_browser_open": True,
    }
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            if isinstance(user_cfg, dict):
                defaults.update(user_cfg)
        except Exception as exc:
            print(f"[WARN] Could not parse config.json ({exc}); using defaults.")
    return defaults


def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def find_chrome_binary() -> Optional[str]:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    return next((c for c in candidates if os.path.exists(c)), None)


def ensure_chrome_cdp(
    cdp_port: int = 9222,
    target_url: str = "https://betify10.sh/fr/sport",
    proxy: str = "",
) -> Tuple[bool, Optional[subprocess.Popen]]:
    """Ensure a visible Google Chrome instance is listening on cdp_port."""
    if is_port_in_use(cdp_port):
        print(f"  [*] Reusing active Chrome CDP session on port {cdp_port}.")
        return True, None

    chrome_bin = find_chrome_binary()
    if not chrome_bin:
        print("  [ERROR] Google Chrome executable not found. Please install Chrome or launch it manually with --remote-debugging-port=9222.")
        return False, None

    profile_dir = os.path.join(os.path.expanduser("~"), ".betify_chrome_profile")
    os.makedirs(profile_dir, exist_ok=True)

    cmd = [
        chrome_bin,
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={profile_dir}",
        "--remote-allow-origins=*",
        "--window-size=1920,1080",
        "--start-maximized",
        "--no-first-run",
        "--no-default-browser-check",
        "--lang=fr-FR,fr",
    ]
    if proxy:
        cmd.append(f"--proxy-server={proxy}")
    cmd.append(target_url)

    print(f"  [*] Launching Google Chrome on CDP port {cdp_port} -> {target_url}")
    proc = None
    try:
        flags = (0x00000008 | 0x00000200) if sys.platform == "win32" else 0
        proc = subprocess.Popen(cmd, creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    for _ in range(30):
        if is_port_in_use(cdp_port):
            print(f"  [*] Chrome CDP connected on port {cdp_port}.")
            time.sleep(1.5)
            return True, proc
        time.sleep(0.5)

    print(f"  [ERROR] Chrome did not open CDP port {cdp_port} in time.")
    return False, proc


def _check_for_access_block(page) -> Optional[str]:
    """Return a clear message if the page shows a Cloudflare block or challenge."""
    try:
        title = (page.title() or "").lower()
        body = (page.inner_text("body") or "")[:1500].lower()
        combined = f"{title} {body}"
        if "sorry, you have been blocked" in combined or "attention required! | cloudflare" in combined:
            return "Cloudflare blocked access to the page. Resolve access with the site owner before continuing."
        if "just a moment" in title or "verify you are human" in combined:
            return "A human-verification / CAPTCHA gate is displayed. Please complete it directly in the Chrome window and re-run."
    except Exception:
        pass
    return None


def _discover_betby_endpoint(
    page,
    fallback_api_base: str,
    fallback_brand_id: str,
    wait_seconds: int = 20,
) -> Tuple[str, str]:
    """Inspect loaded resource URLs to discover Betby api_base and brand_id dynamically."""
    pattern = re.compile(r"^(https://api-[a-z0-9-]+\.sptpub\.com)/api/v\d+/.+?/brand/(\d+)/")
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        try:
            urls = page.evaluate("() => performance.getEntriesByType('resource').map(r => r.name)")
            for u in urls:
                m = pattern.match(u)
                if m:
                    return m.group(1), m.group(2)
        except Exception:
            pass
        # Fallback: try flex launch API via in-page check? Wait just a second and retry.
        time.sleep(1.0)

    # Secondary discovery via renderer script URL if resource timing buffer rotated
    try:
        renderer_url = page.evaluate("""() => {
            const s = Array.from(document.querySelectorAll('script[src]')).find(el => el.src.includes('bt-renderer'));
            return s ? s.src : null;
        }""")
        if renderer_url:
            print(f"  [*] Found Betby renderer script: {renderer_url}")
    except Exception:
        pass

    print(f"  [*] Using configured Betby endpoint: {fallback_api_base} (brand {fallback_brand_id})")
    return fallback_api_base, fallback_brand_id


class BetifyCDPSession:
    """Manages the Playwright CDP connection and batched in-page Betby API fetches."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.cdp_port = int(config.get("cdp_port", 9222))
        self.target_url = str(config.get("target_url", "https://betify10.sh/fr/sport"))
        self.proxy = str(config.get("proxy", "") or "")
        self.playwright = None
        self.browser = None
        self.page = None
        self.chrome_proc = None
        self.api_base = str(config.get("fallback_api_base", "https://api-h-c7818b61-608.sptpub.com")).rstrip("/")
        self.brand_id = str(config.get("fallback_brand_id", "2245581113223421952"))
        self.target_host = urlparse(self.target_url).netloc.lower()

    def __enter__(self) -> "BetifyCDPSession":
        ok, self.chrome_proc = ensure_chrome_cdp(self.cdp_port, self.target_url, self.proxy)
        if not ok:
            raise RuntimeError(f"Could not start or connect to Chrome CDP on port {self.cdp_port}")

        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{self.cdp_port}")
        ctx = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()

        # Reuse existing Betify tab if open, otherwise open one
        target_page = None
        for p in ctx.pages:
            if self.target_host and self.target_host in (p.url or "").lower():
                target_page = p
                break
        if target_page is None:
            target_page = ctx.pages[0] if ctx.pages else ctx.new_page()

        self.page = target_page
        try:
            self.page.evaluate("() => { if (performance.setResourceTimingBufferSize) performance.setResourceTimingBufferSize(2000); }")
        except Exception:
            pass

        if not self.target_host or self.target_host not in (self.page.url or "").lower():
            print(f"  [*] Navigating to {self.target_url}")
            self.page.goto(self.target_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(3.0)

        block_msg = _check_for_access_block(self.page)
        if block_msg:
            raise RuntimeError(block_msg)

        print("  [*] Waiting for Betby sportsbook feed to initialize...")
        self.api_base, self.brand_id = _discover_betby_endpoint(
            self.page,
            fallback_api_base=self.api_base,
            fallback_brand_id=self.brand_id,
            wait_seconds=20,
        )
        print(f"  [*] Connected to Betby feed: {self.api_base} | brand_id={self.brand_id}")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if self.browser is not None:
                self.browser.close()
        except Exception:
            pass
        try:
            if self.playwright is not None:
                self.playwright.stop()
        except Exception:
            pass
        if not self.config.get("keep_browser_open", True) and self.chrome_proc is not None:
            try:
                self.chrome_proc.terminate()
            except Exception:
                pass

    def fetch_json(self, path_or_url: str, retries: int = 2) -> Tuple[int, Optional[Any]]:
        """Fetch a single JSON endpoint using the authorized Chrome page context."""
        url = path_or_url if path_or_url.startswith("http") else f"{self.api_base}{path_or_url}"
        for attempt in range(retries + 1):
            try:
                res = self.page.evaluate(
                    """async (u) => {
                        try {
                            const r = await fetch(u, { credentials: 'omit' });
                            const text = await r.text();
                            return { status: r.status, text };
                        } catch (err) {
                            return { status: 0, text: String(err) };
                        }
                    }""",
                    url,
                )
                status = int(res.get("status", 0))
                if status == 200:
                    return 200, json.loads(res["text"])
                if status in (404,):
                    return status, None
                if attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
                else:
                    return status, None
            except Exception:
                if attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
        return 0, None

    def fetch_json_batch(
        self,
        urls: List[str],
        concurrency: int = 2,
        delay_ms: int = 350,
        retries: int = 1,
        chunk_size: int = 20,
        max_consecutive_blocks: int = 3,
        label: str = "requests",
    ) -> Dict[str, Tuple[int, Optional[Any]]]:
        """
        Fetch JSON URLs with bounded concurrency, polite delay, and an automatic
        circuit breaker that stops immediately on sustained HTTP 429/503/403 blocks.
        """
        results: Dict[str, Tuple[int, Optional[Any]]] = {}
        total = len(urls)
        if total == 0:
            return results

        concurrency = max(1, min(8, int(concurrency)))
        delay_ms = max(0, int(delay_ms))
        retries = max(0, int(retries))
        max_blocks = max(1, int(max_consecutive_blocks))

        js_batch = """async ({ urls, concurrency, delayMs, retries }) => {
            const out = {};
            let idx = 0;
            let stopNow = false;
            let consecBlocks = 0;
            async function sleep(ms) {
                return new Promise(res => setTimeout(res, ms));
            }
            async function worker() {
                while (!stopNow) {
                    const i = idx++;
                    if (i >= urls.length) break;
                    const u = urls[i];
                    for (let attempt = 0; attempt <= retries; attempt++) {
                        try {
                            const r = await fetch(u, { credentials: 'omit' });
                            if (r.status === 200) {
                                const text = await r.text();
                                out[u] = { status: 200, text };
                                consecBlocks = 0;
                                break;
                            }
                            if (r.status === 404) {
                                out[u] = { status: 404, text: null };
                                break;
                            }
                            if (r.status === 429 || r.status === 503 || r.status === 403) {
                                consecBlocks++;
                                out[u] = { status: r.status, text: null };
                                if (consecBlocks >= 3) {
                                    stopNow = true;
                                }
                                break;
                            }
                            if (attempt < retries) {
                                await sleep(600 * (attempt + 1));
                            } else {
                                out[u] = { status: r.status, text: null };
                            }
                        } catch (e) {
                            if (attempt < retries) {
                                await sleep(600 * (attempt + 1));
                            } else {
                                out[u] = { status: 0, text: null };
                            }
                        }
                    }
                    if (!out[u]) out[u] = { status: 0, text: null };
                    if (delayMs > 0 && !stopNow) await sleep(delayMs);
                }
            }
            const workers = [];
            const n = Math.min(concurrency, urls.length);
            for (let k = 0; k < n; k++) workers.push(worker());
            await Promise.all(workers);
            return out;
        }"""

        done_count = 0
        ok_count = 0
        fail_count = 0
        consec_blocks = 0
        circuit_opened = False

        for start in range(0, total, chunk_size):
            if circuit_opened:
                break
            chunk = urls[start : start + chunk_size]
            full_chunk = [u if u.startswith("http") else f"{self.api_base}{u}" for u in chunk]
            raw_map = self.page.evaluate(
                js_batch,
                {
                    "urls": full_chunk,
                    "concurrency": concurrency,
                    "delayMs": delay_ms,
                    "retries": retries,
                },
            )
            for orig_u, full_u in zip(chunk, full_chunk):
                entry = raw_map.get(full_u)
                if entry is None:
                    # Worker stopped early due to circuit breaker
                    results[orig_u] = (0, None)
                    continue
                st = int(entry.get("status", 0))
                txt = entry.get("text")
                parsed = None
                if st == 200 and txt:
                    try:
                        parsed = json.loads(txt)
                        ok_count += 1
                        consec_blocks = 0
                    except Exception:
                        st = -1
                        fail_count += 1
                elif st == 404:
                    pass
                else:
                    fail_count += 1
                    if st in (429, 503, 403):
                        consec_blocks += 1
                        if consec_blocks >= max_blocks:
                            circuit_opened = True
                results[orig_u] = (st, parsed)

            done_count += len(chunk)
            if done_count == total or done_count % (chunk_size * 2) == 0 or start == 0 or circuit_opened:
                print(f"    [{label}] {done_count}/{total} processed (ok={ok_count}, fail={fail_count})")

            if circuit_opened:
                print(
                    f"    [CIRCUIT BREAKER] Received {consec_blocks} consecutive HTTP 429/503/403 responses on [{label}]. "
                    "Stopping further per-event requests to respect server rate limits (keeping already-loaded snapshot data)."
                )
                break

        return results
