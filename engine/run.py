# -*- coding: utf-8 -*-
"""
CLI for the Code Beneath article engine. LOCAL only, nothing deploys.

  python run.py --count 2          generate+publish the next 2 queued topics
  python run.py --count 1 --dry    generate+QA only, do NOT publish (preview cost)
  python run.py --list             show the queue

Since 2026-12-02 nothing is published straight from here (Bar: everything automatic, "ה-AI יבדוק ויתקן הכל"). The lab
workflow (GitHub Actions, autoflowr/codebeneath-lab article.yml) drives these over SSH:
  python run.py --count 1 --draft             write + QA a draft into _drafts/<slug>.json, publish nothing
  python run.py --export <slug>               a published article as a draft, to run its code and rebuild it
  python run.py --publish-draft <slug> --html <file> [--meta-file <file>]
                                              publish the lab-verified body (new) or replace the page (existing)
  python run.py --reject-draft <slug> --reason-file <file>
                                              the lab could not verify it: quarantine, publish nothing
"""
import argparse, io, os, re, sys, json, shutil, datetime, pathlib
if __name__ == "__main__":   # as a script (cron, the lab): UTF-8 output; imported by the tests: leave pytest's stream alone
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
import engine as E
import quality as Q

DRAFTS = E.AUTO / "_drafts"
INNER_RE = re.compile(r'<div class="entry-content[^"]*"[^>]*>\n?(.*?)\n?</div>\s*<section class="cb-related"', re.S)

# Autonomous queue: keep it full forever with zero human input.
MAX_TRIES = 2         # drafts of one topic before it waits for Bar in needs_review (2026-12-29)
MIN_QUEUED = 8        # when queued drops below this, brainstorm more
TARGET_QUEUED = 24    # top the queue back up to this (~2 months runway at 3/week)
MAX_TOPICS = 400      # hard safety cap on the plan size (runaway guard)

def load_plan():
    return json.loads(E.PLAN.read_text(encoding="utf-8"))
def save_plan(plan):
    E.PLAN.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

def attach_folders(plan):
    for t in plan["topics"]:
        t["_folder"] = plan["clusters"].get(t["cluster"], {}).get("folder", "articles")

def cmd_list(plan):
    for t in plan["topics"]:
        print(f'  [{t["status"]:<9}] p{t.get("priority","-")} {t["cluster"]:<10} {t["title"]}')

def process_one(topic, plan):
    slug = topic["slug"]
    total = 0.0
    print(f'\n=== {topic["title"]}  ({slug}) ===')
    links, related = E.link_targets(topic, plan)       # category page + related articles (links both ways, 2026-11-30)
    inner, meta, u = E.generate(topic, plan, links); total += E.cost(u)
    topic["meta_description"] = E.strip_dashes(meta).strip()[:180]
    if not (140 <= len(topic["meta_description"]) <= 165) or Q.prose_claims(topic["meta_description"]):   # fix once
        m2, u = E.regen_meta(topic, inner); total += E.cost(u)
        m2 = E.strip_dashes(m2).strip()
        if 130 <= len(m2) <= 170 and not Q.prose_claims(m2):
            topic["meta_description"] = m2[:165]
        print(f'   meta fixed -> {len(topic["meta_description"])} chars')
    inner = E.strip_dashes(inner)                      # deterministic dash guard
    inner, gate, notes = E.gate(topic, inner, links)   # deterministic: links fixed, invented results found
    verdict, u = E.qa(topic, inner); total += E.cost(u)
    print(f'   QA: {verdict.get("verdict")} | issues: {verdict.get("issues")}')
    print(f'   gate: {gate or "clean"}' + (f' | {notes}' if notes else ''))
    if verdict.get("verdict") != "PASS" or E.has_dash(inner) or gate:
        print('   -> repairing once...')
        issues = verdict.get("issues", []) + gate + (["remove em/en dashes"] if E.has_dash(inner) else [])
        inner, u = E.repair(topic, inner, issues, links)
        total += E.cost(u)
        inner = E.strip_dashes(inner)
        inner, gate, notes2 = E.gate(topic, inner, links); notes += notes2
        verdict, u = E.qa(topic, inner); total += E.cost(u)
        print(f'   QA(2): {verdict.get("verdict")} | issues: {verdict.get("issues")}')
        print(f'   gate(2): {gate or "clean"}' + (f' | {notes2}' if notes2 else ''))
    passed = verdict.get("verdict") == "PASS" and not E.has_dash(inner) and not gate
    if gate:   # the Telegram alert lists verdict.issues: make the gate's reasons part of them
        verdict = {**verdict, "issues": list(verdict.get("issues") or []) + gate}
    rec = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "slug": slug,
           "passed": passed, "cost_usd": round(total, 4), "verdict": verdict, "gate": gate, "link_notes": notes}
    if passed and ARGS.draft:
        save_draft(topic, inner, links, related, existing=False)
        topic["status"] = "draft"
        rec["draft"] = True
        print(f'   DRAFT -> _drafts/{slug}.json  (cost ${total:.4f}); the lab runs its code before anything is published')
        print(f'DRAFT_SLUG={slug}')
    elif passed and not ARGS.dry:
        out, back = E.publish(topic, inner, plan, related)
        topic["status"] = "published"
        rec["file"] = str(out)
        rec["backlinks"] = back
        print(f'   PUBLISHED -> {out}  (cost ${total:.4f})')
        print(f'   linked back from: {back or "none"}')
        # distribution layer: cross-post to dev.to with canonical back to us (best-effort)
        try:
            import distribute as D
            d = D.cross_post(topic["title"], E._url_for(topic), inner,
                             topic.get("meta_description", ""), topic["cluster"], live=True)
            print("   dev.to:", d.get("url") if d.get("ok") else "skip (" + str(d.get("error")) + ")")
            rec["devto"] = d.get("url") if d.get("ok") else d.get("error")
        except Exception as e:
            print("   dev.to error:", e)
    elif passed and ARGS.dry:
        print(f'   DRY RUN: would publish  (cost ${total:.4f})')
    else:
        E.quarantine(topic, inner, verdict)
        # one more try on a later run, with a fresh draft (2026-12-29: 13 topics sat in needs_review for good while 12
        # waited in the queue; a second draft of the same topic usually passes once the output blocks are cut above)
        tries = int(topic.get("tries") or 0) + 1
        topic["tries"] = tries
        topic["status"] = "queued" if tries < MAX_TRIES else "needs_review"
        topic["priority"] = int(topic.get("priority") or 50) + 10   # behind the topics not yet tried
        rec["tries"] = tries
        print(f'   QUARANTINED -> _needs-review/{slug}.html  (cost ${total:.4f}); '
              + (f"try {tries} of {MAX_TRIES}, queued again" if tries < MAX_TRIES else "no more tries"))
    E.log(rec)
    return total, (passed and not ARGS.dry)


# ---------------------------------------------------------------- drafts for the lab (2026-12-02)
def save_draft(topic, inner, links, related, existing):
    DRAFTS.mkdir(parents=True, exist_ok=True)
    rec = {"slug": topic["slug"], "existing": existing, "url": E._url_for(topic), "rel_url": E._rel_url(topic),
           "title": topic["title"], "target_keyword": topic.get("target_keyword", ""),
           "meta_description": topic.get("meta_description", ""), "cluster": topic["cluster"],
           "links": [list(x) for x in links], "related": [list(x) for x in related], "inner": inner,
           "ts": datetime.datetime.now().isoformat(timespec="seconds")}
    out = DRAFTS / f'{topic["slug"]}.json'
    out.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def _topic(plan, slug):
    for t in plan["topics"]:
        if t["slug"] == slug:
            return t
    raise SystemExit(f"no topic {slug!r} in content-plan.json")


def cmd_export(plan, slug):
    """A published article as a lab draft: its live body, its link list, its related articles."""
    attach_folders(plan)
    topic = _topic(plan, slug)
    page = (E.ROOT / E._rel_url(topic).lstrip("/")).read_text(encoding="utf-8")
    m = INNER_RE.search(page)
    if not m:
        raise SystemExit(f"cannot find the article body in {E._rel_url(topic)}")
    meta = re.search(r'<meta name="description" content="([^"]*)"', page)
    if meta:
        topic["meta_description"] = meta.group(1)
    links, related = E.link_targets(topic, plan)
    print(f"EXPORTED={save_draft(topic, m.group(1), links, related, existing=True)}")


def _sitemap_lastmod(url):
    sm = E.ROOT / "sitemap.xml"
    x = sm.read_text(encoding="utf-8")
    today = datetime.date.today().isoformat()
    y = re.sub(r"(<loc>" + re.escape(url) + r"</loc>\s*<lastmod>)[0-9-]+(</lastmod>)", r"\g<1>" + today + r"\g<2>", x)
    if y != x:
        sm.write_text(y, encoding="utf-8")


def llms_add(url, title, meta):
    """A lab-verified article joins llms.txt "Measured articles" (the list AI engines read), once."""
    f = E.ROOT / "llms.txt"
    if not f.exists():
        return False
    x = f.read_text(encoding="utf-8")
    if f"({url})" in x or "\n\n## Author" not in x:
        return False
    line = f"- [{title}]({url}): {meta.strip().rstrip('.')}."
    f.write_text(x.replace("\n\n## Author", "\n" + line + "\n\n## Author", 1), encoding="utf-8")
    return True


def _devto_url(slug):
    url = None
    if E.MANIFEST.exists():
        for line in E.MANIFEST.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("slug") == slug and str(rec.get("devto", "")).startswith("https://dev.to/"):
                url = rec["devto"]
    return url


def cmd_publish_draft(plan, slug, html_file, meta_file):
    """Publish the body the lab verified. New article: the full publish (page, lists, sitemap, links back, dev.to).
    Existing article: the page is rebuilt around the verified body, sitemap lastmod moves, its dev.to copy follows."""
    attach_folders(plan)
    topic = _topic(plan, slug)
    draft = json.loads((DRAFTS / f"{slug}.json").read_text(encoding="utf-8"))
    inner = pathlib.Path(html_file).read_text(encoding="utf-8")
    topic["meta_description"] = draft.get("meta_description") or topic.get("meta_description", "")
    if E.has_dash(inner):
        raise SystemExit("the verified body has an em or en dash: not publishing")
    if meta_file:
        meta = pathlib.Path(meta_file).read_text(encoding="utf-8").strip()
        if meta and not E.has_dash(meta):
            topic["meta_description"] = meta
    import backup as B
    B.make()                                         # Boris's rule: an old backup before touching the site
    rec = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), "slug": slug, "event": "lab-verified",
           "existing": draft["existing"], "passed": True}
    import distribute as D
    if draft["existing"]:
        out = E.ROOT / E._rel_url(topic).lstrip("/")
        out.write_text(E.compose(topic, inner, plan), encoding="utf-8")
        _sitemap_lastmod(E._url_for(topic))
        rec["file"] = str(out)
        dv = _devto_url(slug)
        if dv:
            r = D.update_post(dv, E._url_for(topic), inner, topic.get("meta_description", ""))
            rec["devto"] = dv if r.get("ok") else r.get("error")
            print("   dev.to updated:", dv if r.get("ok") else r)
        print(f"   REPUBLISHED -> {out}")
    else:
        out, back = E.publish(topic, inner, plan, [tuple(x) for x in draft.get("related", [])])
        rec["file"], rec["backlinks"] = str(out), back
        print(f"   PUBLISHED -> {out}\n   linked back from: {back or 'none'}")
        d = D.cross_post(topic["title"], E._url_for(topic), inner, topic.get("meta_description", ""), topic["cluster"], live=True)
        rec["devto"] = d.get("url") if d.get("ok") else d.get("error")
        print("   dev.to:", rec["devto"])
    topic["status"] = "published"
    url = E._url_for(topic)                         # before the runtime folders are stripped
    rec["llms"] = llms_add(url, topic["title"], topic.get("meta_description", ""))
    for t in plan["topics"]:
        t.pop("_folder", None)
    save_plan(plan)
    E.log(rec)
    done = DRAFTS / "done"
    done.mkdir(exist_ok=True)
    shutil.move(str(DRAFTS / f"{slug}.json"), str(done / f"{slug}-{datetime.date.today().isoformat()}.json"))
    print(f"PUBLISHED_URL={url}")


def cmd_reject_draft(plan, slug, reason_file):
    """The lab could not make the code run or prove the article: nothing is published."""
    attach_folders(plan)
    topic = _topic(plan, slug)
    draft = json.loads((DRAFTS / f"{slug}.json").read_text(encoding="utf-8"))
    reasons = pathlib.Path(reason_file).read_text(encoding="utf-8").strip().splitlines()
    E.quarantine(topic, draft["inner"], {"verdict": "LAB-FAIL", "issues": reasons})
    if not draft["existing"]:
        topic["status"] = "needs_review"
    for t in plan["topics"]:
        t.pop("_folder", None)
    save_plan(plan)
    E.log({"ts": datetime.datetime.now().isoformat(timespec="seconds"), "slug": slug, "event": "lab-rejected",
           "existing": draft["existing"], "passed": False, "issues": reasons[:12]})
    print(f"REJECTED={slug}")

def replenish_queue(plan):
    """Refill the topic queue automatically when it runs low. No human input needed."""
    queued = sum(1 for t in plan["topics"] if t["status"] == "queued")
    if queued >= MIN_QUEUED:
        return
    if len(plan["topics"]) >= MAX_TOPICS:
        print(f"   topic cap reached ({MAX_TOPICS}); not adding more."); return
    need = min(TARGET_QUEUED - queued, MAX_TOPICS - len(plan["topics"]))
    print(f"   queue low ({queued} queued) -> brainstorming {need} new topics...")
    try:
        new_topics, u = E.brainstorm_topics(plan, need)
    except Exception as e:
        print(f"   topic brainstorm failed, will retry next run: {e}"); return
    if not new_topics:
        print("   brainstorm produced no usable topics this time."); return
    plan["topics"].extend(new_topics)
    save_plan(plan)
    c = E.cost(u)
    E.log({"ts": datetime.datetime.now().isoformat(timespec="seconds"), "event": "replenish",
           "added": len(new_topics), "slugs": [t["slug"] for t in new_topics], "cost_usd": round(c, 4)})
    now_q = sum(1 for t in plan["topics"] if t["status"] == "queued")
    print(f"   + added {len(new_topics)} topics (cost ${c:.4f}); queue now {now_q}")

def main():
    plan = load_plan()
    if ARGS.list:
        attach_folders(plan); cmd_list(plan); return
    if ARGS.export:
        return cmd_export(plan, ARGS.export)
    if ARGS.publish_draft:
        return cmd_publish_draft(plan, ARGS.publish_draft, ARGS.html, ARGS.meta_file)
    if ARGS.reject_draft:
        return cmd_reject_draft(plan, ARGS.reject_draft, ARGS.reason_file)
    # keep the pipeline self-feeding: top up the queue before we publish
    if not ARGS.dry:
        replenish_queue(plan)
    attach_folders(plan)
    queued = [t for t in plan["topics"] if t["status"] == "queued"]
    queued.sort(key=lambda t: t.get("priority", 99))
    batch = queued[:ARGS.count]
    if not batch:
        print("nothing queued."); return
    # Boris's rule: always keep an old backup before touching the site (a draft touches nothing).
    if not ARGS.dry and not ARGS.draft:
        import backup as B
        B.make()
    grand = 0.0; published = 0
    for t in batch:
        c, ok = process_one(t, plan)
        grand += c; published += (1 if ok else 0)
        save_plan(plan)          # persist status after each (folders stripped below)
    # strip runtime-only _folder before final save
    for t in plan["topics"]:
        t.pop("_folder", None)
    save_plan(plan)
    print(f'\nTOTAL cost this run: ${grand:.4f} for {len(batch)} article(s), {published} published')
    # exit code: 0 = something published (deploy should run), 3 = nothing new (skip deploy)
    sys.exit(0 if published > 0 else 3)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=1)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--draft", action="store_true", help="write a draft for the lab, publish nothing")
    ap.add_argument("--export", metavar="SLUG")
    ap.add_argument("--publish-draft", metavar="SLUG")
    ap.add_argument("--reject-draft", metavar="SLUG")
    ap.add_argument("--html")
    ap.add_argument("--meta-file")
    ap.add_argument("--reason-file")
    ARGS = ap.parse_args()
    main()
