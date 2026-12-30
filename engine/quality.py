# -*- coding: utf-8 -*-
"""
Deterministic quality rules for the Code Beneath engine (added 2026-11-30, approved by Bar).

1. Internal links both ways, the rule used on Aviah Hadbarot: every new article links, in its text, to 3 to 6
   pages (each address once, the category page among them), and the most related existing articles get a link
   back in their "Continue reading" list.
2. No invented results. The writer never runs code, so any program output, trace, benchmark figure or speedup
   in an article was made up (Google's November 2026 core update hit the site on 22.11, and the audit found
   exactly that). The gate finds them; the article is repaired once and quarantined if they remain.

Pure functions on strings and files: no API calls, so tests/test_quality.py runs anywhere.
"""
import html as _html
import pathlib
import re

LINKS_MIN, LINKS_MAX = 3, 6
BACKLINKS = 3            # existing articles that get a "Continue reading" link to the new one
RELATED_MAX_ITEMS = 8    # never grow a "Continue reading" list past this
DOMAIN = "https://codebeneath.com"

_STOP = set("""a an and are as at be by can do does for from how in into is it its of on or the to vs what when why
with without your you yours our we explained example examples practical practice guide understanding using use used
works work real step code runnable comparison matters actually changed after before beyond inside versus fear
""".split())


def _words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


# ---------------------------------------------------------------- pages on disk
def page_title(root, rel):
    """The page's own <h1> (or <title> without the site suffix); None if the file is missing."""
    f = pathlib.Path(root) / rel.lstrip("/")
    if f.is_dir():
        f = f / "index.html"
    if not f.is_file():
        return None
    src = f.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"<h1[^>]*>(.*?)</h1>", src, re.S) or re.search(r"<title>(.*?)</title>", src, re.S)
    if not m:
        return None
    t = _html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
    return re.sub(r"\s*\|\s*Code Beneath\s*$", "", t) or None


def site_articles(root, folders):
    """Every article page in the cluster folders, as (site path, title)."""
    out = []
    for folder in sorted(set(folders)):
        d = pathlib.Path(root) / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.html")):
            rel = f"/{folder}/{f.name}"
            t = page_title(root, rel)
            if t:
                out.append((rel, t))
    return out


def rank_related(topic_text, own_folder, articles, exclude=()):
    """Articles that share words with the topic, best first (same folder breaks ties)."""
    want = _words(topic_text)
    scored = []
    for rel, title in articles:
        if rel in exclude:
            continue
        slug = rel.rsplit("/", 1)[-1].replace(".html", "").replace("-", " ")
        s = len(want & (_words(title) | _words(slug)))
        if s:
            scored.append((s + (0.5 if rel.split("/")[1] == own_folder else 0), rel, title))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [(rel, title) for _, rel, title in scored]


# ---------------------------------------------------------------- links in the article text
_A = re.compile(r'<a\s([^>]*?)href="([^"]*)"([^>]*)>(.*?)</a>', re.S)


def _internal(href):
    if href.startswith(DOMAIN):
        href = href[len(DOMAIN):] or "/"
    return href.split("#")[0] if href.startswith("/") else None


def fix_links(inner, allowed, own_url, keep_first=None, max_links=LINKS_MAX):
    """Unlink (keep the words) internal links that are not on the allowed list, point at the page itself, repeat an
    address, or go past max_links (keep_first is kept even then). External links are left alone.
    Returns (inner, notes)."""
    allowed = set(allowed)
    seen, notes = [], []
    order = [_internal(m.group(2)) for m in _A.finditer(inner)]
    budget = max_links - (1 if keep_first and keep_first in order else 0)

    def sub(m):
        nonlocal budget
        href = _internal(m.group(2))
        if href is None:
            return m.group(0)
        why = None
        if href == own_url:
            why = "links to itself"
        elif href not in allowed:
            why = "not on the link list"
        elif href in seen:
            why = "repeats an address"
        elif href != keep_first and budget <= 0:
            why = f"more than {max_links} links"
        if why:
            notes.append(f"unlinked {href} ({why})")
            return m.group(4)
        seen.append(href)
        if href != keep_first:
            budget -= 1
        return m.group(0)

    return _A.sub(sub, inner), notes


def link_issues(inner, hub, min_links=LINKS_MIN):
    found = {h for h in (_internal(m.group(2)) for m in _A.finditer(inner)) if h}
    issues = []
    if len(found) < min_links:
        issues.append(f"only {len(found)} internal link(s) in the text: link {min_links} to {LINKS_MAX} pages from the link list, each address once")
    if hub not in found:
        issues.append(f"no link to the category page {hub} in the text")
    return issues


# ---------------------------------------------------------------- invented results
_NUM = r"\d[\d,]*(?:\.\d+)?"
PROSE_RULES = [
    ("a speedup ratio", re.compile(_NUM + r"\s?(?:x|×|times)\s+(?:faster|slower|more|fewer|less|higher|lower|better|worse|quicker)\b", re.I)),
    ("a percentage gain or loss", re.compile(_NUM + r"\s?%\s+(?:faster|slower|less|more|fewer|lower|higher|reduction|improvement|increase|decrease|drop)\b"
                                             r"|(?:reduc|improv|cut|drop|increas|sav|lower|rais)\w*\s+(?:\w+\s+){0,5}by\s+(?:about\s+|roughly\s+|around\s+)?" + _NUM + r"\s?%", re.I)),
    ("a per-operation cost", re.compile(_NUM + r"\s?(?:ns|µs|μs|us|ms)\s?(?:/|per\s)\s?(?:call|op|operation|request|round trip|iteration|message)\b", re.I)),
    ("a claim of a run we never did", re.compile(r"\b(?:on my (?:machine|laptop|box)|in (?:our|my) (?:tests?|benchmarks?|runs?|measurements?)|we (?:measured|benchmarked)|i (?:measured|benchmarked)|benchmark results|our results show)\b", re.I)),
]
# a timing or a throughput counts as measured only in a sentence that also reports a result; a hypothetical
# ("a service handling 10,000 requests per second", "say, 50 ms RTT") passes
_TIMING = re.compile(r"\b" + _NUM + r"\s?(?:ns|µs|μs|us|ms)(?:/op)?\b")
_THROUGHPUT = re.compile(r"\b" + _NUM + r"\s?k?\s?(?:requests|reqs?|ops|operations|messages|msgs|packets|round trips|connections|transactions|queries)"
                         r"\s?(?:/|per\s)\s?(?:s|sec|second)\b", re.I)
_MEASURE = re.compile(r"\b(?:took|takes|measured|benchmark\w*|averag\w*|faster|slower|overhead|p50|p95|p99|achiev\w*|served|reached|peaked)\b", re.I)
# the end of the text right before a code block, when it announces output
OUTPUT_LEAD = re.compile(r"(?:expected|sample|example|typical|actual)\s+output|(?:^|[.:!?]\s*)(?:the\s+|its\s+)?output\s*:\s*$|you(?:'ll| will| should)\s+see\b[^.]*:\s*$"
                         r"|\b(?:prints|produces|outputs|shows)\s*(?:something like|like this|the following)?\s*:\s*$|output\s+(?:looks|will look)\s+like", re.I)
OUTPUT_LANG = re.compile(r'<pre><code class="language-(?:text|plaintext|plain|output|console|log|none|txt)"', re.I)
OUTPUT_LINES = [
    ("strace output", re.compile(r"^\s*(?:\[pid\s+\d+\]\s+)?[a-z_0-9]+\(.*\)\s+=\s+(?:-1 E[A-Z]+|-?\d+|0x[0-9a-f]+|\?)", re.M)),
    ("Go benchmark results", re.compile(r"^\s*Benchmark\S*\s+\d+\s+" + _NUM + r"\s+ns/op", re.M)),
    ("time command output", re.compile(r"^\s*(?:real|user|sys)\s+\d+m" + _NUM + "s", re.M)),
    ("log lines with dates", re.compile(r"^\s*\[?20(?!06)\d\d[-/]\d\d[-/]\d\d[ T]\d\d:\d\d", re.M)),
    ("ping or wrk results", re.compile(r"\b(?:time=" + _NUM + r"\s?ms|Requests/sec:\s+" + _NUM + r"|Latency\s+" + _NUM + r"(?:ms|us))")),
]


def _text(fragment):
    """Plain text, one line per paragraph, heading, list item or table cell (so sentences never run across them)."""
    fragment = re.sub(r"</(?:p|h[1-6]|li|td|th|tr|div|section|table)>|<br\s*/?>", "\n", fragment, flags=re.I)
    return _html.unescape(re.sub(r"<[^>]+>", " ", fragment))


def prose_claims(text):
    """Measured-looking claims in plain prose (an article without its code blocks, or a meta description)."""
    hits = []
    text = re.sub(r"[ \t\r\f\v]+", " ", text)  # keep the line breaks: _text puts one after every paragraph, cell and heading
    for name, rx in PROSE_RULES:
        m = rx.search(text)
        if m:
            hits.append(f"{name} (\"{text[max(0, m.start() - 40):m.end() + 20].strip()}\")")
    for name, rx in (("a measured timing", _TIMING), ("a measured throughput", _THROUGHPUT)):
        for sentence in re.split(r"(?<=[.!?:])\s+(?=[A-Z])|\s*\n\s*", text):
            if rx.search(sentence) and _MEASURE.search(sentence):
                hits.append(f"{name} (\"{sentence.strip()[:140]}\")")
                break
    return hits


def output_blocks(inner):
    """The <pre> blocks that show results nobody ran: [(match, why)]."""
    found = []
    for m in re.finditer(r"<pre\b.*?</pre>", inner, re.S):
        lead = re.sub(r"\s+", " ", _text(inner[max(0, m.start() - 300):m.start()])).strip()[-160:]
        body = _html.unescape(re.sub(r"<[^>]+>", "", m.group(0)))
        why = []
        if OUTPUT_LANG.match(m.group(0)):
            why.append("an output block")
        if OUTPUT_LEAD.search(lead):
            why.append("introduced as output")
        why += [name for name, rx in OUTPUT_LINES if rx.search(body)]
        if why:
            found.append((m, why))
    return found


# The paragraph right before a removed block, when all it does is announce the output ("Run it and you should see:"),
# goes with it: it would otherwise hang in the air. A paragraph that says more stays.
_LAST_P = re.compile(r"<p\b[^>]*>(?P<text>(?:(?!</p>).)*)</p>\s*$", re.I | re.S)


def _intro_of(before):
    m = _LAST_P.search(before)
    if not m:
        return None
    text = re.sub(r"\s+", " ", _text(m.group("text"))).strip()
    return m if OUTPUT_LEAD.search(text) and len(text) <= 160 else None


def strip_output_blocks(inner):
    """Remove every block that shows results nobody ran (2026-12-29: 12 of 18 engine drafts this month carried one, and
    the QA then quarantined 7 of them; the writer was asked to fix what a regex can cut). Returns (html, [what was cut])."""
    cut = []
    for m, why in reversed(output_blocks(inner)):
        before = inner[:m.start()]
        intro = _intro_of(before)
        start = intro.start() if intro else m.start()
        first = _html.unescape(re.sub(r"<[^>]+>", "", m.group(0))).strip().splitlines()[0][:70]
        cut.append(f"removed a block that showed results nobody ran ({', '.join(why)}), starting \"{first}\""
                   + (" and the sentence introducing it" if intro else ""))
        inner = inner[:start].rstrip() + "\n" + inner[m.end():].lstrip()
    return inner, list(reversed(cut))


def invented_output_issues(inner):
    """Program output, traces or measurements that the writer could not have produced, since it never runs code."""
    issues = []
    for m, why in output_blocks(inner):
        body = _html.unescape(re.sub(r"<[^>]+>", "", m.group(0)))
        first = body.strip().splitlines()[0][:70] if body.strip() else ""
        issues.append(f"code block that shows results nobody ran ({', '.join(why)}), starting \"{first}\": remove it, "
                      f"or replace it with the command to run and, in words, what to look for")
    prose = _text(re.sub(r"<pre\b.*?</pre>|<code\b.*?</code>", " ", inner, flags=re.S))
    for hit in prose_claims(prose):
        issues.append(f"states {hit}: the writer cannot measure, so remove the number or tell the reader how to measure it")
    return issues


# ---------------------------------------------------------------- links back from existing articles
def add_backlinks(root, new_url, new_title, related, k=BACKLINKS):
    """Put the new article into the "Continue reading" list of the first k related articles that have one.
    Idempotent. Returns the site paths that changed."""
    changed = []
    li = f'<li><a href="{new_url}">{_html.escape(new_title, quote=False)}</a></li>'
    for rel, _ in related:
        if len(changed) >= k:
            break
        if rel == new_url:
            continue
        f = pathlib.Path(root) / rel.lstrip("/")
        if not f.is_file():
            continue
        src = f.read_text(encoding="utf-8")
        s = src.find('<section class="cb-related"')
        if s == -1:
            continue
        e = src.find("</section>", s)
        u = src.find("</ul>", s)
        if e == -1 or u == -1 or u > e:
            continue
        sec = src[s:e]
        if f'href="{new_url}"' in sec or sec.count("<li>") >= RELATED_MAX_ITEMS:
            continue
        f.write_text(src[:u] + li + src[u:], encoding="utf-8")
        changed.append(rel)
    return changed
