"""Direct document reconstruction and local ephemeral HTTP asset server for StuDL."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from functools import partial
from html import escape as html_escape
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import mimetypes
from pathlib import Path
import re
import sys
import threading
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import requests

logger = logging.getLogger("studl")

_DEFAULT_DOC_ASSETS = "https://doc-assets.studocu.com/"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_STRIPPED_SUBTREE_TAGS = frozenset(
    {"script", "iframe", "object", "embed", "link", "style"}
)

_FONT_FACE_RE = re.compile(r"@font-face\s*\{[^}]*\}", re.IGNORECASE)
_FONT_FAMILY_PROP_RE = re.compile(
    r"font-family\s*:\s*(['\"]?)([^;'\"\}]+)\1", re.IGNORECASE
)
_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^)'\"]+)\1\s*\)", re.IGNORECASE)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_RULE_RE = re.compile(r"([^{}@;]+)\{([^{}]*)\}")
_CLASS_IDENT_RE = re.compile(r"\.([A-Za-z0-9_-]+)")
_INLINE_FONT_FAMILY_RE = re.compile(
    r"font-family\s*:\s*(['\"]?)([^;'\"\}]+)\1", re.IGNORECASE
)
_CLASS_TOKEN_RE = re.compile(r"\bclass\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.I)
_INLINE_STYLE_HIDE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|filter\s*:[^;]*|opacity\s*:\s*0(?:\.0+)?)\s*(?=;|$)",
    re.IGNORECASE,
)
_SVG_CONTAINER_TAGS = frozenset({"svg"})
_HAS_TEXT_NODE_RE = re.compile(
    r"<span\b|class\s*=\s*[\"'][^\"']*\bt\b|font-family\s*:",
    re.IGNORECASE,
)

_PRINT_BASE_CSS = """
html, body {
    margin: 0 !important;
    padding: 0 !important;
    background: #fff !important;
    width: auto !important;
    height: auto !important;
    overflow: visible !important;
}
.p2hv,
.p2hv #page-container {
    position: static !important;
    width: auto !important;
    height: auto !important;
    overflow: visible !important;
    margin: 0 !important;
    padding: 0 !important;
    background: transparent !important;
}
.p2hv .pf {
    display: block !important;
    margin: 0 !important;
    box-shadow: none !important;
    overflow: hidden !important;
    filter: none !important;
    opacity: 1 !important;
    page-break-after: always;
    break-after: page;
    page-break-inside: avoid;
    break-inside: avoid;
}
.p2hv .pf:last-child {
    page-break-after: auto;
    break-after: auto;
}
.p2hv .page-content,
.p2hv .pc {
    display: block !important;
    visibility: visible !important;
    filter: none !important;
    opacity: 1 !important;
}
.p2hv .pf img {
    filter: none !important;
    opacity: 1 !important;
    visibility: visible !important;
}
.sh-gated-note {
    position: absolute !important;
    left: 0 !important;
    right: 0 !important;
    top: 0 !important;
    z-index: 30 !important;
    box-sizing: border-box !important;
    margin: 0 !important;
    padding: 10px 16px !important;
    background: rgba(26, 26, 46, 0.92) !important;
    color: #fff !important;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif !important;
    font-size: 13px !important;
    line-height: 1.45 !important;
    text-align: center !important;
    border-bottom: 2px solid #4D8BF5 !important;
    pointer-events: none !important;
}
@media screen {
    body.studl-preview {
        background: #525659 !important;
    }
    body.studl-preview .p2hv .pf {
        margin: 12px auto !important;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.4) !important;
    }
}
@media print {
    .sh-gated-note {
        background: #fff !important;
        color: #000 !important;
        border-bottom: 1px solid #000 !important;
        border-top: 0 !important;
        font-size: 11px !important;
        padding: 6px 12px !important;
    }
    body.studl-preview {
        background: #fff !important;
    }
    body.studl-preview .p2hv .pf {
        margin: 0 !important;
        box-shadow: none !important;
    }
}
@page {
    margin: 0;
}
""".strip()


@dataclass(slots=True)
class DocumentAccess:
    """Normalized Studocu ``documentAccess`` model extracted from ``#__NEXT_DATA__``."""

    object_key: str
    base_url: str
    html_params: str
    css_params: str
    bg_params: str
    blurred_params: str
    page_params: dict[int, str]
    has_text_layer: bool
    has_blurred_pages: bool
    page_count: int
    title: str
    global_params: str = ""
    has_page_list: bool = False

    @property
    def uses_global_pages(self) -> bool:
        """Whether unlocked ``.page`` fragments are signed via wildcard ``global`` policy."""
        return bool(self.global_params) and not self.has_page_list and not self.has_blurred_pages

    @property
    def supports_direct_assembly(self) -> bool:
        """Whether HTML/CSS skeleton or page assets are directly addressable."""
        if self.html_params and self.css_params and self.page_count > 0:
            return True
        if self.has_text_layer and (self.page_params or self.uses_global_pages) and self.css_params:
            return True
        return False

    def html_url(self) -> str:
        if not self.html_params:
            return ""
        return f"{self.base_url}{self.object_key}.html{self.html_params}"

    def css_url(self) -> str:
        if not self.css_params:
            return ""
        return f"{self.base_url}{self.object_key}.css{self.css_params}"

    def page_url(self, page_num: int) -> str:
        param = self.page_params.get(page_num, "")
        if not param and self.uses_global_pages:
            param = self.global_params
        if not param:
            return ""
        return f"{self.base_url}{self.object_key}{page_num}.page{param}"

    def bg_url(self, page_num: int) -> str:
        if not self.bg_params:
            return ""
        return f"{self.base_url}bg{page_num:x}.png{self.bg_params}"

    def blurred_page_url(self, page_num: int) -> str:
        if not self.blurred_params:
            return ""
        return f"{self.base_url}pages/blurred/page{page_num}.webp{self.blurred_params}"


@dataclass(slots=True)
class PageSkeleton:
    """Page container shell parsed from ``<objectKey>.html``."""

    page_num: int
    elem_id: str
    classes: str
    data_page_no: str
    style: str = ""


@dataclass(slots=True)
class AssembledDocument:
    """Complete in-memory asset bundle ready to serve to Chrome for printing."""

    routes: dict[str, tuple[bytes, str]]
    page_count: int
    recovered_pages: list[int]
    gated_pages: list[int]
    embedded_images: int
    failed_images: int
    loaded_fonts: int = 0


def _pick_param(sp: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = sp.get(key)
        if isinstance(val, str) and val:
            return val
    return ""


def parse_document_access(
    da: dict[str, Any] | None,
    *,
    page_count: int = 0,
    title: str = "",
) -> DocumentAccess | None:
    """Parse raw ``documentAccess`` dict into a normalized :class:`DocumentAccess`."""
    if not isinstance(da, dict):
        return None
    object_key = da.get("objectKey")
    sp = da.get("signedQueryParams")
    if not isinstance(object_key, str) or not object_key or not isinstance(sp, dict):
        return None

    raw_base = da.get("url")
    if isinstance(raw_base, str) and raw_base.startswith(("http://", "https://")):
        base_url = raw_base.rstrip("/") + "/"
    else:
        base_url = f"{_DEFAULT_DOC_ASSETS}{object_key}/html/"

    raw_pages = sp.get("pages")
    has_page_list = isinstance(raw_pages, list)
    global_params = _pick_param(sp, "global")
    has_blurred_pages = bool(da.get("hasBlurredPages"))
    has_text_layer = has_page_list or (bool(global_params) and not has_blurred_pages)
    page_params: dict[int, str] = {}
    if has_page_list:
        for entry in raw_pages:
            if not isinstance(entry, dict):
                continue
            pnum = entry.get("pageNumber")
            if isinstance(pnum, str) and pnum.isdigit():
                pnum = int(pnum)
            param = entry.get("signedQueryParams")
            if (
                isinstance(pnum, int)
                and not isinstance(pnum, bool)
                and pnum > 0
                and isinstance(param, str)
                and param
            ):
                page_params[pnum] = param

    max_unlocked = max(page_params.keys(), default=0)
    resolved_count = max(int(page_count or 0), max_unlocked)

    return DocumentAccess(
        object_key=object_key,
        base_url=base_url,
        html_params=_pick_param(sp, "html", "global"),
        css_params=_pick_param(sp, "css", "global"),
        bg_params=_pick_param(sp, "png", "global"),
        blurred_params=_pick_param(sp, "blurredPage", "global"),
        page_params=page_params,
        has_text_layer=has_text_layer,
        has_blurred_pages=has_blurred_pages,
        page_count=resolved_count,
        title=title.strip() or "document",
        global_params=global_params,
        has_page_list=has_page_list,
    )


def classify_pages(
    access: DocumentAccess | None,
    total_pages: int,
) -> tuple[list[int], list[int]]:
    """Return ``(recovered_pages, gated_pages)`` 1-based page lists."""
    all_pages = list(range(1, total_pages + 1))
    if access is None or not access.has_text_layer or access.uses_global_pages:
        return all_pages, []
    recovered = [n for n in all_pages if n in access.page_params]
    gated = [n for n in all_pages if n not in access.page_params]
    return recovered, gated


def deblur_url(url: str) -> str | None:
    """Rewrite a Studocu ``/blurred/`` image URL to its clear asset URL."""
    if not url or "/blurred/" not in url:
        return None
    return url.replace("/pages/blurred/", "/pages/").replace("/blurred/", "/")


def resolve_cdn_image_url(
    raw_src: str,
    base_url: str,
    bg_params: str,
    *,
    deblur: bool = True,
) -> str:
    """Resolve a page-relative or absolute image ``src`` to a signed CDN URL."""
    src = (raw_src or "").strip()
    if not src or src.startswith(("data:", "blob:")):
        return src
    if deblur:
        unblurred = deblur_url(src)
        if unblurred:
            src = unblurred
    parsed = urlparse(src)
    if parsed.scheme in ("http", "https"):
        return src
    joined = urljoin(base_url, src)
    if bg_params and not urlparse(joined).query:
        joined += bg_params
    return joined


class _SkeletonParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pages: list[PageSkeleton] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "div":
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = attr_map.get("class", "")
        if "pf" not in classes.split():
            return
        idx = len(self.pages) + 1
        elem_id = attr_map.get("id") or f"pf{idx:x}"
        page_no = attr_map.get("data-page-no") or f"{idx:x}"
        raw_style = attr_map.get("style", "")
        clean_style = _INLINE_STYLE_HIDE_RE.sub("", raw_style).strip(" ;")
        self.pages.append(
            PageSkeleton(
                page_num=idx,
                elem_id=elem_id,
                classes=classes,
                data_page_no=page_no,
                style=clean_style,
            )
        )


def parse_skeleton_pages(skeleton_html: str, fallback_count: int) -> list[PageSkeleton]:
    """Extract per-page ``.pf`` wrappers from ``<objectKey>.html``."""
    parser = _SkeletonParser()
    if skeleton_html:
        parser.feed(skeleton_html)
        parser.close()
    if parser.pages:
        return parser.pages
    return [
        PageSkeleton(
            page_num=n,
            elem_id=f"pf{n:x}",
            classes="pf w0 h0",
            data_page_no=f"{n:x}",
        )
        for n in range(1, max(fallback_count, 0) + 1)
    ]


class _PageFragmentSanitizer(HTMLParser):
    """Sanitize a ``.page`` HTML fragment and rewrite ``<img>`` sources to local routes."""

    def __init__(self, rewrite_img_src: Callable[[str], str]) -> None:
        super().__init__(convert_charrefs=True)
        self._rewrite_img_src = rewrite_img_src
        self._chunks: list[str] = []
        self._skip_stack: list[str] = []
        self._svg_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._emit_start(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._emit_start(tag, attrs, self_closing=True)

    def _emit_start(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
        *,
        self_closing: bool,
    ) -> None:
        tag_l = tag.lower()
        if tag_l in _STRIPPED_SUBTREE_TAGS:
            if not self_closing and tag_l not in _VOID_ELEMENTS:
                self._skip_stack.append(tag_l)
            return
        if self._skip_stack:
            return

        if tag_l in _SVG_CONTAINER_TAGS and not self_closing:
            self._svg_depth += 1

        cleaned_attrs: list[tuple[str, str | None]] = []
        src_idx: int | None = None
        src_val = ""
        deferred_data_src: str | None = None
        for raw_name, raw_val in attrs:
            name_l = raw_name.lower()
            if name_l.startswith("on"):
                continue
            val = raw_val or ""
            if name_l in ("src", "href") and re.match(r"^\s*(?:javascript|vbscript):", val, re.I):
                continue
            if tag_l == "img":
                if name_l in ("srcset", "loading", "decoding"):
                    continue
                if name_l == "data-src":
                    deferred_data_src = val
                    continue
                if name_l == "src":
                    src_idx = len(cleaned_attrs)
                    src_val = val
                    val = self._rewrite_img_src(val)
            cleaned_attrs.append((raw_name, val if raw_val is not None else None))

        if tag_l == "img":
            if deferred_data_src and (src_idx is None or not src_val or src_val.startswith("data:")):
                rewritten_deferred = self._rewrite_img_src(deferred_data_src)
                if src_idx is None:
                    cleaned_attrs.append(("src", rewritten_deferred))
                else:
                    cleaned_attrs[src_idx] = ("src", rewritten_deferred)
            cleaned_attrs.append(("loading", "eager"))
            cleaned_attrs.append(("decoding", "sync"))

        attr_str = "".join(
            f' {name}="{html_escape(val, quote=True)}"' if val is not None else f" {name}"
            for name, val in cleaned_attrs
        )
        close_slash = " /" if (self_closing and self._svg_depth > 0 and tag_l not in _VOID_ELEMENTS) else ""
        self._chunks.append(f"<{tag_l}{attr_str}{close_slash}>")

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if self._skip_stack:
            if self._skip_stack[-1] == tag_l:
                self._skip_stack.pop()
            return
        if tag_l in _VOID_ELEMENTS or tag_l in _STRIPPED_SUBTREE_TAGS:
            return
        if tag_l in _SVG_CONTAINER_TAGS and self._svg_depth > 0:
            self._svg_depth -= 1
        self._chunks.append(f"</{tag_l}>")

    def handle_data(self, data: str) -> None:
        if not self._skip_stack and data:
            self._chunks.append(html_escape(data, quote=False))

    def get_html(self) -> str:
        return "".join(self._chunks)


def sanitize_and_rewrite_page_html(
    page_html: str,
    base_url: str,
    bg_params: str,
    register_image: Callable[[str], str],
) -> str:
    """Sanitize a ``.page`` fragment and map its ``<img>`` URLs via ``register_image``."""

    def _rewrite(src: str) -> str:
        resolved = resolve_cdn_image_url(src, base_url, bg_params, deblur=True)
        if not resolved or resolved.startswith(("data:", "blob:")):
            return resolved
        return register_image(resolved)

    sanitizer = _PageFragmentSanitizer(_rewrite)
    sanitizer.feed(page_html)
    sanitizer.close()
    return sanitizer.get_html()


def _primary_font_family(raw_value: str) -> str:
    first = raw_value.split(",", 1)[0]
    return first.strip().strip("\"'").lower()


def collect_used_font_families(css_text: str, page_fragments: list[str]) -> set[str]:
    """Determine which CSS ``font-family`` names (lowercased) are referenced by rendered pages."""
    clean_css = _CSS_COMMENT_RE.sub("", css_text)
    class_to_family: dict[str, str] = {}
    for rule_match in _CSS_RULE_RE.finditer(clean_css):
        body = rule_match.group(2)
        if "font-family" not in body.lower():
            continue
        fam_match = _FONT_FAMILY_PROP_RE.search(body)
        if not fam_match:
            continue
        fam_name = _primary_font_family(fam_match.group(2))
        if not fam_name:
            continue
        for sel_part in rule_match.group(1).split(","):
            tail = re.split(r"[\s>+~]+", sel_part.strip())[-1]
            for cls_match in _CLASS_IDENT_RE.finditer(tail):
                class_to_family[cls_match.group(1)] = fam_name

    used_families: set[str] = set()
    for frag in page_fragments:
        for cls_match in _CLASS_TOKEN_RE.finditer(frag):
            tokens = (cls_match.group(1) or cls_match.group(2) or cls_match.group(3) or "").split()
            for tok in tokens:
                fam = class_to_family.get(tok)
                if fam:
                    used_families.add(fam)
        for fam_match in _INLINE_FONT_FAMILY_RE.finditer(frag):
            fam = _primary_font_family(fam_match.group(2))
            if fam:
                used_families.add(fam)
    return used_families


def rewrite_css_fonts(
    css_text: str,
    css_url: str,
    used_families: set[str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Rewrite ``@font-face`` URLs to local ``/fonts/<n>.<ext>`` routes.

    When ``used_families`` is provided (lowercased family names), only fonts
    referenced by the rendered pages are scheduled for download; unused
    ``@font-face`` blocks are omitted from the rewritten CSS.
    """
    used_lower = {f.lower() for f in used_families} if used_families is not None else None
    font_url_to_route: dict[str, str] = {}
    counter = 0

    def _replace_block(match: re.Match[str]) -> str:
        nonlocal counter
        block = match.group(0)
        fam_match = _FONT_FAMILY_PROP_RE.search(block)
        fam = _primary_font_family(fam_match.group(2)) if fam_match else ""
        if used_lower is not None and fam and fam not in used_lower:
            return ""

        def _replace_url(url_match: re.Match[str]) -> str:
            nonlocal counter
            raw_url = url_match.group(2).strip()
            if not raw_url or raw_url.startswith(("data:", "blob:")):
                return url_match.group(0)
            abs_url = urljoin(css_url, raw_url) if css_url else raw_url
            route = font_url_to_route.get(abs_url)
            if route is None:
                ext = Path(urlparse(abs_url).path).suffix or ".woff"
                route = f"/fonts/f{counter}{ext}"
                font_url_to_route[abs_url] = route
                counter += 1
            return f'url("{route}")'

        return _CSS_URL_RE.sub(_replace_url, block)

    rewritten = _FONT_FACE_RE.sub(_replace_block, css_text)
    return rewritten, font_url_to_route


def _build_http_session(pool_size: int = 32) -> requests.Session:
    """Create a pooled ``requests.Session`` for concurrent CDN asset fetches."""
    session = requests.Session()
    adapter = requests.adapters.HTTPAdapter(
        pool_connections=max(pool_size, 8),
        pool_maxsize=max(pool_size, 8),
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": _USER_AGENT})
    return session


def fetch_urls_parallel(
    urls: list[str],
    *,
    max_workers: int = 24,
    timeout_s: float = 15.0,
    on_item: Callable[[int, int], None] | None = None,
    session: requests.Session | None = None,
) -> tuple[dict[str, tuple[bytes, str]], list[str]]:
    """Fetch HTTP(S) URLs concurrently with a pooled ``requests.Session``."""
    unique_urls = list(dict.fromkeys(u for u in urls if u))
    if not unique_urls:
        return {}, []

    fetched: dict[str, tuple[bytes, str]] = {}
    failed: list[str] = []
    total = len(unique_urls)
    workers = min(max_workers, total)
    owns_session = session is None
    active_session = session if session is not None else _build_http_session(max(workers, 8))

    def _get(url: str) -> tuple[bytes, str] | None:
        try:
            resp = active_session.get(url, timeout=timeout_s)
            if resp.ok and resp.content:
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
                if not ctype:
                    guessed, _ = mimetypes.guess_type(urlparse(url).path)
                    ctype = guessed or "application/octet-stream"
                return resp.content, ctype
        except requests.RequestException as exc:
            logger.debug("Asset fetch failed for %s: %s", url, exc)
        return None

    try:
        completed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {pool.submit(_get, url): url for url in unique_urls}
            for future in as_completed(future_map):
                url = future_map[future]
                payload = future.result()
                if payload is not None:
                    fetched[url] = payload
                else:
                    failed.append(url)
                completed += 1
                if on_item is not None:
                    on_item(completed, total)
    finally:
        if owns_session:
            active_session.close()

    return fetched, failed


def _synthetic_bg_html(local_url: str) -> str:
    """Build a full-page image wrapper that inherits exact ``.pf`` dimensions."""
    return (
        f'<div class="pc"><img class="bi x0 y0" alt="" '
        f'src="{html_escape(local_url, quote=True)}" '
        f'style="position:absolute;top:0;left:0;width:100%;height:100%;" '
        f'loading="eager" decoding="sync"></div>'
    )


def _gated_note_html(page_num: int) -> str:
    msg = (
        f"Page {page_num} is premium-locked. Studocu does not send the text "
        "of this page to non-subscribers, so it cannot be unblurred."
    )
    return (
        f'<div data-sh-gated-note="{page_num}" class="sh-gated-note">'
        f"{html_escape(msg, quote=False)}</div>"
    )


def _guess_image_ext(url: str) -> str:
    ext = Path(urlparse(url).path).suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
        return ext
    return ".png"


def assemble_direct_document(
    access: DocumentAccess,
    *,
    timeout_s: float = 15.0,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> AssembledDocument:
    """Fetch all document assets concurrently and build an isolated local bundle."""
    html_url = access.html_url()
    css_url = access.css_url()

    # Pre-schedule everything known from #__NEXT_DATA__ in a single first wave
    # (skeleton HTML, CSS, unlocked .page text layers, and gated blurred previews).
    pre_recovered, pre_gated = classify_pages(access, access.page_count)
    page_url_by_num: dict[int, str] = {}
    if access.has_text_layer:
        for n in pre_recovered:
            u = access.page_url(n)
            if u:
                page_url_by_num[n] = u

    blur_url_by_num: dict[int, str] = {}
    for n in pre_gated:
        bu = access.blurred_page_url(n)
        if bu:
            blur_url_by_num[n] = bu

    wave1_urls: list[str] = []
    if html_url:
        wave1_urls.append(html_url)
    if css_url:
        wave1_urls.append(css_url)
    wave1_urls.extend(page_url_by_num.values())
    wave1_urls.extend(blur_url_by_num.values())

    estimated_total = max(len(wave1_urls) + max(access.page_count, 1), 1)
    if on_progress is not None:
        on_progress("fetching", 0, estimated_total)

    def _on_wave1_item(done: int, _total: int) -> None:
        if on_progress is not None:
            on_progress("fetching", done, max(estimated_total, done))

    with _build_http_session(pool_size=32) as session:
        wave1_blobs, _ = fetch_urls_parallel(
            wave1_urls,
            max_workers=24,
            timeout_s=timeout_s,
            on_item=_on_wave1_item if wave1_urls else None,
            session=session,
        )

        skeleton_html = (
            wave1_blobs[html_url][0].decode("utf-8", errors="replace")
            if html_url in wave1_blobs
            else ""
        )
        css_text = (
            wave1_blobs[css_url][0].decode("utf-8", errors="replace")
            if css_url in wave1_blobs
            else ""
        )
        if not css_text:
            raise RuntimeError("Document CSS could not be retrieved from CDN.")

        skeletons = parse_skeleton_pages(skeleton_html, access.page_count)
        page_count = len(skeletons)
        recovered_pages, gated_pages = classify_pages(access, page_count)
        recovered_set = set(recovered_pages)

        # Fetch any extra unlocked pages if skeleton reported more pages than document.numberOfPages
        extra_page_urls: list[str] = []
        if access.has_text_layer:
            for n in recovered_pages:
                if n not in page_url_by_num:
                    u = access.page_url(n)
                    if u:
                        page_url_by_num[n] = u
                        extra_page_urls.append(u)
        if extra_page_urls:
            extra_blobs, _ = fetch_urls_parallel(
                extra_page_urls,
                max_workers=16,
                timeout_s=timeout_s,
                session=session,
            )
            wave1_blobs.update(extra_blobs)

        # Sanitize page fragments, discover image URLs, and collect used fonts
        image_url_to_route: dict[str, str] = {}
        img_counter = 0

        def _register_image(cdn_url: str) -> str:
            nonlocal img_counter
            route = image_url_to_route.get(cdn_url)
            if route is None:
                route = f"/assets/img_{img_counter}{_guess_image_ext(cdn_url)}"
                image_url_to_route[cdn_url] = route
                img_counter += 1
            return route

        sanitized_fragments: dict[int, str] = {}
        has_any_text_nodes = False
        for skel in skeletons:
            n = skel.page_num
            if n in recovered_set:
                raw_frag = ""
                if access.has_text_layer:
                    p_url = page_url_by_num.get(n, "")
                    if p_url in wave1_blobs:
                        raw_frag = wave1_blobs[p_url][0].decode("utf-8", errors="replace")
                if raw_frag:
                    frag = sanitize_and_rewrite_page_html(
                        raw_frag,
                        access.base_url,
                        access.bg_params,
                        _register_image,
                    )
                    if _HAS_TEXT_NODE_RE.search(frag):
                        has_any_text_nodes = True
                    sanitized_fragments[n] = frag
                else:
                    bg = access.bg_url(n)
                    sanitized_fragments[n] = _synthetic_bg_html(_register_image(bg)) if bg else ""
            else:
                blur_url = blur_url_by_num.get(n) or access.blurred_page_url(n)
                img_tag = _synthetic_bg_html(_register_image(blur_url)) if blur_url else ""
                sanitized_fragments[n] = img_tag + _gated_note_html(n)

        used_families = collect_used_font_families(css_text, list(sanitized_fragments.values()))
        # If there are no text nodes at all (e.g. image-only document), download 0 fonts.
        # Only fall back to all fonts when text nodes exist but class mapping failed.
        font_filter: set[str] | None
        if used_families:
            font_filter = used_families
        elif has_any_text_nodes:
            font_filter = None
        else:
            font_filter = set()

        rewritten_css, font_url_to_route = rewrite_css_fonts(css_text, css_url, font_filter)

        # Batch 2: fetch remaining images (excluding already-fetched blurred previews) + used fonts
        pending_urls = [u for u in image_url_to_route if u not in wave1_blobs] + list(
            font_url_to_route.keys()
        )
        base_done = len(wave1_urls)
        total_units = max(base_done + len(pending_urls), 1)

        def _on_wave2_item(done: int, _total: int) -> None:
            if on_progress is not None:
                on_progress("fetching", base_done + done, total_units)

        wave2_blobs, _ = fetch_urls_parallel(
            pending_urls,
            max_workers=24,
            timeout_s=timeout_s,
            on_item=_on_wave2_item if pending_urls else None,
            session=session,
        )
        if on_progress is not None:
            on_progress("fetching", total_units, total_units)

    all_bins = wave1_blobs
    all_bins.update(wave2_blobs)

    routes: dict[str, tuple[bytes, str]] = {
        "/doc.css": (rewritten_css.encode("utf-8"), "text/css; charset=utf-8"),
    }

    embedded_images = 0
    failed_images = 0
    for cdn_url, route in image_url_to_route.items():
        if cdn_url in all_bins:
            routes[route] = all_bins[cdn_url]
            embedded_images += 1
        else:
            failed_images += 1

    loaded_fonts = 0
    for font_url, route in font_url_to_route.items():
        if font_url in all_bins:
            data, ctype = all_bins[font_url]
            if ctype == "application/octet-stream" and route.endswith(".woff"):
                ctype = "font/woff"
            elif ctype == "application/octet-stream" and route.endswith(".woff2"):
                ctype = "font/woff2"
            routes[route] = (data, ctype)
            loaded_fonts += 1

    page_divs = []
    for skel in skeletons:
        inner = sanitized_fragments.get(skel.page_num, "")
        style_attr = f' style="{html_escape(skel.style, quote=True)}"' if skel.style else ""
        page_divs.append(
            f'<div id="{html_escape(skel.elem_id, quote=True)}" '
            f'class="{html_escape(skel.classes, quote=True)}" '
            f'data-page-no="{html_escape(skel.data_page_no, quote=True)}"{style_attr}>'
            f"{inner}</div>"
        )

    index_html = (
        "<!DOCTYPE html>\n"
        '<html><head><meta charset="utf-8">\n'
        f"<title>{html_escape(access.title, quote=False)}</title>\n"
        '<link rel="stylesheet" href="/doc.css">\n'
        f"<style>{_PRINT_BASE_CSS}</style>\n"
        '<style id="studl-page-sizes"></style>\n'
        "</head>\n"
        '<body class="studl-preview">\n'
        '<div class="p2hv"><div id="page-container">\n'
        + "\n".join(page_divs)
        + "\n</div></div>\n"
        "<script>\n"
        "window.__StuDLPreparePrint = async function () {\n"
        "  if (document.fonts && document.fonts.ready) {\n"
        "    try { await Promise.race([document.fonts.ready, new Promise(r => setTimeout(r, 4000))]); } catch (e) {}\n"
        "  }\n"
        "  const imgs = Array.from(document.images);\n"
        "  await Promise.race([\n"
        "    Promise.all(imgs.map(img => {\n"
        "      if (img.complete) {\n"
        "        return img.decode ? img.decode().catch(() => {}) : Promise.resolve();\n"
        "      }\n"
        "      return new Promise(resolve => {\n"
        "        img.addEventListener('load', () => {\n"
        "          if (img.decode) img.decode().catch(() => {}).finally(resolve);\n"
        "          else resolve();\n"
        "        }, { once: true });\n"
        "        img.addEventListener('error', resolve, { once: true });\n"
        "      });\n"
        "    })),\n"
        "    new Promise(r => setTimeout(r, 5000))\n"
        "  ]);\n"
        "  const pfs = document.querySelectorAll('.pf');\n"
        "  const rules = [];\n"
        "  const names = Object.create(null);\n"
        "  pfs.forEach(pf => {\n"
        "    const r = pf.getBoundingClientRect();\n"
        "    const w = Math.ceil(r.width - 0.01);\n"
        "    const h = Math.ceil(r.height - 0.01);\n"
        "    if (!(w > 0 && h > 0)) return;\n"
        "    const key = w + 'x' + h;\n"
        "    if (!names[key]) {\n"
        "      names[key] = 'sh-page-' + (rules.length + 1);\n"
        "      rules.push('@page ' + names[key] + '{size:' + w + 'px ' + h + 'px;margin:0;}');\n"
        "    }\n"
        "    pf.style.setProperty('page', names[key]);\n"
        "  });\n"
        "  const styleEl = document.getElementById('studl-page-sizes');\n"
        "  if (styleEl) styleEl.textContent = rules.join('');\n"
        "  const brokenImages = imgs.filter(img => !img.complete || img.naturalWidth === 0).length;\n"
        "  return { pageCount: pfs.length, brokenImages, rulesCount: rules.length };\n"
        "};\n"
        "</script>\n"
        "</body></html>\n"
    )
    routes["/index.html"] = (index_html.encode("utf-8"), "text/html; charset=utf-8")
    routes["/"] = routes["/index.html"]

    return AssembledDocument(
        routes=routes,
        page_count=page_count,
        recovered_pages=recovered_pages,
        gated_pages=gated_pages,
        embedded_images=embedded_images,
        failed_images=failed_images,
        loaded_fonts=loaded_fonts,
    )


class _AssetRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 5.0
    routes: dict[str, tuple[bytes, str]]

    def __init__(self, *args: Any, routes: dict[str, tuple[bytes, str]], **kwargs: Any) -> None:
        self.routes = routes
        super().__init__(*args, **kwargs)

    def _serve(self, *, send_body: bool) -> None:
        path = urlparse(self.path).path
        entry = self.routes.get(path)
        if entry is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body, content_type = entry
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._serve(send_body=True)

    def do_HEAD(self) -> None:
        self._serve(send_body=False)

    def log_message(self, format: str, *args: Any) -> None:
        return


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that suppresses benign client-disconnect socket errors."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        _, exc, _ = sys.exc_info()
        if isinstance(
            exc,
            (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError),
        ):
            return
        super().handle_error(request, client_address)


class LocalAssetServer:
    """Ephemeral ``127.0.0.1`` HTTP server serving in-memory document assets."""

    def __init__(self, routes: dict[str, tuple[bytes, str]]) -> None:
        self._routes = routes
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("LocalAssetServer is not started")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def __enter__(self) -> LocalAssetServer:
        handler = partial(_AssetRequestHandler, routes=self._routes)
        self._server = _QuietThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="studl-asset-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
            finally:
                self._server.server_close()
                self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
