# Safety model

Cold-emailing recruiters at volume has two failure modes: your address gets
filtered, or your domain gets reported. Both are permanent and both are caused
by the same thing — looking like a machine. Every guard below exists to avoid
that, not to satisfy a compliance checklist.

The rule of thumb: **the tool should be indistinguishable from a careful person
sending twenty emails a day by hand.**

## Volume

| Guard | Value | Where |
|---|---|---|
| Daily cap, days 1–7 | 12 | `send.WARMUP_CAPS` |
| Daily cap, days 8–14 | 22 | `send.WARMUP_CAPS` |
| Daily cap, day 15+ | 35 | `send.WARMUP_CAPS` |
| Manual override | `--cap N` | `cli.py` |

The cap is measured from `meta.first_send_date`, so it counts from the day the
address started cold-emailing, not from installation. A brand-new Gmail account
pushing 35 identical emails on day one is the exact signature filters look for;
ramping up over two weeks is not.

`--cap` exists because Gmail's real outbound limit is around 500/day, so 21 is
safe — but it is a deliberate override, not a default.

## Timing

| Guard | Value | Where |
|---|---|---|
| Business window | Mon–Fri, 10:00–17:59 IST | `send.SEND_WINDOW` |
| Gap between messages | 90–150 s, randomised | `send.MIN_GAP`, `MAX_GAP` |
| Gap across processes | enforced from the last actual send | `send._wait_for_gap` |

The cross-process part matters. An early version enforced the gap inside a
single send loop, so a batch that ended at 14:59 and a follow-up run started at
15:00 produced two emails seconds apart. `_wait_for_gap` now reads the most
recent send timestamp from the database — including follow-ups — and sleeps
before the next message regardless of which command is running.

## Duplicates

| Guard | Value | Where |
|---|---|---|
| Company cooldown | 60 days, any role | `send.COMPANY_COOLDOWN_DAYS` |
| Sent-folder dedupe | address **and** domain, 60 days | `mailbox.recipients_sent_within` |
| Refuse to send blind | hard error | `send.send` |
| Follow-ups | max 1 per application | `followup` |

Before a real send, the tool reads `[Gmail]/Sent Mail` and skips any recipient
contacted in the last 60 days. This catches mail sent by hand, from a phone, or
from the Gmail web UI — which is how the same company once received two
applications in seven hours.

If the Sent folder cannot be read (IMAP down, credentials revoked, network
filtered), a real send **aborts**. Sending without the dedupe check is worse
than not sending at all.

Domain matching matters too: `careers@acme.com` and `hr@acme.com` are the same
company. The dedupe compares the domain as well as the exact address.

## Human gate

`compose` writes `.eml` drafts to `queue/`. `approve` sets `status = approved`.
Only `approved` rows are eligible for `send`. There is no path from scrape to
send that skips the approval step, and `send` without `--go` is a dry run that
prints what it would do.

The gate exists because generated prose occasionally reads badly — a raw board
title like `TECHNICAL SUPPORT ENGINEER- MALE & FEMALE` in the subject line, or a
seniority mismatch. `compose.clean_title()` strips common board noise, but the
approval step is the real backstop.

## Replies and bounces

`replies` classifies every sent application:

| Verdict | Meaning | Effect |
|---|---|---|
| `replied` | a human wrote back | never follow up |
| `auto-ack` | "thank you for applying" machinery | eligible for one follow-up |
| `bounced` | delivery failure | address suppressed permanently |
| `silent` | nothing came back | eligible for one follow-up |

Hard bounces are the important one. A bounced address means the mailbox does not
exist; retrying it repeatedly is how senders get flagged. `verify` also
DNS-checks HR addresses and suppresses dead domains, but it falls back through
`dnspython` → `nslookup`/`host` → `socket.gethostbyname`, and aborts rather than
suppressing everything if DNS itself looks broken.

## Follow-ups

| Rule | Value |
|---|---|
| Minimum wait | 5 business days |
| Maximum age | 21 business days |
| Per application | 1 |
| Eligible statuses | `silent`, `auto-ack` only |
| Threading | `In-Reply-To` + `References` on the stored `Message-ID` |
| Subject | `Re: <original subject>` |
| Budget | shares the daily cap with new applications |

Both bounds matter. Five business days is the polite minimum; after twenty-one
the role is usually filled and a follow-up reads as not paying attention.

Threading matters as much as timing. A follow-up that arrives as a new cold
email is worse than no follow-up; threaded under the original application it
reads as persistence.

## What the tool will not do

- Scrape LinkedIn, Naukri, Instahyre or Hirist (terms of service, account risk).
- Guess recruiter personal addresses from name patterns.
- Send to `noreply@`, `postmaster@`, `abuse@`, `webmaster@`.
- Contact your current employer — put them in `exclude.local.txt`, which is
  gitignored so the published `exclude.txt` stays a clean example.
- Send a speculative message to a named individual; speculative mail only goes
  to a published `careers@` / `hr@` mailbox whose domain matches the company.
- Send two emails to the same company within 60 days, for any reason.
- Run without a human approving the wording.

## If you are adapting this

The numbers are tuned for one person sending from one Gmail account to Indian
IT recruiters. If you change the volume, change the warm-up curve with it — the
caps are a proxy for "how much does this look like a person", and that is the
only thing that actually matters.
