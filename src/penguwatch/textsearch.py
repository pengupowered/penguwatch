"""Forgiving text matching: one normal form for titles and queries.

`normalize` ignores case, accents and punctuation and folds Japanese long vowels, so "Shogun", "Shougun",
"Shoogun" and "Shōgun" all become "shogun". It is applied to both sides of a search. `build_search_text`
makes the stored haystack of a title: every searchable field normalized, plus a copy with the spaces removed
so that "rezero" finds "Re:Zero", plus the initials of its names ("snl" finds "Saturday Night Live").
"""

import html
import re
import unicodedata
from typing import Iterable, List, Optional, Tuple

# Letters Unicode does not decompose into a base letter plus a mark.
_EXTRA = {"ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
_NOT_ALNUM = re.compile(r"[\W_]+")
# Long vowels as romanised in different systems: ou/oo/ō -> o, uu/ū -> u, aa/ā -> a, ii/ī -> i, ee/ē -> e.
# "oh" is deliberately left alone (John).
_LONG_VOWELS = ((re.compile(r"o[ou]+"), "o"), (re.compile(r"u{2,}"), "u"), (re.compile(r"a{2,}"), "a"),
                (re.compile(r"i{2,}"), "i"), (re.compile(r"e{2,}"), "e"))
FIELD_SEPARATOR = "\n"
COPY_SEPARATOR = "\n\n"
MAX_ALT_TITLES = 20


def _strip_marks(text: str) -> str:
    """Drops the accents of Latin letters; other scripts (kana with dakuten, ...) keep their marks."""
    out: List[str] = []
    for ch in text:
        if ch.isascii():
            out.append(ch)
            continue
        decomposed = unicodedata.normalize("NFKD", ch)
        if decomposed[0].isascii() or "LATIN" in unicodedata.name(decomposed[0], ""):
            out.append("".join(c for c in decomposed if not unicodedata.combining(c)))
        else:
            out.append(unicodedata.normalize("NFKC", ch))
    return "".join(out)


def normalize(text: Optional[str]) -> str:
    """Lower-case, accent-free, punctuation-free, long-vowel-folded form of `text` (words joined by one space)."""
    if not text:
        return ""
    folded = "".join(_EXTRA.get(c, c) for c in _strip_marks(text).casefold())
    folded = _NOT_ALNUM.sub(" ", folded)
    for pattern, repl in _LONG_VOWELS:
        folded = pattern.sub(repl, folded)
    return folded.strip()


def compact(text: Optional[str]) -> str:
    """`normalize` with the spaces removed ("Re:Zero" -> "rezero")."""
    return normalize(text).replace(" ", "")


MIN_INITIALS = 2
# Brackets of the stored initials: a plain query (letters and digits only) can never match inside them, because the
# letters are separated by \x01, so "sn" does not find the initials "snl"; only `initials_token` does.
_INITIALS_OPEN, _INITIALS_GAP = "\x02", "\x01"


def initials(text: Optional[str]) -> str:
    """The first character of each word of `text` after `normalize`: "Saturday Night Live" -> "snl", "How I Met Your
    Mother" -> "himym", "2 Broke Girls" -> "2bg", "Law & Order" -> "lo" ("&" is punctuation, so it is no word).
    Digits count like letters and a number is one word ("SNL50" is one word, "s"). Articles count too ("The Office"
    -> "to"; people type "tbbt" for The Big Bang Theory). A name of one word has no initials worth matching: ""."""
    letters = "".join(w[0] for w in normalize(text).split())
    return letters if len(letters) >= MIN_INITIALS else ""


def initials_token(letters: str) -> str:
    """How initials sit inside the stored search text; the query side of `search_clause` builds the same string."""
    return _INITIALS_OPEN + _INITIALS_GAP.join(letters) + _INITIALS_OPEN


def build_search_text(title: Optional[str], en_title: Optional[str], alt_titles: Iterable[str],
                      network: Optional[str], genres: Iterable[str]) -> str:
    """The haystack stored with a title: normalized fields (one per line), a blank line, then the same fields
    with their spaces removed. A query matches inside one field, never across two."""
    names = (title, en_title, *alt_titles)
    fields = [normalize(f) for f in (*names, network, *genres)]
    fields = [f for f in fields if f]
    # a third part holds the initials of every name (see `initials_token`), found by equality only
    tokens = dict.fromkeys(initials_token(i) for i in map(initials, names) if i)
    return (FIELD_SEPARATOR.join(fields) + COPY_SEPARATOR + FIELD_SEPARATOR.join(f.replace(" ", "") for f in fields)
            + COPY_SEPARATOR + FIELD_SEPARATOR.join(tokens))


def clean_en_title(title: Optional[str], en_title: Optional[str]) -> Optional[str]:
    """The English title to store: None when absent or when it is the title under another spelling. HTML
    entities catalogues sometimes leave in ("World&#039;s") are decoded."""
    en_title = html.unescape(en_title or "").strip()
    if not en_title or normalize(en_title) == normalize(title):
        return None
    return en_title


def clean_alt_titles(raw: object) -> List[str]:
    """Names from a catalogue's `alt_titles` list ([{"name": ..., "lang": 1, "type": "official"}] or plain strings),
    de-duplicated in order, at most MAX_ALT_TITLES."""
    names: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        name = item.get("name") if isinstance(item, dict) else item
        name = html.unescape(name).strip() if isinstance(name, str) else ""
        if name and name not in names:
            names.append(name)
    return names[:MAX_ALT_TITLES]


def strip_accents(text: str) -> str:
    """`text` with Latin accents and special letters replaced by plain ones, case and punctuation kept
    ("Shōgun" -> "Shogun"); for services that only know the plain spelling."""
    plain = _strip_marks(text)
    return "".join(
        (_EXTRA[c.lower()].capitalize() if c.isupper() else _EXTRA[c]) if c.lower() in _EXTRA else c for c in plain
    )


def title_names(title: object) -> List[str]:
    """Every name a catalogue title (drivers.base.Title or anything with those attributes) goes by: the title, the
    English title and the alternative names it carries."""
    names = [getattr(title, "title", None), getattr(title, "en_title", None)]
    return [n for n in [*names, *clean_alt_titles(getattr(title, "alt_titles", None))] if isinstance(n, str) and n]


def votes_of(item: object) -> int:
    """How popular a catalogue result is: the most votes any of its ratings carries (0 when none says)."""
    ratings = getattr(item, "ratings", None)
    if not isinstance(ratings, dict):
        ratings = item.get("ratings") if isinstance(item, dict) else None
    best = 0
    for reading in (ratings or {}).values():
        votes = reading.get("votes") if isinstance(reading, dict) else getattr(reading, "votes", None)
        if isinstance(votes, (int, float)) and votes > best:
            best = int(votes)
    return best


def rank_matches(query: str, items: Iterable, names=title_names, year=lambda item: getattr(item, "year", None),
                 in_library=lambda item: False, popularity=votes_of) -> list:
    """`items` (catalogue results) with the best matches for `query` first; the one place that orders search results,
    for every catalogue driver and for the answer of the search route.

    Four groups, compared with `normalize` (case, accents, punctuation) and `compact` (spaces) on every name:
    1. a name equals the query ("Saturday Night Live"); within it the earliest year first, since the original of a
       title usually predates its remakes and foreign versions, and a missing year last;
    2. a name has the query as its initials ("snl" for "Saturday Night Live"; only queries of 2+ characters); within
       it the titles `in_library` first, then the most `popularity` (votes), then the catalogue's order;
    3. a name starts with the query ("Saturday Night Live: Weekend Update");
    4. the rest, which is the catalogue's own order.
    The sort is stable, so ties keep the order they came in (the function can be applied again without a change)."""
    wanted, wanted_compact = normalize(query), compact(query)
    if not wanted:
        return list(items)
    initials_wanted = wanted_compact if len(wanted_compact) >= MIN_INITIALS else None

    def key(item: object) -> Tuple[int, int, int]:
        all_names = names(item)
        seen = [(normalize(n), compact(n)) for n in all_names]
        if any(n == wanted or c == wanted_compact for n, c in seen):
            y = year(item)
            return 0, y if isinstance(y, int) and y > 0 else 10**6, 0
        if initials_wanted and any(initials(n) == initials_wanted for n in all_names):
            return 1, 0 if in_library(item) else 1, -popularity(item)
        if any(n.startswith(wanted) or c.startswith(wanted_compact) for n, c in seen):
            return 2, 0, 0
        return 3, 0, 0

    return sorted(items, key=key)
