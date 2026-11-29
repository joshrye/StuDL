"""Studocu document downloader using zendriver + CDP printToPDF."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from functools import lru_cache
import json
import logging
from pathlib import Path
import re
from typing import Any, Callable
from urllib.parse import urlparse

import requests
import zendriver as zd

logger = logging.getLogger("studl")

ProgressCallback = Callable[[str, int, int], None]

_ASSETS_DIR = Path(__file__).resolve().parent / "assets"

_KNOWN_HOSTS = (
    "studocu.com",
    "studeersnel.nl",
    "studocu.vn",
    "studocu.id",
)

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


class StudocuDownloadError(RuntimeError):
    """Base error raised when a Studocu document cannot be downloaded."""


class AccessBlockedError(StudocuDownloadError):
    """Raised when Studocu blocks access or presents an anti-bot challenge."""


class ViewerNotFoundError(StudocuDownloadError):
    """Raised when no document pages are found on the target page."""


@dataclass(slots=True)
class DownloadOptions:
    """Configuration options for :func:`download_document`."""

    output: Path | str | None = None
    output_dir: Path | str = field(default_factory=lambda: Path("."))
    headless: bool = True
    user_data_dir: Path | None = None
    browser_executable_path: Path | None = None
    sandbox: bool = True
    page_timeout_ms: int = 4500
    load_timeout_s: float = 35.0
    max_block_retries: int = 2
    keep_open: bool = False
    on_progress: ProgressCallback | None = None


@dataclass(slots=True)
class DownloadResult:
    """Outcome summary returned after saving a PDF."""

    output_path: Path
    title: str
    page_count: int
    recovered_pages: list[int]
    gated_pages: list[int]
    embedded_images: int
    failed_images: int


@lru_cache(maxsize=4)
def _load_asset(filename: str) -> str:
    """Load a bundled JS or CSS asset from ``assets/``."""
    return (_ASSETS_DIR / filename).read_text(encoding="utf-8")


def validate_studocu_url(url: str) -> str:
    """Validate that ``url`` is an HTTP(S) URL pointing to a Studocu domain."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid URL: {url!r}")
    host = (parsed.hostname or "").lower()
    if (
        not any(host == known or host.endswith("." + known) for known in _KNOWN_HOSTS)
        and "studocu" not in host
        and "studeersnel" not in host
    ):
        raise ValueError(
            f"URL host {host!r} does not appear to be a Studocu / Studeersnel domain"
        )
    return cleaned


def sanitize_filename(name: str, default: str = "document", max_length: int = 160) -> str:
    """Sanitize a document title into a safe cross-platform filename stem."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = default
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned or default


def resolve_output_path(
    output: Path | str | None,
    output_dir: Path | str,
    title: str,
) -> Path:
    """Resolve the destination PDF path, treating directories as target folders."""
    default_name = f"{sanitize_filename(title)}.pdf"
    if output is None:
        return Path(output_dir) / default_name
    raw = str(output)
    out_path = Path(output)
    if raw.endswith(("/", "\\")) or (out_path.exists() and out_path.is_dir()):
        return out_path / default_name
    return out_path


def _emit_progress(
    cb: ProgressCallback | None,
    stage: str,
    current: int,
    total: int,
) -> None:
    if cb is not None:
        cb(stage, current, total)


def _classify_pages(
    access_data: dict[str, Any] | None,
    total_pages: int,
) -> tuple[list[int], list[int]]:
    """Return ``(recovered_pages, gated_pages)`` 1-based lists from bridge accessData."""
    all_pages = list(range(1, total_pages + 1))
    if not isinstance(access_data, dict) or not access_data.get("hasTextLayer"):
        return all_pages, []

    raw_params = access_data.get("pageParams") or {}
    unlocked = {
        str(k)
        for k, v in raw_params.items()
        if isinstance(v, str) and v
    }
    gated = [n for n in all_pages if str(n) not in unlocked]
    recovered = [n for n in all_pages if str(n) in unlocked]
    return recovered, gated


def _fetch_images_as_data_uris(urls: list[str]) -> dict[str, str]:
    """Fetch CDN images with no credentials as data URIs when browser fetch fails."""
    result: dict[str, str] = {}
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            )
        }
    )
    for url in urls:
        try:
            resp = session.get(url, timeout=15)
            if resp.ok and resp.content:
                ctype = resp.headers.get("Content-Type", "image/png").split(";")[0].strip()
                if not ctype:
                    ctype = "image/png"
                b64 = base64.b64encode(resp.content).decode("ascii")
                result[url] = f"data:{ctype};base64,{b64}"
        except requests.RequestException as exc:
            logger.debug("Fallback image fetch failed for %s: %s", url, exc)
    return result


async def _start_browser(options: DownloadOptions) -> zd.Browser:
    config = zd.Config(
        user_data_dir=(
            options.user_data_dir
            if options.user_data_dir is not None
            else zd.core.config.AUTO
        ),
        headless=options.headless,
        browser_executable_path=(
            options.browser_executable_path
            if options.browser_executable_path is not None
            else zd.core.config.AUTO
        ),
        browser_args=["--window-size=1280,900"],
        sandbox=options.sandbox,
        screen=zd.Screen(1280, 900) if options.headless else None,
    )
    return await zd.start(config)


async def _stop_browser(browser: zd.Browser | None) -> None:
    if browser is None:
        return
    try:
        if not browser.stopped:
            await browser.stop()
    except Exception:
        pass


async def _wait_for_viewer(tab: zd.Tab, timeout_s: float) -> dict[str, Any]:
    bridge_js = _load_asset("bridge.js")
    deadline = asyncio.get_running_loop().time() + timeout_s
    last_status: dict[str, Any] = {}
    blocked_since: float | None = None

    while asyncio.get_running_loop().time() < deadline:
        try:
            await tab.evaluate(bridge_js)
            status = await tab.evaluate("window.__StuDL.getStatus()")
            if isinstance(status, dict):
                last_status = status
                if status.get("hasContainer") and (status.get("viewerPageCount") or 0) > 0:
                    if status.get("hasValidNextData") or status.get("readyState") == "complete":
                        return status
                if status.get("isAccessBlocked"):
                    now = asyncio.get_running_loop().time()
                    if blocked_since is None:
                        blocked_since = now
                    elif now - blocked_since >= 1.5:
                        return status
                else:
                    blocked_since = None
        except Exception as exc:
            logger.debug("Waiting for viewer readiness: %s", exc)

        await asyncio.sleep(0.4)

    return last_status


async def _open_document_tab(
    browser: zd.Browser,
    url: str,
    options: DownloadOptions,
) -> tuple[zd.Tab, dict[str, Any]]:
    tab = await browser.get(url)
    status: dict[str, Any] = {}

    for attempt in range(options.max_block_retries + 1):
        if attempt > 0:
            logger.warning(
                "Access blocked or viewer missing; clearing cookies and opening a fresh tab (retry %d/%d)",
                attempt,
                options.max_block_retries,
            )
            try:
                await browser.cookies.clear()
            except Exception as exc:
                logger.debug("Failed to clear cookies: %s", exc)
            old_tab = tab
            tab = await browser.get(url, new_tab=True)
            try:
                await old_tab.close()
            except Exception:
                pass

        try:
            await tab.bring_to_front()
        except Exception:
            pass

        status = await _wait_for_viewer(tab, options.load_timeout_s)
        if status.get("hasContainer") and (status.get("viewerPageCount") or 0) > 0:
            return tab, status

        if not status.get("isAccessBlocked") and attempt >= options.max_block_retries:
            break

    if status.get("isAccessBlocked"):
        raise AccessBlockedError(
            "Studocu served an Access Blocked / anti-bot page after retries. "
            "Wait a bit or open the URL in headed mode to check."
        )
    raise ViewerNotFoundError(
        "Could not find the Studocu document viewer (.p2hv / .pf) before timeout."
    )


async def download_document(
    url: str,
    options: DownloadOptions | None = None,
) -> DownloadResult:
    """Open ``url`` in zendriver, unlock/capture every page, and save a PDF."""
    opts = options or DownloadOptions()
    target_url = validate_studocu_url(url)
    style_css = _load_asset("style.css")

    browser: zd.Browser | None = None
    try:
        browser = await _start_browser(opts)
        tab, _status = await _open_document_tab(browser, target_url, opts)
        try:
            await tab.bring_to_front()
        except Exception:
            pass

        prep = await tab.evaluate(f"window.__StuDL.prepareDocument({json.dumps(style_css)})")
        if not isinstance(prep, dict):
            raise StudocuDownloadError("Failed to prepare document via browser bridge.")

        title = str(prep.get("title") or "document").strip() or "document"
        viewer_page_count = int(prep.get("viewerPageCount") or 0)
        if viewer_page_count <= 0:
            raise ViewerNotFoundError("Document viewer reported 0 pages.")

        recovered_pages, gated_pages = _classify_pages(
            prep.get("accessData"), viewer_page_count
        )
        if gated_pages:
            logger.warning(
                "%d of %d pages fully recovered. Pages %s are premium-locked "
                "(Studocu does not send their text layer to non-subscribers).",
                len(recovered_pages),
                viewer_page_count,
                ", ".join(str(p) for p in gated_pages),
            )

        _emit_progress(opts.on_progress, "capturing", 0, viewer_page_count)
        for idx in range(viewer_page_count):
            await tab.evaluate(
                f"window.__StuDL.capturePage({idx}, {int(opts.page_timeout_ms)})",
                await_promise=True,
            )
            _emit_progress(opts.on_progress, "capturing", idx + 1, viewer_page_count)

        _emit_progress(opts.on_progress, "assembling", 0, 1)
        overlay_info = await tab.evaluate(
            "window.__StuDL.buildOverlay()",
            await_promise=True,
        )
        if not isinstance(overlay_info, dict):
            raise StudocuDownloadError("Failed to build print overlay.")

        failed_urls = list(overlay_info.get("failedUrls") or [])
        embedded_count = int(overlay_info.get("embeddedCount") or 0)
        total_urls = int(overlay_info.get("totalUrls") or 0)

        if failed_urls:
            logger.info(
                "Fetching %d remaining CDN image(s) from Python fallback...",
                len(failed_urls),
            )
            fallback_map = await asyncio.to_thread(_fetch_images_as_data_uris, failed_urls)
            if fallback_map:
                replaced = await tab.evaluate(
                    f"window.__StuDL.setImageDataUris({json.dumps(fallback_map)})",
                    await_promise=True,
                )
                embedded_count += int(replaced or 0)
                failed_urls = [u for u in failed_urls if u not in fallback_map]

        _emit_progress(opts.on_progress, "embedding", embedded_count, total_urls)

        output_path = resolve_output_path(opts.output, opts.output_dir, title)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        _emit_progress(opts.on_progress, "printing", 0, 1)
        await tab.print_to_pdf(
            output_path,
            print_background=True,
            prefer_css_page_size=True,
            margin_top=0.0,
            margin_bottom=0.0,
            margin_left=0.0,
            margin_right=0.0,
        )
        _emit_progress(opts.on_progress, "printing", 1, 1)

        if not output_path.exists() or output_path.stat().st_size == 0:
            raise StudocuDownloadError(f"Generated PDF is empty: {output_path}")

        return DownloadResult(
            output_path=output_path,
            title=title,
            page_count=int(overlay_info.get("pageCount") or viewer_page_count),
            recovered_pages=recovered_pages,
            gated_pages=gated_pages,
            embedded_images=embedded_count,
            failed_images=len(failed_urls),
        )
    finally:
        if not opts.keep_open:
            await _stop_browser(browser)
