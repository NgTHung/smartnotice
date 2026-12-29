"""Configure public university listings and find article links on them."""

import unicodedata
from dataclasses import dataclass
from datetime import date
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, SoupStrainer, Tag

from .articles import FILE_PATH, displayed_date, title_reason
from .web import CollectionPolicyError, WebCollector, is_robots, normalize_url

# Facebook, Google, Instagram, Mailchimp, Microsoft and Zalo add these to shared links.
_TRACKING = {"fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "msclkid", "zarsrc"}


@dataclass(frozen=True)
class Source:
    """Hold the selectors for one university listing and its articles.

    Set date_selector to None when articles show no publication date. entry_selector
    then names the listing entry whose date belongs to the link inside it. Listings
    without a usable next link give a page_url template containing {page}.
    """

    institution: str
    listing_url: str
    link_selector: str
    body_selector: str
    title_selector: str
    date_selector: str | None
    entry_selector: str | None = None
    next_selector: str | None = None
    page_url: str | None = None


@dataclass(frozen=True)
class ArticleLink:
    """Describe one listed article and its title sampling decision."""

    url: str
    title: str
    reason: str
    listed_date: date | None = None


SOURCES = {
    "hcmus-student": Source(
        institution="HCMUS",
        listing_url="https://hcmus.edu.vn/thong-tin-danh-cho-nguoi-hoc/",
        link_selector=".vc_gitem-post-data-source-post_title a[href]",
        body_selector="article .entry-content",
        title_selector="article .entry-title",
        date_selector="article .published",
    ),
    "uit-student": Source(
        institution="UIT",
        listing_url="https://ctsv.uit.edu.vn/loai-bai-viet/thong-bao-0",
        link_selector='#content a[href*="/bai-viet/"], #content a[href*="/content/"]',
        body_selector=".field-name-body",
        title_selector="h1#page-title",
        date_selector="article .submitted",
        next_selector=".pager-next a[href]",
    ),
    "ueh-training": Source(
        institution="UEH",
        listing_url="https://daotao.ueh.edu.vn/category/tin-tuc/",
        link_selector=".jet-listing-grid__item h2 a[href]",
        body_selector=".elementor-widget-theme-post-content",
        title_selector=".elementor-element-5906742 h2",
        date_selector=None,
        entry_selector=".jet-listing-grid__item",
        # The site renders its paging buttons in JavaScript.
        page_url="https://daotao.ueh.edu.vn/category/tin-tuc/page/{page}/",
    ),
    "ueh-student": Source(
        institution="UEH",
        listing_url="https://dsa.ueh.edu.vn/hoc-bong/",
        link_selector="#content h3 a[href]",
        body_selector="article .bs-desc",
        title_selector="h1.page-title",
        date_selector=".bs-date span",
        next_selector="a.next.page-numbers[href]",
    ),
}


def _is_tracking(parameter: str) -> bool:
    name = parameter.partition("=")[0].casefold()
    return name in _TRACKING or name.startswith("utm_")


def page_url(url: str, source: Source) -> str | None:
    """Return the normalized address of a page on the source's site.

    Remove the fragment and the tracking parameters that shared links carry, and
    normalize the default port, the percent-encoding and dot segments. Keep the rest of
    the query, which can identify an article. Return None for the listing itself, the
    robots rules, another origin, embedded credentials, a malformed address or a file.
    """
    origin = WebCollector.origin(source.listing_url)
    try:
        target = urlsplit(normalize_url(urldefrag(url.strip())[0]))
        if WebCollector.origin(target.geturl()) != origin or FILE_PATH.search(target.path):
            return None
        if is_robots(target.geturl()):
            return None
    except ValueError:
        return None
    query = "&".join(item for item in target.query.split("&") if not _is_tracking(item))
    page = urlunsplit((*urlsplit(origin)[:2], target.path or "/", query, ""))
    return page if page != source.listing_url else None


def canonical_url(raw: bytes, url: str, source: Source) -> str | None:
    """Return the page_url of a fetched page, with the trailing slash its site prefers.

    A site can serve one page with and without the slash. Follow the canonical link of
    the page for this difference only: a wrong link must not join different notices.
    """
    page = page_url(url, source)
    if page is None:
        return None
    head = BeautifulSoup(raw, "html.parser", parse_only=SoupStrainer("link"))
    for link in head.select('link[rel~="canonical" i][href]'):
        try:
            named = page_url(urljoin(url, link["href"].strip()), source)
        except ValueError:
            continue
        if named and _without_slash(named) == _without_slash(page):
            return named
    return page


def _without_slash(page: str) -> str:
    parts = urlsplit(page)
    return urlunsplit(parts._replace(path=parts.path.rstrip("/")))


def _listed_date(anchor: Tag, selector: str | None) -> date | None:
    entry = anchor.css.closest(selector) if selector else None
    if entry is None:
        return None
    # Read whole text nodes so a date inside the title is not mistaken for this one.
    found = {displayed_date(text) for text in entry.stripped_strings} - {None}
    return found.pop() if len(found) == 1 else None


def discover_links(raw: bytes, url: str, source: Source) -> list[ArticleLink]:
    """Return unique article links in page order from a listing fetched at url.

    Remove fragments, normalize default ports and keep queries, which can identify
    an article. Ignore links that are off-origin, malformed, untitled or point to
    files. Raise ValueError when nothing remains, so that a changed layout cannot
    look like a listing without news.
    """
    soup = BeautifulSoup(raw, "html.parser")
    found: dict[str, ArticleLink] = {}
    for anchor in soup.select(source.link_selector):
        try:
            link = page_url(urljoin(url, anchor["href"].strip()), source)
        except ValueError:
            continue
        title = unicodedata.normalize("NFC", anchor.get_text(" ", strip=True))
        if link is None or not title or link in found or link == url:
            continue
        found[link] = ArticleLink(
            link, title, title_reason(title), _listed_date(anchor, source.entry_selector)
        )
    if not found:
        raise ValueError("No article links found; inspect the configured listing selector")
    return list(found.values())


def next_listing(raw: bytes, url: str, source: Source, page: int) -> str | None:
    """Return the listing page after page number page, or None if none is linked.

    A page_url template always yields a URL, so callers must bound the page count.
    Raise CollectionPolicyError when the link leaves the source origin.
    """
    if source.page_url:
        return source.page_url.format(page=page + 1)
    soup = BeautifulSoup(raw, "html.parser")
    node = soup.select_one(source.next_selector) if source.next_selector else None
    if node is None:
        return None
    try:
        target = urldefrag(urljoin(url, node["href"].strip()))[0]
        origin = WebCollector.origin(target)
    except ValueError as exc:
        raise CollectionPolicyError("Next listing link is not a permitted URL") from exc
    if origin != WebCollector.origin(source.listing_url):
        raise CollectionPolicyError("Next listing link leaves the configured source origin")
    return target if target != url else None
