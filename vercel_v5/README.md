# UPSC Course Zone bot (Vercel + PostgreSQL)

Course sales with automatic payments, an AI support desk, free UPSC Prelims PYQ practice (2007-2026) and
a community layer. FastAPI webhook on Vercel, PostgreSQL storage (Railway / Neon / Supabase; not MongoDB).

## Deploy
Set the Vercel Root Directory to `vercel_v5`. Keep production secrets in Vercel. Set DATABASE_URL to the full PostgreSQL URI. Redeploy after changes. GET / reports degraded until startup succeeds. Preview deployments skip Telegram registration and database writes. Run tests here with httpx installed using `python -m unittest test_startup`.

1. Vercel -> Environment Variables: see `.env.example` (BOT_TOKEN, ADMIN_ID, DATABASE_URL, WEBAPP_BASE_URL, CRON_SECRET).
2. Deploy. The first request creates tables. In active mode with no conflicting webhook, the app registers the webhook with a secret token (forged updates get 403),
   the Courses Mini App menu button, bot description and default admin rights.
3. Scheduler: Vercel Hobby crons (`vercel.json`) run only twice a day. For exact times copy the optional 5-minute GitHub Action to the repository workflow directory
   (`.github/workflows/maintenance.yml`, secrets APP_BASE_URL + CRON_SECRET) or cron-job.org calling
   `GET /api/cron/maintenance` with header `Authorization: Bearer <CRON_SECRET>`. Normal bot traffic also drives it.
4. Add the bot to each group as admin (delete messages, restrict members, invite users).
5. PYQ bank: send `/importpyq` and upload the Zite "PYQ Questions" export (CSV or JSON).

## Daily timetable (IST, automatic)
| Time | What |
|---|---|
| 03:00 | Silent upkeep: verify groups, inactive-group check, purge old logs (alerts only on problems) |
| 07:00 | Prelims countdown to every student and group (pinned; edited hourly so it stays live) |
| 07:10 | Morning digest to the admin (sales, pending orders, AI health) |
| 12:00 | Discussion starter in groups |
| 18:00 | Answer-writing question in groups |
| 21:00 | Top-helper shout-out in groups |
| 21:30 | Study-streak reminder |
| 22:00 | Win-back message, daily backup, sales CSV (22:05) |
| continuous | AI replies (bot chats, groups, your personal chats), payment checks, offers, order updates, 24h chat deletion |

PYQ practice and quiz polls happen **only on request**: students use /pyq or /quiz, the admin uses /pyqquiz.
A student never receives the same PYQ twice until they reset a finished selection.

## AI (Gemini + Grok, many keys)
Put every key in `GEMINI_API_KEYS` / `GROK_API_KEYS` (comma separated). A key that hits its quota is parked for a while and the next
key or provider answers, so students never see an AI limit. Screenshots go to Gemini only (set `GROK_VISION=true` if your Grok model reads images).

## Your personal Telegram account (Business)
Telegram Settings -> Business -> Chatbots -> choose this bot and the chats it may see (needs Telegram Premium).
Then `/bizmode auto` lets the AI answer people who write to you while you are away; it stops as soon as you type in the chat yourself.
Handoffs arrive with a drafted reply you can send with one tap.

## Payments
Amazon Pay Gift Card (main, reviewed by you, duplicate codes blocked) -
UPI with +Rs 20 (screenshot read by AI, approved only if amount, UTR, receiver and time all match; otherwise sent to you).
Approved students get the group link automatically (request-to-join link, only buyers are admitted). `/revoke` undoes it.
The AI may grant a discount only on request: courses under Rs 400 up to Rs 50, under Rs 800 up to Rs 100 (enforced in code).

## Admin commands
`/adminhelp` lists everything. Group admins can also use /setrules, /groupfocus, /captcha, /linkpolicy, /warn inside their group. Highlights: `/autopilot`, `/autoverify`, `/aimode`, `/importpyq`, `/pyqquiz`, `/broadcast`
(several messages, then /send; each gets a Start Bot button and is deleted after 24h), `/groups`, `/removeuser`,
`/funnel`, `/groupstats`, `/aigaps`, `/auditlog`, `/revoke`.

## Livegram migration

The default TELEGRAM_MODE=preserve leaves Telegram untouched, including webhook, commands and profile. The homepage reports standby after database initialization. Vercel does not process messages or scheduled jobs in standby. Keep the original bot and Livegram connection while backing up the user list.

On a trusted computer with DATABASE_URL configured, run `python legacy_users.py /private/path/users.csv` from this folder. Keep the file out of Git. Use a UTF-8 user_id column or a single positive Telegram ID per line, up to 20,000 IDs and 1 MB per file. Only use IDs for this bot. Duplicate IDs leave existing rows unchanged. Newly imported IDs do not receive broadcasts until they interact. This does not import message history or grant course access. After switching, the admin can also send a private document with the caption /importusers.

Only after verifying a backup and authorizing the switch, release the old webhook and set TELEGRAM_MODE=active, then redeploy. The app refuses to overwrite another service’s webhook. It keeps pending updates. Do not delete the Telegram bot.

## Encrypted migration

The one-time production transfer uses a sensitive PROFILE_ARCHIVE_KEY and a temporary encrypted PROFILE_IMPORT. Keep the key stable for access to the encrypted source snapshots. Never put either value or the source files in Git. The transfer verifies the committed archive against the input. The production migration has finished. Automatic import and webhook takeover are now disabled. The import helper remains available for offline verification. The archive is excluded from application exports and removed on confirmed account erasure. Old channel status is historical only. Returning users verify current membership before gaining access.

## Chat and catalog

The admin private chat uses /admin, /inbox and /exportall. The full CSV includes available archived contact numbers. Keep it private. /export remains the basic export. Student commands include /menu, /courses, /mycourses and /cancel. Ordinary direct messages and media reach the admin inbox independently of /feed. The inbox records a unique sender and message pair, supports replying to the card or attachment, and queues delivery retries. Payment proof and structured study steps stay in their dedicated flows. Privacy and deletion controls remain available before membership. The Mini App requires Telegram-signed launch data and current backup-channel membership for catalog data.

Run python -m unittest test_startup and, separately with aiosqlite installed, python check_flows.py for simulated chat tests. No production credentials are required.
