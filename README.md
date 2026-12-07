# jobhunt

A job-application pipeline for Linux / systems-administration roles in India.

It scrapes public job boards and company careers pages, scores every posting
against a profile you define, drafts a tailored email per match, and sends it
through Gmail SMTP — slowly, with approval, and never to the same company twice.

The design goal is not "apply to everything". It is **apply to the right twenty
a day, with a subject line and body that a human recruiter will actually read,
and never get your address blacklisted doing it**.

```text
scrape ──> score ──> queue ──> compose ──> approve ──> send ──> replies ──> followup
 (boards)   (0-100)   (shortlist) (.eml)    (human)   (SMTP)   (IMAP)     (1 per app)
```

---

## Contents

- [What it does](#what-it-does)
- [What it deliberately does not do](#what-it-deliberately-does-not-do)
- [Quickstart](#quickstart)
- [Configuration](#configuration)
- [Commands](#commands)
- [How scoring works](#how-scoring-works)
- [The safety model](#the-safety-model)
- [Coverage, honestly](#coverage-honestly)
- [Layout](#layout)
- [Documentation](#documentation)
- [License](#license)

---

## What it does

| Stage | Module | What happens |
|---|---|---|
| Scrape | `scrape_technopark.py`, `scrape_infopark.py`, `scrape_careers.py`, `scrape_careers_js.py` | Pulls live postings from two Kerala IT-park boards and a pan-India company registry |
| Score | `match.py` | Hard-drops off-profile and senior postings, then scores 0–100 on title family, skill overlap and experience fit |
| Queue | `cli.py` | Shows the shortlist, with the reason each job matched |
| Compose | `compose.py` | Picks a role-family template, injects 3–4 achievement bullets whose keywords actually appear in that job description, attaches a resume |
| Approve | `cli.py` | Nothing is sent until you approve it |
| Send | `send.py` | Throttled SMTP with warm-up caps, business-hours window, Gmail Sent-folder dedupe and random gaps between sends |
| Replies | `mailbox.py`, `replies.py` | Classifies every sent application as `replied` / `auto-ack` / `bounced` / `silent` |
| Follow up | `followup.py` | One threaded follow-up, only after 5 business days, only if the employer stayed silent |
| Import | `import_sent.py` | Reads Gmail's Sent folder so applications you sent by hand are also protected by the duplicate guard |
| Alerts | `alerts.py` | Parses Naukri job-alert emails into a dated, ranked digest — read-only, portal links only |
| Speculative | `speculative.py` | Emails infra companies that publish an HR address but advertise no matching role |
| Ingest | `posts.py` | Turns pasted recruiter posts (LinkedIn etc.) into scored jobs — offline parsing only |

Every stage is a separate command and every stage is inspectable. The database is
a single SQLite file.

## What it deliberately does not do

- **It does not scrape LinkedIn, Naukri, Instahyre or Hirist.** They have no
  public job API, scraping breaches their terms, and it puts *your* account at
  risk. Those sites are handled by a manual "portal lane" — see
  [docs/scrapers.md](docs/scrapers.md#the-portal-lane).
- **It does not mass-blast.** There is a hard daily cap, a per-company cooldown
  of 60 days, and a human approval gate before any message leaves the machine.
- **It does not fake anything.** No invented experience, no fake referrals, no
  scraped recruiter personal addresses. It emails published HR mailboxes.
- **It does not run unattended.** `send` is a dry run unless you pass `--go`.

If you want a tool that applies to 500 jobs a night, this is the wrong project,
and it would also get your domain filtered within a week.

## Quickstart

Requirements: Python 3.11+ (for `tomllib`), and a Gmail account with 2-Step
Verification enabled.

```bash
git clone https://github.com/ebin-alex/jobhunt.git
cd jobhunt

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp profile.example.toml profile.toml
$EDITOR profile.toml          # your name, email, phone, resume paths

./jobhunt.sh scrape           # pull jobs and score them
./jobhunt.sh queue            # see the shortlist
./jobhunt.sh compose --limit 10
./jobhunt.sh approve --all --min-score 60
./jobhunt.sh send             # dry run — shows what would go out
./jobhunt.sh send --go        # actually send
```

Sending needs an app password, stored outside the repository:

```bash
mkdir -p ~/.config/jobhunt
printf 'address = %s\npassword = %s\n' 'you@gmail.com' 'abcd efgh ijkl mnop' \
  > ~/.config/jobhunt/credentials
chmod 600 ~/.config/jobhunt/credentials
```

Generate the app password at <https://myaccount.google.com/apppasswords>. It is
not your account password and can be revoked independently.

Optional, for careers pages that render with JavaScript:

```bash
.venv/bin/pip install playwright
.venv/bin/playwright install chromium
./jobhunt.sh scrape --source careers --render
```

## Configuration

All personal details live in `profile.toml`, which is gitignored. Templates use
placeholders (`{Sender Name}`, `{Sender Phone}`, `{Notice Period}`, …) that are
filled at compose time, so the repository contains no personal data.

```toml
[identity]
name = "Your Name"
email = "you@example.com"
phone = "+91 00000 00000"
location = "City, State"
headline = "Linux Systems Administrator"
linkedin = "linkedin.com/in/your-handle"
github = "github.com/your-handle"

[application]
notice_period = "Immediate (early release available)"
expected_ctc = "Rs. 0 - 0 LPA (negotiable)"
relocate = "Yes - any location in India"
last_working_day = "31 December 2026"

[resumes]
dir = "~/Resume"
fallback = "resume.pdf"
linux-admin = "resume.pdf"
network = "resume.pdf"

[attachments]
"resume.pdf" = "Your_Name_Resume.pdf"
```

Point `JOBHUNT_PROFILE` at a different file to keep several profiles around.

Two other local files matter:

| File | Purpose |
|---|---|
| `exclude.txt` | Example company blocklist — safe to publish |
| `exclude.local.txt` | Your real blocklist (current employer). Gitignored, merged with the above |
| `jobhunt/companies.json` | The pan-India careers-page registry (see below) |

Keep your actual blocklist in `exclude.local.txt`. Both files accept one
lowercase fragment per line and are matched against the normalised company
name, so `acme` also covers `Acme Technologies Pvt Ltd`.

## Commands

```bash
./jobhunt.sh scrape                          # all sources, then score
./jobhunt.sh scrape --source careers         # pan-India registry, static HTTP
./jobhunt.sh scrape --source careers --render
./jobhunt.sh scrape --only CtrlS --source careers --render
./jobhunt.sh scrape --no-details             # fast: listings only, no JD/email fetch

./jobhunt.sh score --rescore                 # re-score everything

./jobhunt.sh queue                           # shortlist at 45+
./jobhunt.sh queue --with-email --min-score 60
./jobhunt.sh show 42                         # full JD and why it matched

./jobhunt.sh compose --limit 20              # write queue/*.eml drafts
./jobhunt.sh compose --id 42

./jobhunt.sh approve --all --min-score 60
./jobhunt.sh send                            # dry run
./jobhunt.sh send --go --cap 12              # override today's cap

./jobhunt.sh verify --dry-run                # DNS-check every HR address

./jobhunt.sh alerts                          # fresh roles from Naukri alert emails
./jobhunt.sh speculative --list              # infra companies with no matching posting
./jobhunt.sh speculative --limit 30          # draft speculative applications
./jobhunt.sh ingest posts.txt                # pasted LinkedIn/recruiter posts -> jobs
./jobhunt.sh ingest - --dry-run              # paste from stdin, store nothing
./jobhunt.sh import-sent --days 120          # backfill manual applications
./jobhunt.sh replies                         # replied / auto-ack / bounced / silent
./jobhunt.sh followup                        # dry run: who would get a nudge
./jobhunt.sh followup --go

./jobhunt.sh skip 42 43                      # drop jobs and their pending drafts
./jobhunt.sh stats
```

## How scoring works

Hard drops first, so you never waste time reading a bad match:

- seniority in the title — senior, lead, principal, architect, manager, head
- required experience above 3 years (kills the "14–20 years" postings)
- closing date already passed
- off-profile professions — sales, presales, marketing, SAP, legal, Android,
  Shopify, product/project manager, scrum master, business analyst
- a company already emailed in the last 60 days

Then a 0–100 score from three parts:

| Part | Max | What it measures |
|---|---|---|
| title family | 45 | linux-admin 45, noc 42, cloud-support 40, tech-support / dc-ops 38, network 35, security 30 |
| skill overlap | 40 | weighted hits on 60+ skills from the resume (IPMI/iDRAC/iLO weigh most) |
| experience fit | 15 | junior-friendly bands ("0–2 years", "fresher") |

`status = shortlisted` at 45+. `compose` defaults to a 55 threshold, because a
45-point match is worth reading but not necessarily worth an email.

Weights are in one table at the top of `match.py`. They are opinionated and easy
to change — that is the point of them being data rather than logic.

## The safety model

This is the part that makes the project defensible. Full detail in
[docs/safety.md](docs/safety.md).

| Guard | Behaviour |
|---|---|
| Warm-up cap | 12/day in week 1, 22 in week 2, 35 from week 3. A new sending address that immediately pushes 35 cold emails gets filtered. |
| Business window | Mon–Fri, 10:00–17:59 IST only. `--ignore-window` exists for exceptions. |
| Random gaps | 90–150 seconds between messages, enforced across processes, not just within a loop. |
| Approval gate | `compose` writes drafts; `approve` marks them; only `approved` rows can be sent. |
| Company cooldown | One email per company per 60 days, regardless of role. |
| Sent-folder dedupe | Before sending, reads `[Gmail]/Sent Mail` and skips any address or domain contacted in the last 60 days — including mail you sent by hand. If Sent Mail cannot be read, a real send refuses to run rather than send blind. |
| Bounce suppression | `replies` marks hard bounces; bounced addresses are never reused. |
| Follow-up discipline | Max one per application, ≥5 business days later, ≤21 business days later, only when the employer was silent or auto-acked. Threaded on the original `Message-ID`. |
| Shared budget | Follow-ups count against the same daily cap as new applications. |

## Coverage, honestly

| Lane | Sources | HR email available? |
|---|---|---|
| email | Technopark, Infopark | yes — ~650 live postings |
| email | pan-India careers pages (`--render`) | only where `careers@` / `recruitment@` is published |
| portal | LinkedIn, Naukri, Instahyre, Hirist | no — apply in their UI |

The Kerala boards are the only place where listings *and* HR addresses come
together. A static pass over the 36-company pan-India registry finds zero
postings; headless rendering plus careers-link discovery recovers a handful
(Sify, RackBank, CtrlS, HackerRank). That is why the email lane alone cannot
sustain 30–40 applications a day — the portal lane has to run alongside it.

Numbers and method: [docs/scrapers.md](docs/scrapers.md).

### `alerts` — the digest without the site

Naukri's alert emails are structured enough to parse, and they carry the
posting date inside the job URL:

```
/jd/job-listings-server-administration-micro-labs-bengaluru-2-to-5-years-051226
                └── title ──┘└── company ──┘└ location ┘└ exp ┘└ DDMMYY ┘
```

So `alerts` reads your own inbox, extracts title, company, location, experience
band, salary and posting date, scores each posting against your profile, and
prints a digest filtered to the last fortnight and to roles asking ≤3 years:

```bash
./jobhunt.sh alerts
./jobhunt.sh alerts --max-age 7 --min-score 35
```

It stores nothing and sends nothing. Every row is a **portal application** —
Naukri alerts publish no HR address, so there is no email to send. This lane
exists to stop you opening the site just to find out what is new.

Because it only ever reads mail you already received, it makes no request to
Naukri's servers at all — the only connection is IMAP to your own Gmail.

### `speculative` — when nothing is advertising

Waiting for a perfect posting is why the email lane goes quiet: ~26 companies
ever scored as relevant and 23 of them have been contacted. The `speculative`
lane flips the question around — instead of *which posting matches my profile*,
it asks *which reachable companies actually run Linux infrastructure*.

A company qualifies when all of these hold:

- it publishes an HR address, and that address' domain plausibly matches its name
- its current postings score below the shortlist threshold (nothing matches)
- its job descriptions mention at least `--min-infra` (default 3) real
  infrastructure keywords — linux, aws, datacenter, kubernetes, ipmi, noc…
- it is not on the 60-day cooldown, not in the blocklist, and not your employer

```bash
./jobhunt.sh speculative --list              # who qualifies, compose nothing
./jobhunt.sh speculative --limit 30 --min-infra 4
```

Drafts go through the normal approve → send flow, so nothing leaves without you
reading it. Two rules keep it honest: the message says plainly that it is
speculative, and it only ever goes to a published `careers@`/`hr@` mailbox —
never to a named individual who happened to appear in a posting.

### `ingest` — recruiter posts with an address in them

Job posts on LinkedIn (and forums, WhatsApp groups, mailing lists) often carry
the mailbox directly: *"share your resume with hr@acme.com"*. That address is
published for exactly this purpose, so it is safe to apply to — unlike a guessed
name pattern. Nothing here touches LinkedIn; you copy the post text and this
turns it into a normal job.

```bash
./jobhunt.sh ingest posts.txt          # many posts, separated by ---
./jobhunt.sh ingest - --dry-run        # paste into stdin, store nothing
```

For each post it extracts the role (from `Role:`/`Job Title:` or a "hiring for…"
phrase), the company (from `Company:` or the address domain), every usable
address, the locations it recognises, and the experience band. Each one is
scored like any other job, so the off-profile ones never reach your queue.

Afterwards the usual flow applies — `queue`, `compose`, review, `approve`,
`send` — including the 60-day cooldown and the daily cap.

## Layout

```text
jobhunt/                 package
  db.py                  SQLite schema, upsert, migrations
  http.py                polite HTTP session (retries, UA, throttling)
  scrape_technopark.py   technopark.in JSON API
  scrape_infopark.py     infopark.in HTML board
  scrape_careers.py      pan-India registry, ATS handlers (Greenhouse/Lever/Ashby)
  scrape_careers_js.py   headless Chromium pass + careers-link discovery
  match.py               hard filters + scoring
  emails.py              address preference and junk filtering
  compose.py             .eml drafting, per-JD bullet selection
  profile.py             identity/resume config loader
  credentials.py         app-password loader (outside the repo)
  send.py                throttled SMTP, caps, dedupe
  mailbox.py             read-only IMAP
  replies.py             reply classification
  followup.py            eligibility, threading, business-day maths
  import_sent.py         backfill manual applications
  alerts.py              parse Naukri alert emails into a dated digest
  speculative.py         email infra companies with no matching posting
  posts.py               parse pasted recruiter posts into jobs
  verify.py              DNS checks for HR addresses
  cli.py                 command surface
  companies.json         pan-India company registry
templates/               one email body per role family
tests/                   unit tests, no network
docs/                    architecture, safety, scrapers
data/jobs.db             everything lives here (gitignored)
queue/                   generated .eml drafts (gitignored)
```

## Documentation

- [docs/architecture.md](docs/architecture.md) — data flow, module map, schema, design decisions
- [docs/safety.md](docs/safety.md) — every rate limit and duplicate guard, and why it exists
- [docs/scrapers.md](docs/scrapers.md) — what each source actually returns, measured

## License

MIT — see [LICENSE](LICENSE).

The software is provided as-is. You are responsible for complying with the terms
of service of any site you point it at, and with anti-spam law in your
jurisdiction.
