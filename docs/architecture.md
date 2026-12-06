# Architecture

A short tour of how the pipeline is put together and why it is split this way.

## Design constraints

Three constraints shaped everything else:

1. **A wrong email cannot be unsent.** Every stage that could produce an email
   must be reversible up to the moment of sending. That is why `compose` writes
   files, `approve` writes a status, and `send` is a dry run by default.
2. **The tool must know your real history.** A pipeline that only sees its own
   sends will happily re-apply to a company you emailed by hand last week. So
   the Gmail Sent folder is a first-class input.
3. **Sending identity is configuration.** Name, phone, notice period and resume
   paths live in `profile.toml`, never in source. The repository is publishable
   and the tool is reusable.

## Data flow

```text
                     ┌──────────────┐
 technopark.in ─────▶│              │
 infopark.in   ─────▶│   scrape_*   │──▶ jobs table (dedup on source+job_id)
 careers pages ─────▶│              │
                     └──────────────┘
                              │
                              ▼
                     ┌──────────────┐
                     │    match     │  hard filters → 0-100 score
                     └──────────────┘
                              │  score, match_reason, status=shortlisted
                              ▼
                     ┌──────────────┐
                     │   compose    │  template + JD-specific bullets + resume
                     └──────────────┘
                              │  applications row, status=draft
                              ▼
                     ┌──────────────┐
                     │   approve    │  status=approved  (human gate)
                     └──────────────┘
                              │
                              ▼
                     ┌──────────────┐        ┌──────────────────┐
                     │     send     │◀───────│ Gmail Sent Mail  │  dedupe read
                     └──────────────┘        └──────────────────┘
                              │  status=sent, message_id stored
                              ▼
                     ┌──────────────┐        ┌──────────────────┐
                     │   replies    │◀───────│ Gmail INBOX      │  classify
                     └──────────────┘        └──────────────────┘
                              │  reply_status = replied | auto-ack | bounced | silent
                              ▼
                     ┌──────────────┐
                     │   followup   │  ≤1 per app, ≥5 business days, silent only
                     └──────────────┘
```

## Module map

| Module | Responsibility | Depends on |
|---|---|---|
| `db.py` | Schema, connection, upsert, migrations | — |
| `http.py` | Shared `requests.Session` with retries, UA, polite delay | — |
| `scrape_technopark.py` | technopark.in JSON API | `db`, `http`, `emails` |
| `scrape_infopark.py` | infopark.in HTML board | `db`, `http`, `emails` |
| `scrape_careers.py` | Registry-driven careers pages, ATS handlers | `db`, `http`, `emails` |
| `scrape_careers_js.py` | Headless Chromium pass, careers-link discovery, row extractor | `db`, Playwright |
| `emails.py` | Address extraction, preference ranking, junk rejection | — |
| `match.py` | Hard filters, scoring | `db` |
| `compose.py` | Template selection, bullet selection, `.eml` assembly | `db`, `emails`, `profile` |
| `profile.py` | Loads `profile.toml`, exposes identity + resume mapping | — |
| `credentials.py` | Loads the Gmail app password from outside the repo | — |
| `send.py` | Caps, window, gaps, dedupe, SMTP | `db`, `mailbox`, `profile` |
| `mailbox.py` | Read-only IMAP, reconnect/backoff, reply classification | `credentials` |
| `replies.py` | Applies classifications to `applications` | `db`, `mailbox` |
| `followup.py` | Eligibility, business-day maths, threading | `db`, `send`, `profile` |
| `import_sent.py` | Backfills hand-sent applications from Sent Mail | `db`, `mailbox` |
| `verify.py` | DNS checks; suppresses dead domains | `db` |
| `cli.py` | Argument parsing and command dispatch | everything |

The dependency graph is a DAG with one deliberate exception: `send` and
`followup` both import from each other's neighbourhood (`followup` reuses
`send`'s throttling helpers). That keeps the rate-limiting logic in one place
rather than two copies that drift.

## Schema

```sql
jobs (
  id, source, source_job_id, title, company, company_key,
  hr_emails, apply_url, location, jd_text, posted_at, closes_at,
  is_walk_in, walk_in_window, first_seen, last_seen,
  score, match_reason, status,
  UNIQUE (source, source_job_id)
)

companies (
  id, company_key UNIQUE, display_name, domain,
  contact_count, last_contacted
)

applications (
  id, job_id, template, resume_variant, to_addr, subject, body,
  message_id,
  status,            -- draft | approved | sent | replied | bounced | skipped
  created_at, sent_at, followup_sent_at,
  reply_status,      -- silent | auto-ack | replied | bounced
  reply_evidence, reply_checked_at,
  notes
)

meta (key PRIMARY KEY, value)   -- first_send_date and other counters
```

`jobs` is keyed on `(source, source_job_id)` so re-scraping updates rather than
duplicates. `applications.message_id` is what makes threaded follow-ups
possible: it is stored at send time and reused in `In-Reply-To` / `References`.

Migrations live in `db.connect()` as a list of `ALTER TABLE` statements applied
idempotently. Adding a column means appending to `_MIGRATIONS`; there is no
separate migration tool and no version table.

## Why the pipeline is a set of commands, not a daemon

A daemon would be easier to write and much worse to trust. Each command prints
what it would do, writes nothing until it is sure, and can be inspected
afterwards — `queue`, `show`, `stats` and the `.eml` drafts in `queue/` are all
read paths.

That also means an interrupted run is harmless: the database is the state, and
every command is safe to re-run.

## Bullet selection

`compose.select_bullets()` reads the job description, scores each resume bullet
by how many of its keywords appear in that JD, and picks the top 3–4. Two
applications for two different roles therefore do not read identically, without
any LLM involved — the bullets are the candidate's own, verified claims.

This is the one place where the tool adds genuine value over copy-paste. It is
also why the resume bullet list is a data structure in `compose.py` rather than
prose in a template.

## Follow-up threading

`followup` sends `Re: <original subject>` with `In-Reply-To` and `References`
set to the stored `Message-ID`, so it appears in the same conversation as the
application rather than arriving as a new cold email. If the original
`Message-ID` is missing (imported manual applications often lack it), the
follow-up is still sent but without threading headers — the alternative would be
skipping the follow-up entirely for the applications most likely to need one.

## Testing

`tests/` covers the pure functions: scoring and hard filters, HR-address
filtering, business-day arithmetic, subject cleaning, legal-suffix stripping.
Nothing in the test suite touches the network, Gmail, or the database on disk.
