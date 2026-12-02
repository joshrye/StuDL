# StuDL

Python CLI for downloading Studocu documents as PDF using [`zendriver`](https://github.com/cdpdriver/zendriver), direct CDN asset reconstruction, and Chrome DevTools Protocol (`Page.printToPDF`).

## How it works

1. Launches Chrome/Chromium/Edge via `zendriver` and navigates to the Studocu document URL (clearing cookies and opening a fresh tab if Studocu returns an `Access Blocked` page).
2. Reads the pristine `#__NEXT_DATA__` `documentAccess` model to classify every page:
   - **Free / unlocked pages**: recovers the full `.page` text layer and `bg{hex}.png` figure layer (or clear raster on scanned documents).
   - **Premium-locked pages** (pages omitted from `signedQueryParams.pages`): preserves Studocu's blurred preview and labels them cleanly (`Page N is premium-locked...`).
3. **Direct reconstruction (fast path)**: concurrently fetches the skeleton HTML, document CSS, unlocked `.page` fragments, images, and referenced `@font-face` fonts directly from Studocu's signed CDN URLs in Python (`assembler.py`), then serves the sanitized isolated bundle over an ephemeral local `127.0.0.1` HTTP/1.1 server (`LocalAssetServer`) for printing.
4. **Live DOM capture (fallback path)**: if a document does not expose directly addressable skeleton/CSS assets, injects `assets/bridge.js` + `assets/style.css`, patches `#__NEXT_DATA__` and React fiber props (`isBlurred`, `hasBlurredImage`), captures `.pf` pages, embeds CDN images, and builds an isolated `#sh-dl-overlay` container.
5. Waits for `@font-face` fonts and images, emits per-page `@page` CSS size rules, and prints directly to a multi-page PDF via `tab.print_to_pdf(..., print_background=True, prefer_css_page_size=True)`.

## Installation

```bash
cd StuDL
pip install -r requirements.txt
```

## Usage

```bash
py main.py "https://www.studocu.com/en-us/document/..." -o output.pdf
```

Options:
- `-o`, `--output`: Output PDF file path or directory (if a directory is given, saves `<sanitized-title>.pdf` inside it).
- `-d`, `--output-dir`: Directory for auto-named PDFs when `--output` is omitted (default: `.`).
- `--headless`: Run Chrome in headless mode (default).
- `--headed`, `--no-headless`: Show the browser window instead of running headless.
- `--user-data-dir`: Custom Chrome profile directory.
- `--browser-path`: Explicit Chrome/Chromium/Brave binary path.
- `--no-sandbox`: Disable Chrome sandbox.
- `--page-timeout`: Max wait in ms per page (default: `4500`).
- `--load-timeout`: Max wait in seconds for initial viewer load (default: `35.0`).
- `--retries`: Retries with cookie reset on `Access Blocked` pages (default: `2`).
- `--keep-open`: Keep the browser open after printing (for debugging).
- `-v`, `--verbose`: Debug logging.

## Acknowledgments

This project is based on [StudocuHack](https://github.com/danieltyukov/studocuhack),
which explores Studocu document handling and PDF export.
