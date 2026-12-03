"""URL normalisation, hashing and text clean-up (F2)."""
from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref",
    "ref_src", "ref_url", "source", "cmpid", "ncid", "sr_share", "spm", "_hsenc",
    "_hsmi", "mkt_tok", "yclid", "guccounter", "guce_referrer", "guce_referrer_sig",
    "oc", "ved", "usg", "si", "trk", "trkCampaign", "utm", "smid", "taid",
}

_WS = re.compile(r"\s+")
_TAGS = re.compile(r"<[^>]+>")


def normalize_url(url: str) -> str:
    """Lower-case host, drop www, fragments, tracking params and trailing slash."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    scheme = "https" if parts.scheme in ("http", "https", "") else parts.scheme
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.endswith(":443") or host.endswith(":80"):
        host = host.rsplit(":", 1)[0]
    if host == "arxiv.org":
        # abs/2401.00001v2 and pdf/2401.00001 are the same paper.
        path = re.sub(r"^/(abs|pdf)/([^/]+?)(v\d+)?(\.pdf)?$", r"/abs/\2", parts.path)
    else:
        path = parts.path
    path = re.sub(r"/+", "/", path)
    if len(path) > 1:
        path = path.rstrip("/")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k not in TRACKING_PARAMS
    ]
    query.sort()
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def url_hash(url: str) -> str:
    return hashlib.sha256(normalize_url(url).encode()).hexdigest()[:24]


def clean_text(text: str | None, limit: int | None = None) -> str:
    text = html.unescape(_TAGS.sub(" ", text or ""))
    text = _WS.sub(" ", text).strip()
    if limit and len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0] + "…"
    return text


def to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by",
    "at", "from", "is", "are", "its", "it", "as", "new", "now", "how", "why",
    "what", "this", "that", "be", "into", "after", "over", "says", "say", "via",
}


def title_tokens(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9.\-+]*", title.lower())
    return {w.strip(".-") for w in words if w not in _STOP and len(w) > 1}
