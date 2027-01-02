# CLAUDE.md — GladCodes

Permanent rules for anyone (human or Claude) working on this repo. These are
not suggestions — they encode decisions that were deliberate and should not
be silently "cleaned up".

## What this is

GladCodes (glad.codes) is a single Flask app serving a public building-in-public
site, a public metrics dashboard, and a hidden custom CMS at `/gc-admin/`.
No separate frontend build, no Node.js at runtime — Namecheap shared hosting
runs this only through Passenger (`passenger_wsgi.py`).

## Hard rules — do not violate

- **Never link `/gc-admin/` from any public template, nav, footer, sitemap,
  or robots "allow" rule.** It is discovered by URL only. Every response
  under `/gc-admin/` gets `X-Robots-Tag: noindex, nofollow` (see
  `app.py::add_admin_noindex_header`) and its templates carry
  `<meta name="robots" content="noindex,nofollow">`.
- **Silent-redirect auth rule.** If the JWT cookie is missing, invalid, or
  expired, redirect to the login page with no message, no flash, no query
  param explaining why. The login page itself gives no hints about why the
  visitor landed there (no "session expired", no branding beyond a plain
  form). This is deliberate: never leak that an admin panel exists or why
  a request was rejected. The one thing kept is *where* a signed-out GET was
  going (e.g. a tapped notification's page): an HttpOnly `gc_next` cookie
  (15 min, never a query param), used once by `mfa.after_sign_in_url` and
  only if it's an admin path.
- **No Node.js, no JS build step, ever.** Interactivity is vanilla JS.
  Charts are Chart.js loaded from CDN. Icons are Lucide from CDN. If a task
  seems to need a bundler, find a CDN-script way to do it instead.
- **All DB access goes through `database/db.py`.** Parameterized queries
  only — never string-format SQL. No ORM.
- **Never `DROP DATABASE`.** `database/schema.sql` only ever uses
  `CREATE TABLE IF NOT EXISTS` plus idempotent seed inserts guarded by
  `WHERE NOT EXISTS (...)`. Re-running the file must be safe.
- **Secrets only in `.env`**, never in code, templates, or committed files.
  `.env.example` documents every variable with no real values.
- Markdown → HTML for journal posts is always sanitized with `bleach`
  before rendering. Never render raw Markdown output directly.
- CSRF protection is required on every admin POST. Upload endpoints
  validate file type and size before touching disk; uploaded files get
  randomized filenames.
- GitHub API calls must degrade gracefully: on any failure (rate limit,
  timeout, network error), hide the GitHub section — never break the page.
  Responses are cached (`github_cache` table, 15 minute TTL) so a page load
  never blocks on GitHub.

## Design tokens (don't reinvent these)

- Fonts: Space Grotesk 600/700 (headings/hero), Inter 400/500/600
  (body/UI), Caveat (script accent lines only) — all via Google Fonts CDN
  with `display=swap`.
- Palette (CSS variables, one tokens file):
  `--aqua:#85CED1` (Pantone Aqua Splash, the signature colour)
  `--aqua-soft:#D3EEEE` `--navy:#1A2E44` `--accent` (same dark blue) `--ocean:#2B74A6`
  `--sand:#FBF3E2` `--cream:#FFFDF8` `--card:#FFFFFF`
  `--success:#3BA55D` `--warn:#E7A93C`
- **Beach look, never dark** (by request, public site and admin): aqua water
  and white sand. No navy or dark sections. Aqua is a background only: put
  navy text on it, never white; buttons, links and accents are dark blue
  (`--accent`), never green. Only the home
  hero ends in the `--shore` wave (base.css); inner pages have a short,
  straight aqua header (by request, Jan 2027). The footer keeps its own wave.
  One exception, by request (Dec 2026): the **admin menu** (sidebar and phone
  drawer) is navy with white text, like WordPress's dark menu, and the current
  page is marked in aqua. Admin pages themselves stay light.
- Cards: soft shadows, 12–16px radius.
- Public pages have **no scroll reveals, count-ups or entrance animations**
  (by request, Jan 2027): content must show without JavaScript and nothing
  may start hidden. Small hover effects and the About map stay. Respect
  `prefers-reduced-motion` (no hover lifts when set).
- Positioning: every page should quietly answer "why hire Glad" — software
  engineer, TPM, MBA-MIS, founder who ships, community leader.

## Local dev (PowerShell only — this is a Windows machine)

No `&&`, no `source`. Use:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env   # then fill in real values
flask run
```

## Deploy (Namecheap / cPanel)

- SSH: port 21098, user `gladcodes`, key `~/.ssh/id_ed25519_gladcodes`
  (`ssh -i ~/.ssh/id_ed25519_gladcodes -o IdentitiesOnly=yes -p 21098 gladcodes@glad.codes`).
  Repo lives at `~/gladcodes_app` (= the Passenger app root). Server Python
  is **3.9** (`~/virtualenv/gladcodes_app/3.9/`), so no 3.10+ syntax
  (`X | None`, `match`). Deploying over SSH = `git pull --ff-only`, pip
  install into that venv, `touch tmp/restart.txt` — the same tasks
  `.cpanel.yml` runs.
- cPanel Git Version Control clone → cPanel "Setup Python App"
  (application root `gladcodes_app`, application URL `/`, startup file
  `passenger_wsgi.py`) → set env vars in the app panel → in the app's venv,
  `pip install -r requirements.txt` → `python create_admin.py <username>`
  on the server.
- To restart after a deploy: touch `~/gladcodes_app/tmp/restart.txt`
  (or use the cPanel "Restart" button, which does the same thing).
- **Routine deploy = push, then cPanel Git Version Control → Update from
  Remote → Deploy HEAD Commit.** `.cpanel.yml` pip-installs requirements
  into the app's virtualenv, (re)installs the reminder cron line, and
  touches `tmp/restart.txt`. On restart `passenger_wsgi.py` runs
  `database/schema.sql` (it's idempotent) and creates push keys if
  missing — so schema changes need no manual import. Keep it that way:
  anything a deploy needs should be automated here, not a manual step.
- Why the app does setup itself instead of the deploy shell or cron: env
  vars set in the cPanel Python App panel (DB password, etc.) are only
  visible to Passenger, not to `.cpanel.yml` tasks or cron. So the
  reminder cron job just `curl`s `/gc-admin/reminders/tick` (auth-exempt,
  always 204, sends only already-due notifications, each at most once a day
  via the `reminder_sends` table).
- **Notifications** (by request, Dec 2026; rules in `services/reminders.py`,
  settings on Settings → Notifications, stored as JSON in
  `checkin_app_state.reminder_settings`, defaults filled by `normalize`):
  "ready" ones when Claude Duet saves today's devotion or trivia
  (`mcp_server.call_tool` → `reminders.notify_ready`, never raises; held
  during quiet hours, 22:00-06:00 by default, and sent by the first tick
  after), and timed ones with editable times: morning/evening prayer (morning can open Prayer Cards' Pray mode instead,
  `"open": "cards"`, `reminders.OPEN_OPTIONS`),
  declarations (07:00, by request Jan 2027; skipped once "I read them" is ticked
  or the list is empty, the tick passes `declared`; opens My dashboard `#declarations`),
  water (several times; skipped when on track for 8 glasses), medicines
  (skipped when every due dose is taken; as-needed never counts), breakfast,
  lunch, dinner, emotions, growth & learnings, praise report (21:15, skipped once today has one or the
  grateful box is filled; the tick passes today's count like it does
  `medicine_left`; Settings → Notifications picks what a tap opens:
  the Praise report page or a new Claude chat, `reminders.CLAUDE_URL`, stored
  as `"open"` in its settings; the service worker opens any URL outside the
  admin scope in a new window, never the admin one). A time is due for an hour
  after it (stale ones don't send after a missed tick) and is skipped once
  that thing is logged today. Each send is claimed by `INSERT IGNORE` into
  `reminder_sends (send_date, kind)`; kinds are `devotion_ready`,
  `trivia_ready` or `<key>@HH:MM`. The old fixed morning/evening and
  `CHECKIN_TRIVIA_HOUR` nudges are gone (`reminder_last_sent` /
  `trivia_last_sent` columns stay, unused).
- Passenger is the **only** way Python runs here — there is no standalone
  `python app.py` server in production.

## Database

- Names are verbatim and must never be changed casually: DB
  `gladcodes_maindb`, user `gladcodes_admn`, host `localhost`.
- Password lives only in `.env` (`DB_PASSWORD`) — never hardcode it.

## GitHub cache pattern

`services/github.py` checks `github_cache` (keyed by `cache_key`, e.g.
`profile:<username>`) before calling the GitHub API. A row older than
`GITHUB_CACHE_TTL_SECONDS` (15 minutes) is treated as stale. On any API failure,
return `None`/`[]` and let the caller hide the section — never raise up
into a page render.

A push clears the cache at once: GitHub calls the webhook `POST /hooks/github`
(`blueprints/api/hooks.py`, its own `hooks_bp` because `api_bp` prefixes
`/api/v1`), which checks `X-Hub-Signature-256` against `GITHUB_WEBHOOK_SECRET`
and deletes the `profile:%`, `activity:%` and `stats:%` rows. No CSRF or
login (the HMAC is the protection); an unsigned, wrongly signed or GET
request, or no secret set, gets an empty 404 so it doesn't reveal itself.
Never link it or add it to the sitemap.

**Live counters** ("The numbers behind the building", home + /dashboard):
`services/stats.get_live_stats()` reads `stat_counters` for label, suffix
and order, then calculates the value by label (case-insensitive): "project"
= in_progress + experimental projects, "journal" = published posts,
"commit" / "streak" = `github.get_contribution_stats()` (GraphQL, needs
`GITHUB_TOKEN`; commits in the last 12 months incl. private-repo count, by
request Jan 2027, so it doesn't reset on Jan 1; the key is still named
`commits_this_year`; streak
from the past year's calendar so it survives New Year, counting from
yesterday when today has nothing yet, `compute_streak`, cached as
`stats:<username>`). When GitHub returns None the stored values are shown;
other labels are shown as stored. Page tests patch `routes.get_live_stats`.

**Sample chart data is never shown as real.** `metrics.SAMPLE_SERIES` mirrors
the chart_metrics seed numbers; `has_real_data()` is False while a series
holds only those. /dashboard hides such charts; the home bento's big tile
shows GitHub pushes per week instead of sample coding hours (no tile if
GitHub is down too). Entering real numbers in admin brings them back.

## Phase 2

Tutorials, Videos, Instagram/Reels, and the PDF library are fully built
(admin editors + public pages). Only the API keys panel remains a "Coming
soon" admin-nav stub with no table of its own — there's no real API surface
yet to gate access to (`blueprints/api/` is still just stubs).

- **Tutorials**: same shape as Journal (Markdown + live preview, slug,
  cover image, draft/published), plus `series_name` for grouping. Public at
  `/tutorials` (filterable by series) and `/tutorials/<slug>` (shows a
  "more in this series" list). Code/terminal snippets use ordinary fenced
  Markdown code blocks — no syntax highlighting, just distinct dark
  monospace styling via the same `.prose pre/code` rules as Journal.
- **Videos**: a `simple_crud` resource (title, YouTube URL, description,
  date, sort order). Public at `/videos`. `services/content.youtube_embed_url()`
  (exposed as the `|youtube_embed` Jinja filter) turns any common YouTube
  URL shape into an embeddable `/embed/<id>` URL.
- **Instagram/Reels**: also a `simple_crud` resource. `embed_code` is
  rendered with `|safe`, **not** bleach-sanitized — sanitizing would strip
  the `<script>` tag Instagram's own embed snippet needs to actually
  render. Safe because only the authenticated admin can write this field
  (unlike Journal/Tutorial Markdown, which is sanitized as defense in
  depth even though it's also admin-only). Folded into the `/videos` page
  as a second section per its own request, not a separate `/instagram` page.
- **PDF library**: bespoke editor (`blueprints/admin/pdf_library.py`,
  reuses `uploads.save_resume_pdf` for validation) since `simple_crud`
  doesn't support file uploads. Public list lives on `/resources`
  (replacing its old placeholder). `is_product`+`price` items show a price
  tag and link to `/contact` instead of a real purchase flow — no payment
  integration yet, so "interested? send a message" is the actual CTA.

## Where the spec is silent (choices made and why)

- DB helper lives at `database/db.py` (not `services/db.py`) so it sits
  next to `schema.sql` — one place for everything database-related.
- `app.py` both defines `create_app()` (factory, used by tests/dev) and
  instantiates a module-level `app` so `passenger_wsgi.py` can do the
  literal `from app import app as application` the spec asked for.
- Blueprint template folders are namespaced (`templates/public/`,
  `templates/admin/`) to keep admin and public markup from ever
  accidentally sharing a template file.
- The build order's step 4 only named "the home-page dashboard teaser", but
  three home-page sections (Currently Learning, Toolbox, Community) were
  never assigned to any explicit step. They're simple DB-driven lists with
  no backend dependency (unlike the dashboard/GitHub/newsletter sections,
  which need Chart.js, an external API, and a capture endpoint
  respectively), so they were folded into step 4 to bring the home page to
  full completeness before moving on to auth/admin work.
- Chart data passed to templates is always shaped `{"labels": [...], "data": [...]}`,
  never `{"values": [...]}`. Jinja's `foo.values` resolves to Python's
  `dict.values()` bound method before it falls back to `foo["values"]`, so a
  `values` key silently renders a function object instead of the data —
  this broke the dashboard once already. Keep the same `data`-keyed shape
  for the GitHub commit-activity series when it lands in step 5.
- CSRF uses the double-submit-cookie pattern (`blueprints/admin/csrf.py`),
  not Flask-WTF's session-token approach — there's no server-side session
  to hang a token on, since auth is a stateless JWT cookie. A random token
  is set as a (non-HttpOnly) cookie and must be echoed back as a hidden
  `csrf_token` form field; a forged cross-site POST can't read the cookie
  to produce a matching field value. Every admin form needs that hidden
  field or its POST gets a flat 400.
- `blueprints/admin/simple_crud.py` is one generic, whitelisted CRUD engine
  covering flat sort_order-based tables (timeline, projects, learning,
  toolbox, community, links, stats) instead of one near-identical route
  file per table. `resource` (the URL segment) is only ever used as a
  `RESOURCES` dict lookup key — never concatenated into SQL — so the
  dynamic table/column names in its generated SQL can't be
  attacker-influenced even though they aren't parameterized (SQL can't
  parameterize identifiers, only values). Add new simple flat-table
  editors here before writing a bespoke route file.
- `database/db.utc_now()` is the one place the app writes "now" to a
  DATETIME column from Python — use it instead of MySQL's `NOW()` (server
  local time; see the GitHub cache pattern above for why that broke
  things) whenever the app, not the DB, decides the timestamp (e.g.
  journal `published_at`, NOW card `updated_at`).
- The `skills` table (resume page) follows the exact same flat
  category+sort_order grouping pattern as `timeline_milestones`
  (grouped by month): one row per skill, grouped by `category` in
  sort_order/first-appearance order at render time. Adding a brand-new
  category is just adding a skill row with a new category name via the
  `skills` simple_crud resource; a category disappears once its last
  skill is deleted. No separate categories table.
- The contact form (`/contact`) sends mail via Python's stdlib
  `smtplib`/`email`, not a paid transactional-email API — the
  production host is cPanel shared hosting, where Exim already accepts
  local unauthenticated submission on `localhost:25` for the account's
  domains, so no external service or API key is needed by default.
  `services/mail.py`'s `send_contact_email()` is configurable via
  `SMTP_HOST`/`SMTP_PORT`/`SMTP_USER`/`SMTP_PASSWORD` env vars for hosts
  that require authenticated submission instead, and always returns
  `False` on any failure (now logged) rather than raising. Messages go to
  the admin Settings "Contact email" (`site_settings.contact_email`);
  `MAIL_TO` is only a fallback when that's empty (a stale server
  MAIL_TO on gladcodes.com, a domain that doesn't exist, used to override
  it and Exim 550'd every message) — the route shows a
  friendly error, never a crash. The form also carries a simple
  honeypot field (`company`, absolutely positioned off-screen); a
  filled honeypot silently "succeeds" without sending mail rather than
  telling the bot it was caught.
- The private daily check-in (`blueprints/admin/checkin.py`,
  `daily_checkins` table) is one input page per section (`checkin.SECTIONS`):
  Prayers `/gc-admin/prayer`, Devotions `/devotion`, My emotions `/emotions`, Nutrition `/food`, Body `/body`, Medications `/medicine`, Learnings `/learnings`. Login (and
  the installed app, and reminder taps) land on My dashboard, whose Today
  strip is a row of shortcut tiles to each page — the point is to make
  the site the first thing opened each morning instead of social media.
  `/gc-admin/today` only redirects to My dashboard now. Opening `/gc-admin/` from
  outside the admin (typed, bookmarked, remembered sign-in) also lands on My
  dashboard; only arriving from an admin page (same-origin referrer, e.g. the
  sidebar's Site dashboard link) shows the site dashboard. Mood, meds,
  gratitude, etc. are personal: nothing in `blueprints/public` ever reads
  this table. "Today" is the calendar day in the timezone the browser
  last reported (`checkin_app_state.local_timezone`, sent with check-in
  saves and push subscribes), falling back to `LOCAL_TIMEZONE`; `tzdata` is in requirements because Windows
  dev machines have no system tz database for `zoneinfo`.
- The public dashboard's GitHub chart (`services/github.get_weekly_activity`)
  counts **pushes**, not commits, from the public events feed — GitHub
  removed commit counts from PushEvent payloads in 2025. Same
  `{"labels", "data"}` shape and `github_cache` pattern as everything else.
- The admin is an installable PWA ("Today", start URL `/gc-admin/me`; its
  manifest `id` stays `/gc-admin/today` so installed copies stay one app)
  with Web Push reminders, modeled on Secret Santa's setup. To keep the
  admin URL secret, **nothing PWA-related lives in `/static/`**: the
  manifest and service worker are routes in `blueprints/admin/app_shell.py`
  (`/gc-admin/manifest.webmanifest`, `/gc-admin/sw.js`). The push on/off
  switch and "Send test notification" are on **Settings → Notifications**
  `/gc-admin/notifications` (`notifications.html`, inline JS; by request):
  a "This device" checklist (permission, background script, signed up), the
  subscribed devices, and per-device test results from `push.deliver`
  (sent / expired = removed / rejected 401-403 = made with another key /
  error). Opening the page on a phone whose subscription was made with a
  different VAPID key unsubscribes and resubscribes it (`sameKey`): such a
  subscription is refused forever and was why tests never arrived. My
  dashboard's App & reminders keeps only Install + a link there. The `<link rel="manifest">` and SW
  registration are in `_shell.html` (authenticated pages), never
  `base_admin.html`, so the login page stays bare. Manifest + SW are the
  auth-exempt admin endpoints besides login and the reminder tick (`routes.PUBLIC_ENDPOINTS`)
  so installs and background SW updates survive JWT expiry. The SW has no
  fetch handler/offline cache on purpose — admin pages must always be live.
  An **install pop-up** like Secret Santa's (by request): `_shell.html` catches
  `beforeinstallprompt` in `<head>` (it fires once per load, often before the
  body) into `window.gcInstall`, and a bottom banner offers Install / Not now
  (snoozed 14 days per device, `gc-install-later`); iPhone gets the Share hint.
  My dashboard's Install button uses the same `gcInstall.prompt()`.
  Tapping a notification opens its own page (`data.url`): the SW focuses the
  open window and `navigate()`s it, and since that rejects for windows it
  doesn't control, it also posts `{type: "open-url"}`, which `_shell.html`
  follows (admin paths only); no open window = `openWindow`.
  App icons (`static/icons/app-192/512.png`, `apple-touch-icon.png`) are
  Glad's own <G/C> artwork (stencil-cut letters, #318182 slash) on a navy
  square, mark at 72% width so it survives the maskable circle crop. The
  notification `badge` (`badge-96.png`) is the same mark in white on
  transparent: Android draws badges from alpha only, so a full-square icon
  shows as a white blob. All four were colour-keyed from Glad's artwork JPG
  (its checkerboard is baked in), not from the site's SVG `logo_mark` redraw.
- `url_for('static', ...)` appends `?v=<mtime>` (`app.py::static_cache_bust`)
  so deploys aren't masked by browser-cached CSS/JS.
- **Authenticator (MFA)**, by request asked only on a device never seen
  before (`services/mfa.py`, `services/totp.py` stdlib RFC 6238,
  `blueprints/admin/mfa.py`). Switched on at Sign-in & devices
  `/gc-admin/security` (QR via qrcodejs from cdnjs, 10 one-time backup codes,
  SHA-256 hashed). A passed code makes the browser a trusted device
  (`gc_device` HttpOnly cookie, hashed in `trusted_devices`, 1 year from last
  use). `routes.require_auth` goes through `mfa.current_admin()`: sessions
  issued *before* MFA was turned on get their device registered
  automatically (so the already-signed-in phone is never asked); a newer
  session without a trusted device, or a removed device, is silently sent to
  login. After a correct password on an untrusted device only a 5-minute
  `gc_mfa` token is issued (`purpose: "mfa"`, never accepted as a session by
  `verify_token`); `/gc-admin/login/verify` takes the code. The OAuth
  approval page asks for the code too when needed. Failed sign-ins and codes
  share the DB `login_attempts` limit (5/IP, 20/username per 15 min), since
  Passenger workers don't share memory. Tests that hand-make a session call
  `tests/mfa_stub.py` in `setUpModule`.
- Login has a "Remember this device" checkbox: a `REMEMBER_DEVICE_DAYS`
  (30) JWT instead of the default 30 minutes, so the installed Today app
  and reminder taps don't bounce to login. "Sign out of all devices"
  (Sign-in & devices) revokes them: it sets `admin_users.sessions_valid_after`,
  `mfa.session_state` refuses sessions issued before it (OAuth connector
  tokens are separate), and the pressing browser gets a fresh cookie. The checkbox
  is plain text with no branding, consistent with the bare login page.
- Auto-generated VAPID keys live in `checkin_app_state` (a deliberate,
  narrow exception to "secrets only in .env": they're created by the app,
  not by a person, and panel env vars can't be written programmatically).
  Never put them — or anything private — in `site_settings`, whose rows go
  to every public template as `settings`. Env `VAPID_*` vars override.
- **Personal area is separate from the website CMS.** Menu order (by
  request, Dec 2026): View site, My dashboard (`/gc-admin/me`, top level),
  <year> Planner (`/gc-admin/planner`, top level), then groups Faith (Prayers, Prayer Cards, Devotions, Declarations, Praise report, His Promises), Wellbeing (Mental, Nutrition, Body,
  Medications), Growth (Trivia, Learnings, App ideas), Jobs (Applications;
  its own group by request, Dec 14 2026), Financials
  (Financial dashboard, Ledgers), Settings (Dashboard settings, Sign-in &
  devices, Connectors, Deployments), then Website (Site dashboard `/gc-admin/` + all site
  editors, unchanged). **Connectors** is one page `/gc-admin/connectors`
  (`connectors.html`): every connector is a `<details>` card with a status
  pill; add new connectors there as cards. `/connectors/claude` and
  `/connectors/phone` only redirect to `#claude` / `#phone`, which opens that
  card. "View site"
  sits above all groups (by request: never scrolled to). Each group header is
  a `<details>` that opens and closes (like WordPress): all open without JS;
  the inline script in `_shell.html` opens the current page's group and
  restores the rest per device (`localStorage` `gc-nav-open`). An open group's
  links sit on a lighter panel.
- Input pages **autosave** (the page's form POSTed with `X-Requested-With:
  fetch` on every change; `<noscript>` Save fallback) and each saves ONLY
  its own section's columns (`save_checkin(day, section["fields"])`), so
  one page can never blank another's boxes. Medicine doses save per
  checkbox via `/gc-admin/today/dose`. `medications` is a `simple_crud`
  resource; `doses_per_day` (1–8) = number of checkboxes; `frequency`
  daily / every_other_day / weekly (weekday of `start_date`) / as_needed.
- Sleep and Instagram time are **never typed in** — phone automations POST
  to `/gc-admin/track/sleep` and `/gc-admin/track/app` with
  `Authorization: Bearer <checkin_app_state.ingest_token>` (shown on
  the Connectors page's Phone tracking card). Those two endpoints skip JWT + CSRF (`routes.TOKEN_ENDPOINTS`)
  and 404 on a bad token. They write `sleep_logs` / `app_sessions`, not
  `daily_checkins`, so an early sleep upload doesn't count as checked in.
- Period tracking = the `period_day` checkbox; runs of days (bridging one
  forgotten day) become periods in `services/tracking.periods_from_days`,
  with average cycle + predicted next start on My dashboard.
- App ideas are a standalone list (`app_ideas` simple_crud resource,
  Growth nav), not a daily question; the old `daily_checkins.app_ideas`
  column is kept but unused (schema.sql copied its contents over once).
  The daily "What did you learn today?" answer is `daily_checkins.learnings`.
- `simple_crud` resources can set `"group_by": "<column>"` (skills use
  `category`): the admin list shows one card grid per group under a
  heading, in first-appearance sort_order (same as the public page), with
  a "+ Add to <group>" link that pre-fills the column. Drag-reorder works
  within a group; a drop saves the order of every card on the page so
  sort_order stays one sequence. New rows in grouped resources get
  `MAX(sort_order)+1`, so adding one never jumps its group to the top.
- Every admin page except My dashboard and the site dashboard shows a **Back**
  button (`_shell.html` `before_content` block, `routes.back_url()`). It
  goes to the page's *parent* (edit/create → its list, personal pages →
  My dashboard, `<x>_edit/_new` → `<x>_index`, else site dashboard), never
  `history.back()`: that lands on just-saved forms, and the installed app
  has no browser back button. Sidebar "View site" opens `/` in a new tab
  (admin may link to the public site, never the reverse).
- **Home** (redesigned by request, Jan 2027, "personal, not an AI
  template"): hero = headline, intro, buttons and the "Right now" card
  (no "Goal this week", which stays private), then the /about world map
  cropped to the Pacific as the main visual (`routes.HERO_STOPS`: Manila,
  Japan, Hong Kong, Los Angeles; static SVG, no JS). Then the numbers bento
  (real numbers in the HTML; "Currently learning" a plain list, no
  percentages), the timeline (CSS sticky title; descriptions keep their line
  breaks, `white-space: pre-line`), projects and journal as plain lists
  (`_macros.project_row` / `journal_row`), communities as plain text links,
  one CTA. The old GSAP `home-motion.js` and `animations.js` were removed:
  GSAP's entrance hid the hero text and it sometimes never came back. Don't
  add JS entrance or scroll effects back. toolbox_items is not shown on any
  public page (its admin editor still exists). No eyebrow meta-labels.
- Public header is the floating glass pill (`base.css` `.nav`, a
  `<header>`; kept by request, Jan 2027, after a full-width bar was tried),
  current page marked with `aria-current` (a soft tint). `.hero` and
  `.page-hero` are pulled up 5.25rem so the water runs behind the pill;
  `main` has `overflow-x: clip` (not `hidden`, which would break sticky).
- **Journal shows only when a post is published** (by request, Jan 2027):
  `has_journal` (`routes.inject_site_globals`) hides the nav and footer links,
  and Home's section hides when there are no posts. /journal itself still works.
- **Interior pages** (pages.css): a short, straight aqua `page-hero` (no
  wave, no entrance animation); roomier sections; no eyebrow meta-labels; a
  shared closing CTA (`_closing_cta.html` via the `closing_cta` block in
  base_public, overridden empty on home/contact/resume, which have their own
  endings). Projects = the first project large (`.project-feature`), then a
  plain list with status words, no percentage bars (no screenshots in the repo
  yet: never use fake images). Journal = a plain list (date, title, one line).
  Dashboard = aqua stats tile + 2-col chart bento (odd last chart spans both).
  Shared list, status and button styles live in base.css, not home.css.
- **About is one trip over a world map** telling Glad's own story (by
  request, Dec 2026: "not a resume"). The cards live in
  `services/about_story.py` (`ABOUT_STORY`: title, story, chapter), not in
  `resume_timeline`, and no longer keep the old resume wording: edit the
  story there, word for word as Glad gives it. Each card shows only its title
  and story (no dates, job titles, companies or icons). The last card has an
  empty story: it is the finale (`.trip-finale`), its title in very large
  centred type with the plane parked at the US pin. The numbers row under the
  hero is fixed text in `about.html`. Cards group by place (`chapter`; blank =
  same as the card before, an earlier name joins that chapter;
  `routes.story_chapters`). One map
  (`static/img/world-map.svg`, 10 units per degree) stays on screen with CSS
  sticky while `about-story.js` flies the plane between `JOURNEY_STOPS` and
  shows the cards as a short list that scrolls up one card per step, always
  centred at the bottom on every screen size (by request): the card being
  read in the middle with a glowing border, the previous one above and the
  next one below, both faded and shrunk to their titles (the previous one
  hides if it would cover the plane). Earlier versions (pinned intros, a scene per
  chapter) were rejected as heavy, big and repetitive: keep it light. With no JS or reduced motion it's a plain map with the
  cards listed below; live-only layout sits behind `html.trip-live`.
- Resume has hero actions, a sticky-pinned Experience split with role cards,
  and its own download band in the `closing_cta` block. Its cards are
  GSAP-animated by `resume-timeline.js`, so their hover only changes
  box-shadow: never add a CSS transform transition to an element GSAP tweens
  (it makes the tween lag).
- `/lets-connect` (links.html) is a link-in-bio: one centered panel on the
  page-hero ambient background (photo ring, socials, link cards), no
  closing CTA. Admins only enter label + URL in the Links editor; each
  card's icon and the small address hint are derived from the URL in the
  template (`link_icon`/`link_hint` macros). Lucide has no brand logos,
  so GitHub/LinkedIn/Instagram use `macros.social_icon`.
- **Logo**: the <G/C> mark is `macros.logo_mark()`, an inline SVG redrawn
  from Glad's artwork (`static/img/brand/logo-source.png`, whose letters are
  white-on-white and can't be cut out). Brackets #A5D6D5 and slash #318182
  are fixed; the G and C use `currentColor` (navy; the footer logo sits on a
  white pill because the pale brackets vanish on aqua). Favicons (`static/img/brand/favicon.svg`, `favicon-32.png`,
  `apple-touch-icon.png`) are the mark on a navy tile and are linked from
  base_public only: the admin keeps its own Today PWA icons, and the admin
  login stays unbranded.
- Input page contents (`checkin_section.html`): **Prayers** =
  Morning (`morning_prayer_note`) and Evening (`night_prayer_note`);
  **Devotions** (its own page, by request) = Bible passage, Duet's saved
  devotion read-only, `devotion_thoughts`;
  **My emotions** = mood + why, energy (the grateful box moved to the
  Praise report page by request: an autosaving `grateful` box, action
  `grateful`, guarded by `DUET_BOXES` like prayers); **Body** =
  sleep/Instagram tracked, moved, period; **Nutrition** (`food` section) =
  meals (`food_breakfast/lunch/dinner/snacks`) plus **water** = 8 tappable
  glasses saved as `water_glasses` 0-8 (tapping glass N fills 1..N, tapping
  the last filled one empties it); **Medications** = the day's dose checkboxes + link to the list;
  **Learnings** = what did you read `reading`, learnings, wins `win`, notes.
  Prayers have **no checkboxes**: writing the prayer is what counts, and save sets the
  `morning_prayer`/`night_prayer` flags from whether the note has text (so
  the prayer streak and the prayer notifications keep working).
- Any past day is editable: every input page has prev/next arrows and a date picker
  (`?date=YYYY-MM-DD`, clamped to today; no future days) plus an amber
  "You're editing <day>" banner. Autosave, medicine doses and tracked
  sleep/Instagram all follow the selected day. Dates on My dashboard link
  to that section's page for the day.
- **My dashboard is emojis and checks only, no sentences** (by request).
  Header: **yearly streaks** (by request Jan 2027, `services/streaks.py`):
  "N days in <year>" (days anything was logged this calendar year, fresh every
  Jan 1, a missed day never resets it) plus Faith / Wellbeing / Growth / Jobs
  chips, each its own count of days. **Today** (by request Jan 2027: the 2027
  Planner is the one list, Today is where its tasks get done): shortcut tiles
  on top, always visible, no checks or counts (`personal.TODAY_TILES`:
  Prayers, Devotions, Praise, Trivia, Emotions, Nutrition, Body,
  Medications, Learnings; Ledger and Prayer Cards removed by request), then
  "Today's plan", the day's Planner tasks as a plain list
  (`personal.today_cards` → `planner.day_tasks`; `static/js/today-cards.js`).
  Tap any task in any order to tick it (POST `/planner/tick`, the planner's
  own `ticks` document, so one tick counts in both); tap again to untick; a
  flower grows per task done (garden starts fresh daily). No order, no
  highlight, no swiping (Glad rejected swipe cards that hid the shortcuts).
  The devotion row only links to Devotions (it ticks itself). Plain forms, works without JS. Then Weekly (Sunday–Saturday) / Monthly tabs with
  prev/next (`?view=week|month&d=YYYY-MM-DD`, no future periods) and
  collapsible `<details>` sections (open/closed remembered per device in
  localStorage; charts drawn when their section first opens): Prayer &
  devotion (prayer streak, Bible progress X / 1,189 + bar, books finished),
  Mental wellbeing, Health & fitness, Growth, App & reminders (closed by
  default). Dashboard settings (`/gc-admin/me/settings`) switches whole
  sections on/off, stored server-side in `checkin_app_state.dashboard_hidden`
  so every device matches. The devotion check (strip + grid,
  `personal.devotion_state`) is green only once Glad's own
  `devotion_thoughts` is written; a passage or Duet's saved devotion
  without thoughts is amber (half done). Each section has its own `habit-grid` (days as columns,
  `personal.build_grid` returns rows per section): mood + energy
  emojis (`ENERGY_EMOJI`), ✓ for prayers (written), devotion, each meal
  logged, moved, learnings; medicine is checks only (green all doses, amber
  some, empty missed, blank not due, never numbers/%); water shows the glass
  count shaded by amount; 🩸 period. Mood/energy graphs use emoji y-axis
  ticks (`charts.js` `tickLabels`); sleep/Instagram bar charts; period
  cycle as chips. Written content lives on the input pages: day headers
  link to that section's page `?date=…`. Phones show emoji-only row labels.
- Phone tracking on Glad's Samsung uses MacroDroid: Instagram open/close ->
  `/track/app` {"event": "opened"|"closed"}; Sleep mode / Do Not
  Disturb on/off -> `/track/sleep` {"event": "start"|"end"}. The server
  turns start/end into minutes (`tracking.record_sleep_event`, stored start
  in `checkin_app_state.sleep_started_at`; gaps under 1h or over 16h are
  ignored) for the morning you woke up. `{"hours"|"minutes"}` still works.
- GitHub pushes this week is a My dashboard tile (`get_weekly_activity`,
  dash when GitHub is unreachable), in the Growth section.
- **Financial** (its own sidebar group, below Personal; private like all of
  /gc-admin, linked from nowhere public). UI uses accounting terms by
  request (no "money"): **Ledger** `/gc-admin/finance/ledger` is a one-page
  entry form like Today (month nav `?m=YYYY-MM`, no future months):
  Variable expenses (amount, category dropdown `money.EXPENSE_CATEGORIES`,
  payment method cash/debit or credit card, date defaulting to today,
  note), Income, Tithes (vs 10% of income), Fixed expenses (monthly
  recurring, `recurring_bills` simple_crud with a usual `paid_with`; marked
  paid each month with a payment method = one `kind='bill'` entry with
  `bill_id`), Credit card payments (`credit_cards` simple_crud "card
  accounts"; `kind='card'`). One `money_entries` table. Counting follows
  YNAB/Monarch so cards aren't double-counted: anything bought or billed on a
  card is spending when made; the card payment is cash flow. `spending` =
  expenses + bills; `money_out` = cash/debit expenses + cash/debit bills +
  card payments + tithes; net cash flow = income - money_out
  (`services/money.summarize`). **Financial dashboard**
  `/gc-admin/finance/dashboard`: income, tithes % of income, total expenses,
  card payments, net cash flow + savings rate, expenses by category
  (doughnut + bars, vs last month), daily expenses, cash vs card, 6-month
  income vs expenses, fixed expenses paid/overdue, largest transactions.
  Endpoint names stay `admin.money_*`. Currency symbol lives in
  `checkin_app_state.money_currency` (never `site_settings`, which is public).
  Placeholder/sample text stays neutral (no culture-specific brands).- **Claude connector** (Claude Duet saves prayers + morning devotions). A
  remote MCP server at `/gc-admin/mcp` (`blueprints/admin/connector.py`,
  `services/mcp_server.py`), hand-written JSON-RPC over Streamable HTTP
  (plain JSON replies, no SSE, no sessions) because the MCP SDK needs
  Python 3.10+ and the server is 3.9. Devotion tools: `save_prayer`,
  `save_devotion`, `get_day`, `get_bible_progress`; all their data access is in
  `services/devotion.py`, which only touches the prayer notes/flags,
  `bible_passage`, `devotion_markdown`, `devotion_infographic` and
  `bible_chapters_read`. It must never reach medicine/body/food/learnings/
  emotions (one exception: the Faithfulness Journal's `get_unscanned` reads
  the grateful box, see below), never delete a day, and never write `devotion_thoughts`
  (Glad's own box). Prayers are stored exactly as sent (no strip). A save
  into a box that already has text returns `needs_choice` and changes
  nothing until Claude calls again with `if_exists` replace/add (Glad asked
  to be asked). Never log prayer/devotion text (crash logs are type +
  traceback only). Infographic = validated JSON data drawn by checkin_section.html in
  the site palette, never stored/rendered HTML; the devotion Markdown goes
  through `render_markdown` (bleach). Bible progress counts only morning
  devotion chapters (night verses don't count), 66-book canon = 1,189.
- Connector auth is OAuth 2.1 built in (`services/oauth.py`): DCR at
  `/gc-admin/oauth/register` (only claude.ai/claude.com callback or
  loopback redirect URIs), Glad approves once at `/gc-admin/oauth/authorize`
  (asks for the password itself when there's no session; CSRF-protected),
  PKCE S256 required, 1h access + rotating 1-year refresh tokens stored as
  SHA-256 hashes; a reused refresh token revokes that whole grant.
  Discovery docs live at path-suffixed `/.well-known/...` URLs on
  `wellknown_bp` (bare `/.well-known/*` stays 404 so nothing reveals the
  admin path). `/mcp`, `/token` and `/register` answer only
  `MCP_ALLOWED_NETWORKS` (Anthropic's outbound ranges; 404 otherwise).
  The Connectors page's Claude card shows status and Disconnect (revokes all
  tokens).
- The prayer and devotion pages send `loaded_<box>` for the boxes Duet can fill
  (`checkin.DUET_BOXES`); autosave only writes a box you changed, so a
  page left open can't blank a prayer Duet saved meanwhile.
- **Applications** (Jobs nav, formerly "Job search", `/gc-admin/jobs`, by request Dec 2026): Glad's
  job application tracker, `job_applications` table, all data access in
  `services/jobs.py`. Statuses are `jobs.STATUSES` (To apply, Applied,
  Interviewing, Offer, Rejected, Withdrawn, Skipped). The page lists roles with status
  filter chips + counts, a per-row status dropdown, add/edit/delete, and an
  "Import from the old tracker (.json)" upload (read in memory, never written
  to disk; skips same company+role, so re-importing is safe). The seed data
  is NOT in the repo (the repo is public): Glad uploads it. The connector got
  three job tools (deliberate scope change, by request, so daily job-search
  tasks can keep it current): `list_applications`, `add_application`
  (refuses a duplicate company+role and returns the existing row unless
  `allow_duplicate`), `update_application` (by id; last_update defaults to
  today; moving to Applied fills an empty applied_on). The connector can
  never delete a job; only the admin page can. `job_url` must be http(s)
  (it's rendered as a link); `resume` is free text (usually a .docx file
  name) and is only linked when it's an http(s) URL. Phones show each role as
  a card instead of a sideways table.
- **Two job pages over one table** (by request, Dec 14 2026, after a one-page merge was rejected): **Job leads** `/gc-admin/jobs/leads` (status To apply, cards, "Found today" section on top by created_at in local time, then "Earlier"; each card shows "Found <day>"; filters, by request Jan 2027: Job board, Posted, **Fit** `?fit=9|8|7|6` = `jobs.FIT_FILTERS` (9+/8+/7+, 6 = stretch only, SQL `fit BETWEEN`) and **Found** `?found=today|3|7|14|30` = `jobs.FOUND_WITHIN` (local found day, filtered in Python); Skip/Undo keep every filter) and **Applications** `/gc-admin/jobs` (Applied and after; `?status=To apply` redirects to leads). Mark as applied moves a role from one to the other. **Skip** (by request, Dec 15 2026) is on every lead card and the role page: status `Skipped` (`jobs.skip_lead`, only from To apply; drops any open Tailor/cover letter request), with an Undo notice on Job leads and "Back to leads" on the skipped role. Applications shows Skipped and Rejected in their own sections below the main list (`jobs.SECTION_STATUSES`), so they never mix with live applications; a status chip shows just that status. Skipping rules out **only that exact opening** (by request): similar roles and other openings at the same company, even with the same title, can still be added. `add_application` on a skipped company+title asks Claude to compare the two and resend with `allow_duplicate` if it's a different opening. **Manual Search** on Job leads (by request, Dec 15 2026): at most once every 8 hours (`jobs.SEARCH_COOLDOWN`; `checkin_app_state.job_search_requested_at` / `job_search_done_at`, claimed with one guarded UPDATE so two taps can't both pass). The site never searches: the button POSTs to a new tab, which records the request and redirects to a pre-filled `claude.ai/new?q=` chat (`jobs.SEARCH_URL`) that runs it on Glad's plan; `list_applications` shows `manual_search_requested` while one is waiting and the connector's `finish_manual_search` marks it done. Every role a search adds must carry `job_description` (the posting's full text, by request, Dec 15 2026: Glad never pastes it): the search prompt, INSTRUCTIONS and the tool schema say so, and `add_application` without it returns a `next_step` telling Claude to save it with update_application. While waiting, the button is disabled and the page says when it's next free. Manual Search covers every job board only (listed in `SEARCH_PROMPT`, no Gmail). **Email Search** is its own button beside it (by request, Dec 15 2026): a plain new-tab link to a pre-filled chat (`jobs.EMAIL_SEARCH_URL`) that opens every job-alert and recruiter email from the last 7 days and adds/updates roles; no cooldown, no flag. **Backup Search** sits beside it (by request, Dec 17 2026): same kind of plain link (`jobs.BACKUP_SEARCH_URL`) for lower-paid but real tech roles at small LA-area businesses, fit 5+, each added with fit_notes starting "Backup role"; still no contracts. The role page shows the tailored resume as a Drive preview iframe (`jobs.drive_links`) beside the details. Buttons are plain text + Lucide icon, never emoji (`.btn-outline` for secondary).
- **Tailor resume runs on the site itself** (by request, Dec 14 2026; a deliberate exception to "the site never calls an AI", for job prep only). `services/tailor.py` sends the posting plus **Resume sources** (`/gc-admin/jobs/sources`, `job_resume_sources` row 1: master resume .docx kept as the template, the bank, About me; shown on the page so Glad can read exactly what it uses) to `claude-opus-5-5` (structured output, fallbacks "default"), applies the rewritten paragraphs to a copy of the master (python-docx; lines under 25 characters, i.e. names/titles/dates/headings, are never edited; a rewrite may not grow past 1.35x so the page count holds), uploads it to the Applications folder (`JOB_RESUME_FOLDER_URL`) through `services/google_drive.py` (Glad's own OAuth client `GOOGLE_CLIENT_ID/SECRET`, full `drive` scope because the folder is hers; refresh token in `checkin_app_state.google_refresh_token`; card on the Connectors page `#google`) and saves the link, cover letter and answers via `jobs.update_from_claude` (her "What I sent" is kept). The button only marks the role requested; the role page starts `/tailor/run` by fetch and polls `/tailor/status`, so a dropped connection never loses a run; `tailor_started_at` claims a run once (10-minute expiry) and `tailor_error` holds a plain sentence. `ANTHROPIC_API_KEY` is server .env only and **optional** (Glad chose not to pay for a separate API bill, Dec 14 2026): without it `tailor.runs_on_site()` is False and the button (a `target="_blank"` form) sets the request AND redirects that new tab to a pre-filled `claude.ai/new?q=` chat (`jobs.chat_url(row, "tailor")`) that builds the resume for that ONE role right away (by request, Dec 15 2026: "when i tap tailor, create the resume"). The prompt names only that role and its id, never a search: Tailor and Manual Search are separate features (Manual Search refreshes Job leads; Tailor is one posting). The role page shows state `queued` ("Tailoring in Claude"), `missing_setup` is empty, and if the chat is closed the daily run picks the flag up via the connector (`tailor_requested` in list_applications), builds the resume, saves it to Drive and links it with update_application, which clears the request. **Cover letters are on demand** (Glad, Dec 14 2026, to save credits): "Write cover letter" on the role page (`/jobs/<id>/cover`, a `formaction` + `formtarget="_blank"` button inside the role form) sets `cover_requested_at` and opens a pre-filled chat for that role (`jobs.chat_url(row, "cover")`); list_applications shows `cover_requested`; Claude writes `cover_letter` only then or when the posting asks for one, and sending it clears the request. A letter alone doesn't clear the Tailor request. The on-site run (API key) writes a letter only when one was requested. anthropic is pinned to 0.125.0 (1.x needs Python 3.10+). Never log resume, bank or posting text.
- **Resume sources are a synced copy, always in sync** (Glad, Dec 15 2026). The Claude project's files are the source of truth (career history file, bullet bank, her resume rules); `job_resume_sources` row 1 holds a copy (`career_history`, `bank`, `about_me`, `master_docx`, plus `synced_by`). Connector tools: `get_resume_sources` (read; `include_text` false = sizes and dates only) and `set_resume_source` (replace one field with the whole new version; `master_docx` as base64). **Rule for every Claude session:** when you change the career history, bullet bank or resume rules in the project, push the whole new version with `set_resume_source` in the same turn. **Claude Code on Glad's PC** reads these with `get_resume_sources` (through the Glad_Codes connector) before tailoring, never from files in this public repo. The page `/gc-admin/jobs/sources` shows the copy and when/who last synced it; it has no setup checklist and nothing waits on it (Glad, Dec 15: tailoring runs in Claude chats on her plan). Never put this content in the repo (it's public), and keep private personal details out of `about_me`. **One master resume, both places, phone masked** (Glad, Dec 15 2026): whenever a Claude session makes her a new master resume, it calls `publish_master_resume` (masked .docx + a PDF made from that same masked .docx): the .docx becomes the Resume sources master and the PDF becomes the public resume download (`resume_meta.file_path`, same as the Resume editor upload). Every site copy shows the phone as `XXX-XXX-` + last 4 digits: `resume_sources.mask_phone` (generic regex, `PHONE`; no real number in the repo) runs on every master save, including uploads on the page and `set_resume_source`, and `publish_master` refuses a .docx that still has an unmasked number, so the PDF made from it is masked too. The project's own files keep her real number (tailored resumes need it).
- **Each role holds Claude's prep; there is no separate apply queue** (by
  request, Dec 14 2026: the queue with Approve/Skip was folded into
  Applications because nothing is ever auto-submitted, so a second list only
  added steps). `job_applications` also stores `job_description` (the posting,
  word for word), `fit_notes`, `cover_letter`, `answers` (JSON {question,
  answer = Claude's suggestion, sent = what Glad actually submitted}) and
  `tailor_requested_at`. Answers are ONLY for open questions like "Why
  Anthropic?", never routine form fields (work authorization, salary,
  demographics): Glad knows those (rule in the tool description and
  INSTRUCTIONS). Only Glad writes `sent`; Claude resending answers keeps it
  (`jobs.keep_sent`). Long fields stay out of list responses
  (`has_<field>`); `list_applications` with `id` returns one role in full, plus
  `resume_folder` (`JOB_RESUME_FOLDER_URL`, server .env only; Claude saves the
  tailored .docx there and puts its Drive link in `resume`, shown as Download
  resume). Each role's page `/gc-admin/jobs/<id>` (`jobs_view.html`) has
  ✨ Tailor with Claude (sets `tailor_requested_at`, opens a pre-filled
  `claude.ai/new?q=` chat in a new tab; Claude sending a letter, answers or
  resume clears it; the site never calls an AI), Apply to this job, Download
  resume, then one **Applied** button that asks "Did you press Submit on X's
  own page?" first (a mistaken tap once marked one applied) and records
  `applied_at`; an Applied role has "Not applied? Undo" (back to To apply,
  date and time cleared). The details form moved to `/jobs/<id>/edit`. Fit notes show as bold labels with their details on the next line (by request, Dec 15 2026): Claude writes one `Label: details` per line, and `jobs.fit_sections` also splits older "Fit 7/10. Pay $X. Posted …" sentences; lines without a label join the item above. The job description is shown open on the role page (not folded), with a "Not saved yet" hint when empty. **Hiring manager box** (by request, Dec 17 2026): `hiring_contacts` (JSON list of {name, title, linkedin_url, email, email_source, basis, draft}, max 5, `jobs.CONTACT_FIELDS`) is filled by the morning job run through add/update_application for new 7+ roles. An email is accepted only with `email_source` (where it is published): never a guessed name@company pattern. No email = the card says to send a LinkedIn message. The role page shows each contact with copy buttons; Glad can edit a draft there (saved with the role form, `contact_draft_<n>`); nothing is ever sent by the site or Claude. The list
  shows Posted and Job board (`source`; Claude saves just the board's name)
  and filters by status, board and posted within 7/14/30 days. Its column headers sort (by request, Dec 15 2026): `?sort=company|role|status|fit|posted|board|applied&dir=asc|desc`, whitelisted in `jobs.SORTS` (keys are only looked up, never put into SQL; empty values last; clicking the sorted header flips it). Filters, status chips and the row status dropdown keep the sort; phones, which hide the header row, get a Sort select in the filter bar. Old
  `/jobs/queue` links redirect. The `job_drafts` table stays (unused): its
  unreviewed drafts were moved once into Applications by schema.sql (each
  marked with its application_id so a deleted role is never re-added), not
  their routine form answers.
- **Daily trivia** (Growth nav, `/gc-admin/trivia?date=…`, by request Dec
  2026): 3 cards a day that Claude Duet saves through the connector
  (`save_trivia`, `get_trivia`; same ask/replace/add rule as devotions). Data
  access is `services/trivia.py`, which only touches `daily_trivia`; never
  log trivia text. Each card is a `title` and a Markdown `body` (max 3,000
  characters), rendered through `render_markdown` like the written
  devotion. Saving today's trivia sends the "Trivia ready" notification
  (see Notifications). My dashboard's Today strip has a 🧠 Trivia
  tile. The day arrows are `_day_nav.html`, shared with the check-in pages.
- **Gemini trivia agent** (by request, Jan 1 2027; a trial run side by side
  with Duet's trivia for 1-2 weeks so Glad can compare). `scripts/gemini_trivia.py`
  (stdlib only, Python 3.9) runs from cron at 10:45 server time (the server is
  Eastern, so that is 7:45 AM Pacific all year), installed by `.cpanel.yml` like
  the reminder ping. It makes one Gemini call per topic (STEM, Money, Bible, in
  that order), at most 1 retry each. The model is `GEMINI_MODEL` in the settings
  file (default `gemini-3.5-flash-lite`), so a retired model is a one-line fix.
  STEM comes from what Gemini already knows, never latest news (by request, Jan
  2027). Google Search is off by default (`GEMINI_SEARCH=false`: free keys can't
  search on this model, and a refused search would waste STEM's retry); with
  `true`, STEM's first call may search to check facts (JSON asked for in the
  prompt, since grounding can't take a JSON schema), its retry never does, and
  the log says `stem (no search; search failed: ...)`. The prompts are Glad's
  Claude trivia rules, word for word where possible (PURPOSE, TOPICS, DATE for
  STEM and Money only, the BIBLE RULE, FORMAT; Jan 1 2027), and each call gets
  today's date in Pacific time (`pacific_day_text`). Every card is checked against
  Glad's format (`check_card`: prefix title with no asterisks, 6-8 flat lines,
  "Did you know?" first and the only opener, `**Headline:**` lines, no line
  that suggests words to say in any wording (`SAY_HEADLINE`/`SAY_PHRASE`: "Try
  saying", "You can say", "Ask a friend"..., by request): the prompt bans them,
  and `strip_say_lines` deletes any that come back (and cuts such lead-in words
  from the start of the "Did you know?" line, which stays); a card that lost
  lines is saved with 5+ lines, and only fewer than 5 uses the retry); Bible needs
  verses and no feast days/church traditions/legends/saint titles); all 3 are saved or none.
  It sends Gemini only the prompt, today's date and past titles. It never has the
  DB password: its only door is `/gc-admin/track/trivia` (`routes.TOKEN_ENDPOINTS`,
  bearer `checkin_app_state.trivia_agent_token`, `services/trivia_agent.py`, 404
  on a bad key): GET = past titles (both sources) + `done_today`, POST = today's
  3 cards, once (409 after). Today is the site's local day, never the script's.
  Its cards live in `daily_trivia.gemini_cards`, never `cards`, so Duet's
  save_trivia never sees them and Gemini can't touch Duet's; the trivia page shows
  Duet's first, each card labelled "by Duet" / "by Gemini". The "Trivia ready"
  notification stays Duet-only. Settings live in `~/.gladcodes-gemini.env` on the
  server (outside public_html and the repo, chmod 600; example in
  `scripts/gemini_trivia.env.example`; `*.env` is gitignored):
  `GEMINI_TRIVIA_ENABLED` must be `true` or the run logs `disabled` and stops;
  `GEMINI_API_KEY`; `GEMINI_TRIVIA_TOKEN` (Connectors -> Gemini trivia card, with
  Make a new key). One log line per run in `~/logs/gemini_trivia.log` (status,
  detail, tokens), never card text. To end the trial: set ENABLED=false, or
  remove the cron line from `.cpanel.yml`.
- **Faithfulness Journal** (Faith nav, by request Dec 2026; the page and menu
  item are called **His Promises**, by request): Praise report
  `/gc-admin/praise` (its own `praise_reports` table and
  `blueprints/admin/faithfulness.py`, not a `checkin.SECTIONS` page; plain
  forms that work without JS). **One praise report a day, written like a
  prayer paragraph** (by request): Duet's `save_praise_report` goes through
  `faithfulness.save_day_praise`, which adds the text below the day's latest
  report as a new paragraph (never replacing it) or starts it; the page shows
  that one box (autosaving, edit in place) and has no "add another". An empty
  day shows the new box (the first pause adds the report and returns its id,
  later pauses edit it). Older days with several reports still show each.
  On-page delete confirm, "This
  answers a prayer…" picker) and the heart page `/gc-admin/faithfulness`
  (`faithfulness.html` + `static/js/faithfulness.js`: D3 v7 d3-force from
  jsDelivr + GSAP 3.12.5, loaded only there; data inlined as `faithData`
  JSON; the static JS names no admin URL, they come from `data-*`). Tables:
  `heart_desires` (kind `life` = answered once, then a gold star in the
  "Answered" sky; `daily` = a recurring ask that never retires and counts
  answers; `want_override` 1-5 or NULL = automatic), `desire_mentions` (one
  row per desire per piece of text; `source` morning/devotion/evening/grateful/praise,
  `source_ref` = praise report id or 0), `desire_answers`, `desire_scans`.
  All data access is `services/faithfulness.py`. **The site never calls an
  AI**: Claude Duet does the reading and tagging through the connector; the
  site stores what it sends and does arithmetic. **Read-once rule**: each
  piece of text (a morning/evening prayer, a grateful answer, a praise
  report) is handed to Duet once; `tag_item` stores the SHA-1 of the text
  as read in `desire_scans`, and only text whose hash isn't there (never
  read, or edited since) is handed out again (`get_unscanned`, oldest first,
  10 items / ~15 KB per call). `tag_item` replaces that text's mentions, so
  re-tagging never double counts. Score (`score_desires`, pure; only
  morning/evening prayer mentions count): recent = Σ intensity × 0.5^(age/45
  days), lifetime = Σ intensity, raw = 0.6·recent/max_recent +
  0.4·log1p(lifetime)/max_log_lifetime, want = override or 1 + round(raw×4).
  "Connected" desires = mentioned in the same text 3+ times (top 2 each).
  Answers: `link_answer` defaults life → particular (and sets it answered,
  `answered_at` = earliest answer), daily → ordinary (stays praying);
  unlinking a life desire's last answer puts it back to praying. Connector
  tools (SERVER_VERSION 1.2.0): `list_desires`, `tag_desires`,
  `get_unscanned`, `save_praise_report` (word for word, always adds),
  `save_grateful` (the grateful box, word for word, same ask/replace/add rule
  as prayers; the one connector write to `daily_checkins` besides prayers and
  devotions, and only the `grateful` column), `link_answer` (only after Glad
  says yes), `update_desire` (incl. `merge_into_id`, the only way a tool
  removes a desire; refuses status closed; sets/clears `redirected_to_id`),
  `close_door`. No tool deletes a praise report (the page can).
  `get_unscanned` reads the grateful box only for unread text. **Devotions**
  are a read-once source too (`devotion` = the devotion **Duet saved**, the
  infographic ones, by request; `faithfulness.devotion_text` makes a short
  digest: passage + infographic title, subtitle, key verse, card titles with
  their passages, tile titles, or the Markdown's headings + first 400
  characters when there's no infographic; capped at 1,500 characters; never
  the summaries, never Glad's `devotion_thoughts`, so it's read once, right
  after Duet saves it): Duet tags the desires a devotion speaks to
  during "Update His Promises" (no tag-right-after-saving step). A desire's
  panel lists them under "📖 Passages" (each passage links to that day's
  devotion, date beside it, newest first), not in the timeline; they never
  count as prayers or toward the want level. Praise vs
  grateful: a praise report is what God did (one per day, more goes below), the
  grateful list is the day's blessings; follow her choice, split "both"
  without rewording, ask when unclear (rule in INSTRUCTIONS and both tool
  descriptions). `save_prayer` adds a `next_step` hint to call `tag_desires`,
  and after the evening prayer to ask once about a praise report or grateful
  list. **Closed doors** (`status = 'closed'`, `closed_at`, `closed_words`,
  `redirected_to_id`): only life desires (a daily ask is paused instead),
  only when Glad says so (Duet asks first; "not yet" isn't one), her words
  verbatim and optional (editable on the panel, action `closed_words`). Reopening (status praying) clears all three; merge carries them
  over and repoints redirects; `compact_list` leaves closed doors out unless
  `include_answered`; they don't count toward the score maxima and aren't
  bubbles. On the page (by request): "Great is Thy faithfulness" sits at
  the top of the scene; answered life desires and closed doors are a list in
  the "Answered prayers" card below it (a red heart each, a silvered heart for
  a closed door, the date in smaller lighter type, "led to …", newest first,
  each row opens the panel). A newly answered one glows and sinks into that
  card, then its row lights up (closed doors: silver, no burst, one normal
  beat; same `gc-faith-seen` memory). The list view shows only what's still
  prayed for. UI and Duet wording say "grateful", never "thankful" (by
  request). the panel's closed-door card / "Mark as a
  closed door…" form / "Set where it led" picker (actions `close`,
  `redirect`), and a "Closed doors" filter. The big heart is red (by
  request). The admin never loads Caveat, so faith pages use Space Grotesk /
  Inter, never `--font-script` (it fell back to Comic Sans on Windows).
- **Yearly Planner** ("2027 Planner"; `/gc-admin/planner`, top-level menu item under My
  dashboard, by request Dec 2026). **Part of the site since Jan 2027** (by
  request: "integrate the planner in the whole site" with nothing lost):
  `static/js/planner.js` draws it in the admin shell with the site's own CSS
  (`static/css/planner.css`, site tokens only, so there are no planner colours
  and nothing can flash burgundy). It was first built as one HTML file (a
  Claude artifact) that holds private details, so **its words are never in
  this public repo**: a year's file is uploaded once on the page (.html, 3 MB
  max, read in memory, `planner_files` name `planner`), and the first open
  runs `static/js/planner-import.js`, which runs the file hidden (no styles,
  no saves) and moves its words (title, weekly themes, areas, tools, Private,
  goal cards, events, the Year plan / Goals / Free tickets / Ideas / Tools /
  Private pages as HTML with `data-slot`/`data-live` marks) into
  `planner_files` name `content` (JSON, `planner.clean_content`; GET/POST
  `/planner/content`, served without jsonify because key order matters).
  planner.js sanitizes those pages (no script/iframe/on*) and fills the slots
  live. Uploading a file again clears `content` and `planner_tasks` so the
  next open moves the new file. The file row is kept: `?classic=1` shows it
  the old way (`planner-host.js` in a shadow root + `planner-theme.css`) as a
  way back; both read and write the same `planner_state` documents (`ticks`,
  `edits`, `set`, `w<N>`, same keys as the artifact; GET `/planner/state`,
  POST `/planner/state/<key>` with `csrf_token`). Tabs: This week, Calendar,
  Year plan, **Plans**, Goals, Check-in, Free tickets, Ideas, Tools, Private.
  **Plans** (by request Jan 2027, "all the category"): one whole-year page per
  category, GladCodes posts and Genri Labs posts (area N split by a task's
  `where` starting "@GenriLabs") then every other area with tasks (Papers
  stays behind "Show private steps"): the area's goal card ("Where it's
  going"), then every task by month with working ticks and "Open day".
  **Tasks live in the DB** (by request Jan 2027, so Glad changes tasks with
  no upload and Today/Claude see them): `planner_tasks`, one row per task
  (`variant` '' / `W` "I have the job" / `S` "still looking", the planner's
  job switch). The first open after an empty table, `planner-import.js` (or
  `planner-host.js` in classic) sends the file's own year (`GC.base`) to POST
  `/planner/tasks` (file part, not a form field); planner.js draws from the
  stored rows (classic's `patchPlanner()` swaps the file's task generation
  for them, four exact anchors in `plan()`). Changes never edit those rows: the page's
  edit box and the connector both write the `edits` document (`e` changed /
  hidden, `a` added) and `ticks`, keyed by task id. `planner.day_tasks`
  mirrors the planner's rules (edits, moves, job switch, light weeks, faith
  first then id rank); tests use made-up tasks only. Uploading a new file
  clears `planner_tasks` so the next open sends the new file's tasks.
  Connector (1.7.0): `get_planner_tasks` (a day or up to 31), `save_gladcodes_post`
  (rewrites one planned GladCodes post in `planner_tasks` itself: words, first line,
  what to film, caption, hashtags, pinned comment; only area N tasks starting
  "GladCodes: ", so ticks and edits stay and the caption still shows), `save_planner_task`
  (add / change words, minutes, day / remove / restore).
  **Nothing is kept in two places** (by request): the daily devotion task
  (tick ids `c` + MMDD) is ticked from `daily_checkins`, done = My dashboard's
  green (`personal.devotion_state`, Glad's own thoughts written), is never
  stored (`planner.clean_doc` strips those ticks) and can't be tapped; the
  jobs-applied count per day comes from the job tracker. Data access is
  `services/planner.py`; never log planner text, and never commit the planner
  file, its contents or screenshots of it.
  **Per year** (by request Jan 2027, so 2028 reuses this build): `plan_year` is in
  the key of `planner_files` / `planner_state` / `planner_tasks`, because task ids
  hold only MMDD; every `services/planner.py` function takes the year, and pages
  take `?year=` (default this year). Key dates (week 2's Monday, the job switch
  day) are in `planner_years`, never in code. A new year needs its own planner
  .html (the dated tasks are inside the file) plus "Copy my goals to <year>"
  on the Planner page (`planner_goals.copy_year`; declarations aren't per year).
  **Goals and repeating tasks on top of the file** (`services/planner_goals.py`,
  `planner_goals` + `planner_routines`): data, never code, and private, so
  **never in this repo**: Glad uploads a .json on the Planner page ("Add goals
  from a file", format = `_clean_setup`; same keys update, so editing and
  uploading again is the way to change them). A goal = one card with its area
  letter, tag colour, optional progress count ("N of M"), weekly number in the
  Saturday check-in and hours; an area the file already has (V, Speaking) is
  replaced, which also turns the planner's "Heard" wording into "Speaker"
  (`SPEAKER_PATCHES`). A routine is `add` (new tasks on some weekdays, sets
  taking turns week by week) or `replace` (new words for the file's own tasks,
  so a day gets no extra task). `extras(year)` gives them to the page (`GC` +
  `EXTRA_PATCHES` in planner-host.js, each skipped by itself if it doesn't
  fit), Today and the connector. Keep days uncrowded and Sundays as rest. No
  diet, calorie or weight targets unless Glad asks. Don't add writing or
  reflection tasks that repeat what the site already holds.
- **Today's summary** (by request Jan 2027): a Planner tab (second, after This
  week) listing one short note per day, newest first, read only, nothing to
  fill in. At night Glad tells Claude Duet about the day (often a voice note);
  Duet saves it with the connector's `save_day_summary` (1.9.0: `did`,
  `in_the_way`, `tomorrow`; same ask/replace/add rule as prayers) and reads
  back with `get_day_summaries` (up to 31 days, for tomorrow's plan and the
  month-end review). It's about what Glad did, mostly career: feelings stay in
  the emotions summary. Saving never changes tasks; Duet suggests and uses
  `save_planner_task` only after Glad's yes. Table `day_summaries`, data access
  `services/day_summaries.py`, served with `/planner/state` as `summaries`.
  Never log the words or put them in this repo.
- **Shoot plans** ("How to film it", by request Jan 2027): a closed `<details>`
  on each GladCodes and Genri Labs post in the Planner (area N; Genri = task
  `where` starting "@GenriLabs"), only when that post has a plan: set up, clips
  and angles, the timed edit table (Time / Clip / Words on screen / Voice-over /
  Sound; cards on phones), slides or photos, other endings, Gemini prompts with
  Copy, posting steps. Plans are content, so they live only in
  `planner_shoot_plans` (`services/shoot_plans.py`), keyed by the post's planned
  day + brand (or `id:<task_id>`), so a new planner upload keeps them. Same JSON
  shape as the video guide's month files. Loaded through the connector
  (`save_shoot_plans`, 1.8.0) or over SSH with `scripts/load_shoot_plans.py
  <files>`; a bad plan saves none. In words, `**x**` = key word, " / " = new
  line, backticks = code. Never log plan text or commit plans.
- **Declarations** (Faith nav, `/gc-admin/declarations`, by request Jan 2027):
  "Speaking life over my circumstances", Glad's own list (`declarations` table,
  `services/declarations.py`; add, edit, up/down, remove; plain forms). 3 a day
  in order, worked out from the date, so 21 = Monday 1-3 to Sunday 19-21
  (Sunday included: worship, not work). Shown as the lilac card in Today on My
  dashboard (`personal.declaration_card`) with one "I read them" tick, which is
  an ordinary planner tick (`say` + MMDD), so the planner, Today and the 7:00
  notification share it; Today's task list leaves that task out. Never log the
  text or put it in this repo.
- **Deployments** (Settings nav under Connectors, `/gc-admin/deploy`, by
  request Jan 2027): one card per app Glad ships (`deploy_apps` table, data
  access `services/deploy.py`, routes `blueprints/admin/deploy.py`): folder
  on the PC, site and GitHub URLs, host, SSH command, server folder, setting
  *names*, where each secret lives, ordered deploy steps (JSON; commands may
  use `{ssh}` `{folder}` `{server_folder}` `{site}` `{github}`, filled from
  the app's details on view/export), Markdown notes (bleach), and a
  Markdown export (`/deploy/<id>/guide.md`) for tutorials. New apps start
  from `deploy.DEFAULT_STEPS`. Step ticks live in the browser only
  (`localStorage` `gc-deploy-<id>`, "Start a new deploy" clears them).
  **Never any secret values** (by request): `deploy.find_secret` refuses
  private keys, API tokens, `NAME_PASSWORD=value` lines, passwords in URLs
  and long random strings in every field; a refused form is shown again
  without the offending text and the message never repeats it. Real values
  belong in Glad's password manager and each app's git-ignored `.env`.
  Never log what's saved there.
- **Prayer Cards** (Faith nav under Prayers, `/gc-admin/prayer-cards`, by
  request Jan 2027): Paul E. Miller's *A Praying Life* cards, **kept very
  simple** (Glad, Jan 1 2027: "too many things to fill up"). A card is one
  box, the prayer (`ask`, line breaks kept and shown as typed): no title, no "who", no verse to type, no kind, no
  His Promises link (`title`, `kind`, `desire_id`, `verse_ref/_text` stay in
  the table for older cards; editing an older card folds its title into the
  prayer, `prayer_cards.merged_prayer`). Tabs are Monday to Sunday, opening
  on today, each with its category (`MILLER_THEMES`, shown, not edited on
  the page); each day lists the every-day cards (`day_key = 'daily'`, the
  "Pray this every day" tick) and then that day's. **Prayer Cards is the one
  place prayers are written**; the morning devotion reads today's cards and
  theme (`get_prayer_cards`) and picks one verse per card
  (`save_card_verses` → `prayer_card_verses`, one per card per day); today's
  cards show that verse (else an older card's own verse, else none). Retired,
  not deleted (Retired cards link at the bottom; delete only there). **Pray
  mode** `/prayer-cards/pray?day=` has no menu and shows one card at a time;
  Amen saves (`prayer_card_prays`, `last_prayed`) and goes on; the optional
  quiet 1-minute ring is CSS only, off by default, per device
  (`gc-pray-ring`), hidden under reduced motion. Plain forms, works without
  JS. Connector tools (since 1.5.0): `get_prayer_cards`,
  `save_card_verses`, `save_prayer_card` (`prayer` + `day` only; retire only
  after Glad says so; can't delete), `mark_cards_prayed`. Data access
  `services/prayer_cards.py`; never log card text, and never put Glad's cards
  in this repo. Ask Glad before adding anything to this page.
