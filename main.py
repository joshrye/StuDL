"""CLI entrypoint for StuDL (`py main.py`)."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import sys
from typing import Sequence

from downloader import DownloadOptions, StudocuDownloadError, download_document


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="py main.py",
        description="Download Studocu documents as PDF using zendriver (ported from StudocuHack).",
    )
    parser.add_argument(
        "url",
        help="Studocu document URL (studocu.com, studeersnel.nl, studocu.vn, studocu.id).",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output PDF file path or directory. If a directory is given, saves <document-title>.pdf inside it.",
    )
    parser.add_argument(
        "-d",
        "--output-dir",
        type=Path,
        default=Path("."),
        help="Directory for auto-named PDFs when --output is omitted (default: current directory).",
    )
    parser.set_defaults(headless=True)
    browser_mode = parser.add_mutually_exclusive_group()
    browser_mode.add_argument(
        "--headless",
        action="store_true",
        dest="headless",
        default=argparse.SUPPRESS,
        help="Run Chrome in headless mode (default).",
    )
    browser_mode.add_argument(
        "--headed",
        "--no-headless",
        action="store_false",
        dest="headless",
        default=argparse.SUPPRESS,
        help="Show the browser window instead of running headless.",
    )
    parser.add_argument(
        "--user-data-dir",
        type=Path,
        default=None,
        help="Optional Chrome user data directory.",
    )
    parser.add_argument(
        "--browser-path",
        type=Path,
        default=None,
        help="Optional path to Chrome/Chromium/Brave executable.",
    )
    parser.add_argument(
        "--no-sandbox",
        action="store_true",
        help="Disable Chrome sandbox (useful inside containers).",
    )
    parser.add_argument(
        "--page-timeout",
        type=int,
        default=4500,
        help="Max wait in milliseconds per page while scrolling/capturing (default: 4500).",
    )
    parser.add_argument(
        "--load-timeout",
        type=float,
        default=35.0,
        help="Max wait in seconds for initial document viewer load (default: 35.0).",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=2,
        help="Retries with cookie reset on Access Blocked pages (default: 2).",
    )
    parser.add_argument(
        "--keep-open",
        action="store_true",
        help="Keep the browser open after printing (for debugging).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def _print_progress(stage: str, current: int, total: int) -> None:
    if stage == "fetching":
        sys.stderr.write(f"\rFetching document assets: {current}/{total}")
        if current >= total:
            sys.stderr.write("\n")
        sys.stderr.flush()
    elif stage == "capturing":
        sys.stderr.write(f"\rCapturing pages: {current}/{total}")
        if current >= total:
            sys.stderr.write("\n")
        sys.stderr.flush()
    elif stage == "embedding":
        sys.stderr.write(f"Embedded CDN images: {current}/{total}\n")
        sys.stderr.flush()
    elif stage == "printing" and current == 0:
        sys.stderr.write("Rendering PDF via CDP printToPDF...\n")
        sys.stderr.flush()


async def _run(args: argparse.Namespace) -> int:
    options = DownloadOptions(
        output=args.output,
        output_dir=args.output_dir,
        headless=args.headless,
        user_data_dir=args.user_data_dir,
        browser_executable_path=args.browser_path,
        sandbox=not args.no_sandbox,
        page_timeout_ms=args.page_timeout,
        load_timeout_s=args.load_timeout,
        max_block_retries=args.retries,
        keep_open=args.keep_open,
        on_progress=_print_progress,
    )
    result = await download_document(args.url, options)
    print(f"Saved: {result.output_path} ({result.page_count} pages)")
    if result.gated_pages:
        gated_list = ", ".join(str(p) for p in result.gated_pages)
        print(
            f"Note: {len(result.recovered_pages)} of {result.page_count} pages fully recovered; "
            f"pages [{gated_list}] are premium-locked and keep Studocu's blurred preview."
        )
    if result.failed_images:
        print(
            f"Warning: {result.failed_images} image(s) could not be embedded as data URIs.",
            file=sys.stderr,
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return asyncio.run(_run(args))
    except (ValueError, StudocuDownloadError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
