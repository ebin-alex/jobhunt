"""Command line entry point: jobhunt <command>."""

from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path

from . import db, followup, import_sent, match, replies, send, verify
from . import alerts
from . import scrape_careers, scrape_careers_js, scrape_infopark, scrape_technopark
from .compose import compose_batch, compose_job, load_exclusions


def _trunc(value: str, width: int) -> str:
    value = (value or "").replace("\n", " ")
    return value if len(value) <= width else value[: width - 1] + "…"


def _table(rows: list[list[str]], headers: list[str]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    out = []
    out.append("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    out.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        out.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(out)


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def cmd_scrape(args) -> int:
    con = db.connect()
    total = {"seen": 0, "new": 0, "details_fetched": 0, "errors": 0}

    sources: list[tuple[str, object]] = []
    if args.source in ("all", "technopark"):
        sources.append(
            (
                "technopark",
                lambda c: scrape_technopark.scrape(
                    c,
                    fetch_details=not args.no_details,
                    max_pages=args.max_pages,
                ),
            )
        )
    if args.source in ("all", "infopark"):
        sources.append(
            (
                "infopark",
                lambda c: scrape_infopark.scrape(
                    c,
                    fetch_details=not args.no_details,
                    max_pages=args.max_pages,
                ),
            )
        )
    if args.source in ("all", "careers"):
        if getattr(args, "render", False):
            sources.append(
                (
                    "careers",
                    lambda c: scrape_careers_js.scrape(c, only=getattr(args, "only", None)),
                )
            )
        else:
            sources.append(
                (
                    "careers",
                    lambda c: scrape_careers.scrape(c, only=getattr(args, "only", None)),
                )
            )

    for name, fn in sources:
        print(f"scraping {name} …", flush=True)
        try:
            stats = fn(con)
        except Exception as exc:  # keep the other source alive
            print(f"  {name} failed: {exc}", file=sys.stderr)
            continue
        print(f"  {name}: {stats}")
        for key in total:
            if key in stats:
                total[key] += stats[key]

    print(f"total: {total}")
    if not args.no_score:
        print("scoring …")
        result = match.score_all(con)
        print(f"  {result}")
    con.close()
    return 0


def cmd_score(args) -> int:
    con = db.connect()
    result = match.score_all(con, rescore=args.rescore)
    print(result)
    con.close()
    return 0


def cmd_queue(args) -> int:
    con = db.connect()
    sql = """
        SELECT id, score, title, company, source, hr_emails, closes_at, is_walk_in
        FROM jobs
        WHERE status = 'shortlisted' AND score >= ?
    """
    params: list = [args.min_score]
    if args.source:
        sql += " AND source = ?"
        params.append(args.source)
    if args.with_email:
        sql += " AND hr_emails IS NOT NULL AND hr_emails != ''"
    sql += " ORDER BY score DESC, closes_at ASC LIMIT ?"
    params.append(args.limit)

    rows = con.execute(sql, params).fetchall()
    exclusions = load_exclusions()
    if exclusions:
        rows = [
            r
            for r in rows
            if not any(fragment in db.company_key(r["company"]) for fragment in exclusions)
        ]
    if not rows:
        print("nothing shortlisted yet — run: jobhunt scrape")
        con.close()
        return 0

    table_rows = []
    for r in rows:
        emails = (r["hr_emails"] or "").split(",")
        table_rows.append(
            [
                str(r["id"]),
                f"{r['score']:.0f}",
                _trunc(r["title"], 44),
                _trunc(r["company"], 26),
                r["source"][:4],
                _trunc(emails[0] if emails and emails[0] else "—", 32),
                (r["closes_at"] or "")[:11],
            ]
        )

    print(
        _table(
            table_rows,
            ["ID", "SCORE", "TITLE", "COMPANY", "SRC", "HR EMAIL", "CLOSES"],
        )
    )
    print(f"\n{len(rows)} shown. Details: jobhunt show <ID>")
    con.close()
    return 0


def cmd_show(args) -> int:
    con = db.connect()
    row = con.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
    if not row:
        print(f"no job with id {args.id}", file=sys.stderr)
        con.close()
        return 1

    print(f"{row['title']} — {row['company']}")
    print(f"source      : {row['source']} ({row['source_job_id']})")
    print(f"score       : {row['score']}  [{row['status']}]")
    print(f"posted      : {row['posted_at']}   closes: {row['closes_at']}")
    print(f"walk-in     : {'yes — ' + (row['walk_in_window'] or '') if row['is_walk_in'] else 'no'}")
    print(f"HR emails   : {row['hr_emails'] or '(none found)'}")
    print(f"apply url   : {row['apply_url']}")
    print(f"why matched : {row['match_reason']}")
    print("\n--- JD ---")
    print(textwrap.fill((row["jd_text"] or "(no description captured)")[:2500], 100))
    con.close()
    return 0


def cmd_compose(args) -> int:
    con = db.connect()
    if args.id:
        row = con.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
        if not row:
            print(f"no job with id {args.id}", file=sys.stderr)
            con.close()
            return 1
        results = [compose_job(con, row, dry_run=True, force=True)]
    else:
        results = compose_batch(
            con, min_score=args.min_score, limit=args.limit, dry_run=True
        )

    drafted = [r for r in results if r["status"] == "drafted"]
    for r in results:
        if r["status"] == "drafted":
            print(f"  #{r['job_id']:<4} {r['template']:<22} -> {r['to']}")
        else:
            print(f"  #{r['job_id']:<4} skipped: {r.get('reason')}")
    print(f"\n{len(drafted)} draft(s) written to queue/")
    if drafted:
        print("review them with:  less queue/*.eml   or open in Thunderbird")
    con.close()
    return 0


def cmd_approve(args) -> int:
    con = db.connect()
    count = send.approve(
        con, ids=args.id, all_drafts=args.all, min_score=args.min_score
    )
    print(f"{count} application(s) approved")
    con.close()
    return 0


def cmd_send(args) -> int:
    gap = (send.MIN_GAP, send.MAX_GAP)
    if args.gap:
        try:
            low, high = (int(x) for x in args.gap.split(","))
        except ValueError:
            print("--gap needs two numbers, e.g. --gap 600,900", file=sys.stderr)
            return 2
        if low <= 0 or high < low:
            print("--gap needs 0 < MIN <= MAX", file=sys.stderr)
            return 2
        gap = (low, high)

    con = db.connect()
    try:
        result = send.send_batch(
            con,
            limit=args.limit,
            go=args.go,
            ignore_window=args.ignore_window,
            dedupe=not args.no_dedupe,
            cap_override=args.cap,
            gap=gap,
        )
    except send.SendError as exc:
        print(f"cannot send: {exc}", file=sys.stderr)
        con.close()
        return 2

    if not result.get("ok"):
        print(f"not sending: {result['reason']}")
        con.close()
        return 0

    print(f"mode          : {result['mode']}")
    print(f"daily cap     : {result['cap']} (already sent today: {result['already_today']})")
    print(f"{'sent' if args.go else 'would send'}        : {result['sent']}")
    if result["ids"]:
        rows = con.execute(
            f"SELECT id, to_addr, subject FROM applications WHERE id IN "
            f"({','.join('?' * len(result['ids']))})",
            result["ids"],
        ).fetchall()
        for row in rows:
            print(f"  #{row['id']:<4} {row['to_addr']:<34} {row['subject']}")
    for app_id, reason in result["skipped"]:
        print(f"  skipped #{app_id}: {reason}")
    if result.get("reconnects"):
        print(f"smtp reconnects: {result['reconnects']}")
    if not args.go:
        print("\nthis was a dry run. add --go to actually send.")
    con.close()
    return 0


def cmd_verify(args) -> int:
    con = db.connect()
    result = verify.verify_all(con, dry_run=args.dry_run)
    if result.get("aborted"):
        print(f"aborted: {result['aborted']}")
        con.close()
        return 0
    print(f"addresses       : {result['addresses']}")
    print(f"domains checked : {result['domains_checked']}")
    if result["dead_domains"]:
        print(f"dead domains    : {', '.join(result['dead_domains'])}")
        for addr in result["dead_addresses"]:
            print(f"  - {addr}")
    else:
        print("dead domains    : none")
    if not args.dry_run:
        print(f"suppressed      : {result['suppressed']}")
    con.close()
    return 0


def cmd_skip(args) -> int:
    """Withdraw one or more jobs: drops the job and skips its applications."""
    con = db.connect()
    placeholders = ",".join("?" for _ in args.id)
    jobs = con.execute(
        f"UPDATE jobs SET status='dropped' WHERE id IN ({placeholders})", args.id
    ).rowcount
    apps = con.execute(
        f"UPDATE applications SET status='skipped' WHERE job_id IN ({placeholders}) "
        f"AND status IN ('draft','approved')",
        args.id,
    ).rowcount
    con.commit()
    print(f"dropped {jobs} job(s), skipped {apps} pending application(s)")
    con.close()
    return 0


def cmd_replies(args) -> int:
    """Label every sent application: replied / auto-ack / bounced / silent."""
    con = db.connect()
    result = replies.scan(con, write=not args.dry_run)
    print(f"checked   : {result['checked']}")
    print(f"replied   : {result['replied']}")
    print(f"auto-ack  : {result['auto-ack']}")
    print(f"bounced   : {result['bounced']}")
    print(f"silent    : {result['silent']}")
    if result["changes"]:
        print("\nchanges")
        for app_id, addr, before, after in result["changes"]:
            print(f"  #{app_id:<4} {addr:<36} {before} -> {after}")
    if args.dry_run:
        print("\n(dry run: nothing written)")
    con.close()
    return 0


def cmd_alerts(args) -> int:
    """Rank postings found in job-alert emails. Read-only: nothing is stored."""
    from datetime import date as _date, timedelta as _td

    try:
        postings = alerts.collect(days=args.days)
    except Exception as exc:
        print(f"could not read alert mail: {exc}", file=sys.stderr)
        return 1

    if not postings:
        print("no alert emails found in the last %d days" % args.days)
        return 0

    con = db.connect()
    cutoff = _date.today() - _td(days=args.max_age)
    applied = db.contacted_within(con, 60)

    rows = []
    kept = 0
    too_old = 0
    too_senior = 0
    for job in postings:
        if job["posted"] and job["posted"] < cutoff:
            too_old += 1
            continue
        if job["exp_lo"] is not None and job["exp_lo"] > args.max_exp:
            too_senior += 1
            continue
        score, _, _ = match.score_job(job["title"], job["company"], "", None)
        if score < args.min_score:
            continue
        key = db.company_key(job["company"])
        flag = "APPLIED" if key in applied else ""
        exp = f"{job['exp_lo']}-{job['exp_hi']}" if job["exp_lo"] is not None else "?"
        rows.append(
            [
                str(job["posted"] or ""),
                f"{score:.0f}",
                _trunc(job["title"], 38),
                _trunc(job["company"], 24),
                _trunc(job["location"], 26),
                exp,
                _trunc(job["ctc"], 16),
                flag,
            ]
        )
        kept += 1

    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    rows = rows[: args.limit]

    print(_table(rows, ["posted", "score", "title", "company", "location", "exp", "ctc", ""]))
    print(
        f"\n{kept} shown  |  {too_old} older than {args.max_age}d  |  "
        f"{too_senior} want more than {args.max_exp} yrs  |  {len(postings)} total"
    )
    print("these are portal applications - no HR address is published in alerts")
    con.close()
    return 0


def cmd_speculative(args) -> int:
    """Companies that run infrastructure but are advertising no matching role."""
    from . import speculative

    con = db.connect()
    cands = speculative.candidates(
        con, min_infra=args.min_infra, limit=args.limit, include_contacted=False
    )

    if args.list:
        rows = [
            [
                str(c["infra"].__len__()),
                str(c["jobs"]),
                _trunc(c["company"], 34),
                _trunc(c["email"], 32),
                ",".join(c["infra"][:5]),
            ]
            for c in cands
        ]
        print(_table(rows, ["infra", "jobs", "company", "email", "signals"]))
        print(f"\n{len(cands)} candidates (60-day cooldown and exclude.txt already applied)")
        con.close()
        return 0

    results = speculative.compose_batch(
        con, min_infra=args.min_infra, limit=args.limit, dry_run=True
    )
    drafted = [r for r in results if r["status"] == "drafted"]
    for r in drafted:
        print(f"  {r['company'][:40]:<40} -> {r['to']}")
    print(f"\n{len(drafted)} speculative draft(s) written to queue/")
    if drafted:
        print("review, then:  ./jobhunt.sh approve --all && ./jobhunt.sh send")
    con.close()
    return 0


def cmd_ingest(args) -> int:
    """Paste-in job posts (LinkedIn and friends) -> scored jobs, ready to compose."""
    from . import posts

    if args.file == "-":
        text = sys.stdin.read()
        label = "stdin"
    else:
        path = Path(args.file)
        if not path.exists():
            print(f"no such file: {path}", file=sys.stderr)
            return 2
        text = path.read_text(encoding="utf-8")
        label = str(path)

    con = db.connect()
    stats = posts.ingest(con, text, min_score=args.min_score, write=not args.dry_run)

    if stats["rows"]:
        rows = [
            [f"{r['score']:.0f}", _trunc(r["title"], 40), _trunc(r["company"], 26), r["email"]]
            for r in sorted(stats["rows"], key=lambda r: -r["score"])
        ]
        print(_table(rows, ["score", "title", "company", "email"]))
        print()

    verb = "would store" if args.dry_run else "stored"
    print(
        f"{stats['posts']} post(s) read from {label}  |  {verb} {stats['stored']}  |  "
        f"{stats['no_email']} had no address  |  {stats['duplicate']} already known  |  "
        f"{stats['dropped']} off-profile"
    )
    if stats["stored"] and not args.dry_run:
        print("next:  ./jobhunt.sh compose --limit 20   then review, approve, send")
    con.close()
    return 0


def cmd_import_sent(args) -> int:
    """Bring applications you sent by hand into the database."""
    con = db.connect()
    result = import_sent.import_sent(con, days=args.days, write=not args.dry_run)
    print(f"scanned       : {result['scanned']}")
    print(f"imported      : {result['imported']}")
    print(f"already known : {result['already_known']}")
    for row in result["rows"]:
        print(f"  {row['sent_at'][:10]}  {row['to_addr']:<36} {_trunc(row['subject'], 56)}")
    if args.dry_run:
        print("\n(dry run: nothing written)")
    con.close()
    return 0


def cmd_followup(args) -> int:
    con = db.connect()
    try:
        result = followup.send_batch(
            con,
            limit=args.limit,
            go=args.go,
            ignore_window=args.ignore_window,
            min_days=args.min_days,
        )
    except send.SendError as exc:
        print(f"cannot send: {exc}", file=sys.stderr)
        con.close()
        return 2

    if not result.get("ok"):
        print(f"not sending: {result['reason']}")
        con.close()
        return 0

    print(f"mode          : {result['mode']}")
    print(f"daily cap     : {result['cap']} (already used today: {result['already_today']})")
    print(f"{'sent' if args.go else 'would send'}        : {result['sent']}")
    if result["ids"]:
        marks = ",".join("?" for _ in result["ids"])
        for row in con.execute(
            f"SELECT id, to_addr, subject, sent_at FROM applications WHERE id IN ({marks})",
            result["ids"],
        ):
            print(f"  #{row['id']:<4} {row['to_addr']:<34} applied {(row['sent_at'] or '')[:10]}")
    for app_id, reason in result["skipped"]:
        print(f"  skipped #{app_id}: {reason}")
    if result.get("reconnects"):
        print(f"smtp reconnects: {result['reconnects']}")
    if not args.go:
        print("\nthis was a dry run. add --go to actually send.")
    con.close()
    return 0


def cmd_stats(args) -> int:
    con = db.connect()
    print("by source / status")
    for r in con.execute(
        "SELECT source, status, COUNT(*) n FROM jobs GROUP BY source, status ORDER BY source, status"
    ):
        print(f"  {r['source']:<12} {r['status']:<12} {r['n']}")
    print("\nshortlisted with an HR email")
    r = con.execute(
        "SELECT COUNT(*) n FROM jobs WHERE status='shortlisted' AND hr_emails != ''"
    ).fetchone()
    print(f"  {r['n']}")
    print("\napplications by status")
    for r in con.execute(
        "SELECT status, COUNT(*) n FROM applications GROUP BY status ORDER BY n DESC"
    ):
        print(f"  {r['status']:<12} {r['n']}")
    print("\nreplies (sent applications)")
    for r in con.execute(
        """SELECT COALESCE(reply_status, 'unchecked') s, COUNT(*) n
           FROM applications WHERE sent_at IS NOT NULL GROUP BY s ORDER BY n DESC"""
    ):
        print(f"  {r['s']:<12} {r['n']}")
    con.close()
    return 0


# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jobhunt", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scrape", help="pull jobs from the boards and score them")
    s.add_argument("--source", choices=["all", "technopark", "infopark", "careers"], default="all")
    s.add_argument("--no-details", action="store_true", help="skip detail pages (fast, no emails/JD)")
    s.add_argument("--no-score", action="store_true", help="skip scoring after scraping")
    s.add_argument("--max-pages", type=int, default=None, help="cap pages per source (debug)")
    s.add_argument("--only", default=None, help="careers source: match a single company name")
    s.add_argument(
        "--render",
        action="store_true",
        help="careers source: drive headless Chromium (needs .venv playwright)",
    )
    s.set_defaults(func=cmd_scrape)

    s = sub.add_parser("score", help="score stored jobs")
    s.add_argument("--rescore", action="store_true", help="re-score jobs that already have a score")
    s.set_defaults(func=cmd_score)

    s = sub.add_parser("queue", help="show the shortlist")
    s.add_argument("--min-score", type=float, default=45)
    s.add_argument("--limit", type=int, default=40)
    s.add_argument("--source", choices=["technopark", "infopark", "careers"])
    s.add_argument("--with-email", action="store_true", help="only jobs with an HR address")
    s.set_defaults(func=cmd_queue)

    s = sub.add_parser("show", help="full detail for one job")
    s.add_argument("id", type=int)
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("compose", help="write tailored .eml drafts to queue/ (never sends)")
    s.add_argument("--id", type=int, help="compose for one job id")
    s.add_argument("--min-score", type=float, default=55)
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(func=cmd_compose)

    s = sub.add_parser("approve", help="approve drafted applications")
    s.add_argument("--id", type=int, nargs="+", help="application ids")
    s.add_argument("--all", action="store_true", help="approve every draft")
    s.add_argument("--min-score", type=float, default=0)
    s.set_defaults(func=cmd_approve)

    s = sub.add_parser("send", help="send approved applications (dry run unless --go)")
    s.add_argument("--go", action="store_true", help="actually send")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--ignore-window", action="store_true", help="send outside business hours")
    s.add_argument(
        "--no-dedupe",
        action="store_true",
        help="skip the Gmail Sent check (faster, but may repeat a manual application)",
    )
    s.add_argument(
        "--cap",
        type=int,
        default=None,
        help="override today's warm-up cap (use sparingly)",
    )
    s.add_argument(
        "--gap",
        default=None,
        metavar="MIN,MAX",
        help="seconds between messages, e.g. 600,900 (default 240,480)",
    )
    s.set_defaults(func=cmd_send)

    s = sub.add_parser(
        "alerts",
        help="rank fresh postings found in Naukri alert emails (read-only, no sending)",
    )
    s.add_argument("--days", type=int, default=21, help="how far back to read alert mail")
    s.add_argument("--max-age", type=int, default=14, help="ignore postings older than N days")
    s.add_argument("--max-exp", type=int, default=3, help="ignore roles wanting more years")
    s.add_argument("--min-score", type=float, default=30, help="minimum match score")
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(func=cmd_alerts)

    s = sub.add_parser(
        "speculative",
        help="speculatively apply to infra companies with no matching posting",
    )
    s.add_argument("--list", action="store_true", help="show candidates, compose nothing")
    s.add_argument("--min-infra", type=int, default=3, help="minimum infra signals")
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(func=cmd_speculative)

    s = sub.add_parser(
        "ingest",
        help="turn pasted job posts (LinkedIn etc.) into scored jobs",
    )
    s.add_argument("file", help="text file of pasted posts, or - for stdin")
    s.add_argument("--min-score", type=float, default=0.0)
    s.add_argument("--dry-run", action="store_true", help="parse and score, store nothing")
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("import-sent", help="import applications you sent by hand from Gmail")
    s.add_argument("--days", type=int, default=365)
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_import_sent)

    s = sub.add_parser("replies", help="label sent applications: replied / auto-ack / bounced / silent")
    s.add_argument("--dry-run", action="store_true", help="report without writing")
    s.set_defaults(func=cmd_replies)

    s = sub.add_parser("followup", help="one polite follow-up per silent application")
    s.add_argument("--go", action="store_true", help="actually send")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--min-days", type=int, default=5, help="business days to wait (default 5)")
    s.add_argument("--ignore-window", action="store_true")
    s.set_defaults(func=cmd_followup)

    s = sub.add_parser("verify", help="DNS-check every HR address, suppress dead domains")
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("skip", help="withdraw jobs: drop them and skip pending applications")
    s.add_argument("id", type=int, nargs="+")
    s.set_defaults(func=cmd_skip)

    s = sub.add_parser("stats", help="counts by source and status")
    s.set_defaults(func=cmd_stats)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
