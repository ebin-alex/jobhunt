# Scrapers, measured

What each source actually returns, rather than what the documentation claims.
All numbers below were produced by running the scraper against live boards.

## Summary

| Source | Method | Live postings | HR email |
|---|---|---|---|
| `technopark` | JSON API | ~265 | yes, `contact_email` per posting |
| `infopark` | HTML board | ~400 | yes, `mailto:` or in-JD address |
| `careers` (static) | HTTP + HTML parse | 0 | — |
| `careers` (`--render`) | headless Chromium | ~15 across 4 companies | sometimes |

The first two are the email lane. The third is why the email lane alone cannot
sustain 30–40 applications a day.

## Technopark

The easiest source by a wide margin. `technopark.in` exposes a public JSON API
that returns structured postings, including a `contact_email` field per job. No
rendering, no parsing, no guessing.

```bash
./jobhunt.sh scrape --source technopark
```

Postings are paginated; `--max-pages` caps it for debugging. Because the email
is part of the payload, every Technopark match is immediately actionable.

## Infopark

An HTML board with roughly 400 live postings. Detail pages sometimes carry a
`mailto:` link; when they do not, addresses are extracted from the job
description text. `emails.py` ranks candidates (`careers@` before `hr@` before
`info@`) and rejects `noreply`, `postmaster`, `abuse` and similar.

```bash
./jobhunt.sh scrape --source infopark
./jobhunt.sh scrape --source infopark --no-details   # fast: listings only
```

`--no-details` skips detail-page fetches. It is much faster but produces no JD
text and no HR addresses, so it is only useful for seeing what is live.

## Pan-India careers pages

The registry in `jobhunt/companies.json` holds 36 companies — data centres,
hosting providers, MSPs and product companies with Linux-heavy infrastructure.

```json
{
  "name": "Company Name",
  "domain": "company.com",
  "urls": ["https://company.com/careers"],
  "tags": ["datacenter"],
  "locations": ["Hyderabad"]
}
```

Multiple `urls` are tried in order until one returns real content, so a wrong
guess is cheap. Greenhouse, Lever and Ashby boards are detected by URL or page
signature and read through their public JSON endpoints instead of HTML.

### Static pass finds nothing

This was measured, not assumed. A static HTTP pass over all 36 companies found
**zero** job postings. Two reasons:

1. Almost every Indian data-centre, hosting and product company renders its job
   board with JavaScript, or embeds a third-party ATS (Sify on tallite,
   ResellerClub on Workday).
2. An early, looser pass produced 76 "jobs" that were really product pages —
   "VPS Hosting", "Data Center in Noida". The filter now requires a
   posting-shaped URL, not just matching anchor text.

### Rendering pass

`--render` drives headless Chromium through Playwright and reads the DOM after
JavaScript has run.

```bash
.venv/bin/pip install playwright
.venv/bin/playwright install chromium
./jobhunt.sh scrape --source careers --render
./jobhunt.sh scrape --only CtrlS --source careers --render
```

Three problems had to be solved:

**1. Jobs are often table rows, not links.**
Sify's board renders postings as `<tr>` rows with a job code (`SIFY/7707/2026`)
and a "View Job" cell. An anchor-based extractor sees only pagination controls.
There is now a generic row extractor that keys on either a job-code pattern or
an apply-marker cell.

**2. Guessed careers URLs 404.**
Instead of trying `/careers`, `/career`, `/careers/` and hoping, the scraper
reads the company homepage and follows whatever link actually says
careers / jobs / openings. `discover_careers_url()` does this once per company
and the result is cheap to cache.

**3. Titles carry board noise.**
Raw board titles arrive as `TECHNICAL SUPPORT ENGINEER- MALE & FEMALE`,
`Linux Admin (0-2 YRS EXP)`, `Immediate Joiner - NOC Engineer`. `clean_title()`
strips location, experience-band, gender and urgency noise before the title is
used in a subject line.

### Measured result

| Company | Postings | HR address |
|---|---|---|
| Sify | 10 | via tallite ATS |
| RackBank | 4 | `hr@rackbank.com` |
| CtrlS | 1+ | `recruitment@ctrls.in` |
| HackerRank | 1 | — |

CtrlS needed a domain fix: the registry had `ctrls.in` but the careers site is
on `ctrls.com`. That is the general shape of the problem — a registry of 36
companies yields four usable boards, and each one needed individual attention.

The rest either hide openings behind a click into a third-party ATS widget,
require a login, or have no public board at all.

## The portal lane

LinkedIn, Naukri, Instahyre and Hirist are **not** scraped. They have no public
job API, their terms prohibit automated access, and the account that gets
restricted is the job seeker's — the one asset the whole exercise depends on.

They are handled manually instead. Set up one saved search per site:

- keywords: `linux administrator`, `system administrator`, `NOC engineer`,
  `cloud support`, `technical support engineer`, `datacenter operations`
- experience: 0–3 years
- location: Bengaluru, Hyderabad, Chennai, Pune, Mumbai, Kochi, Remote

Let the alert emails land in the inbox. Every morning you get a handful of
links; the resume is already chosen per role family. That is roughly 30 seconds
per application and no account risk.

The `alerts` command automates the *reading* half of this without touching
Naukri: it parses the alert emails out of your own Gmail and prints a ranked,
date-filtered digest (`jobhunt/alerts.py`). It cannot produce email addresses
because alerts do not contain any — applying still happens in the portal.

The email lane is for depth — a tailored message to a named HR mailbox. The
portal lane is for breadth. Neither is sufficient alone.

## Rate limiting

All scrapers share `http.session()`, which sets a descriptive User-Agent, retries
with backoff, and sleeps between requests. Scraping is polite because the boards
are small and the alternative is being blocked, which costs more than the delay.

`--render` is much slower (a few seconds per page) and is therefore meant to be
run occasionally, not on a schedule.
