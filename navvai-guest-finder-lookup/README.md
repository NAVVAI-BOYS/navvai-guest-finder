# Navvai Guest Finder

One site for Navvai and every client. Each client has its own ICP, leads, contacted record and Instantly campaigns.

- **Podcast guests:** people inside the ICP who have been a guest on 2 or more podcasts lately, with the episodes as proof.
- **Hiring:** companies hiring for a role the client's offer helps with, with the job ads as proof and who to invite (the CEO plus the head of that area).
- **Find emails and send:** select leads, press Find emails (Anymailfinder, verified only), then Send to Instantly. Exporting a CSV and uploading it back still works if you prefer your own scripts.
- **Contacted record:** everyone sent, synced from Instantly or added by hand. Nobody in it comes back as a new lead.

Navvai, TradeGauge, Protected Harbor, SitePro and Skyrelis are set up on first boot with a starting ICP. Adding a client with their website drafts and saves their ICP for you (needs `ANTHROPIC_API_KEY`).

## Never the same lead twice

- A person or company already found stays one lead. New runs update it instead of adding it again.
- The contacted record (everyone sent, synced from Instantly or added by hand) keeps matches out of new results, matched by email, name, company or domain.
- Before anything goes to Instantly, every email is checked against the record, and Instantly is told to skip anyone already in the workspace.
- Free extra sources: guest tags inside podcast feeds, Podcast Index, YouTube, Reed and companies' own careers pages on Greenhouse, Lever and Ashby (list them under Companies to watch).

## Deploy on Render

1. Make a new GitHub repo and put **every file from this folder at the repo root**, including `.gitignore` and `render.yaml`. If the files sit inside a subfolder, Render never reads `render.yaml` and no disk is created.
2. In Render: New, then Blueprint, then pick the repo. It creates one web service on the Starter plan with a 1 GB disk at `/var/data`.
3. Fill in the environment values below, then deploy.
4. Open the site and log in with your `ADMIN_KEY`.

If the page shows a yellow storage banner, the disk is missing and a redeploy will wipe leads. Add a disk at `/var/data` under the service's Disks tab.

## Environment values

| Name | Needed | What it is |
|---|---|---|
| `ADMIN_KEY` | Yes | The team password for the site. The site refuses to run without it. |
| `SECRET_KEY` | Auto | Made by Render. Keeps people logged in. |
| `APIFY_TOKEN` | For hiring | Navvai's own Apify account (Settings, then API and Integrations). Runs the LinkedIn jobs scraper. |
| `ADZUNA_APP_ID` and `ADZUNA_APP_KEY` | Optional | Free from developer.adzuna.com. A second job source, useful for UK and US. |
| `INSTANTLY_API_KEY` | Optional | Navvai's Instantly key. Used for any client without its own key. Client keys go in each client's settings. |
| `ANTHROPIC_API_KEY` | Optional | Lets AI read guest names out of episode titles. Without it, pattern matching is used, which misses guests named in unusual ways. |
| `PROSPEO_API_KEY` | Optional | Cheaper first try for podcast guest emails. Only charged when it finds a verified email. Anyone it misses goes to Anymailfinder. |
| `ANYMAILFINDER_API_KEY` | For emails | Lets the app find verified emails itself (Find emails button). Only verified emails come back. |
| `PODCASTINDEX_KEY` and `PODCASTINDEX_SECRET` | Optional | Free from api.podcastindex.org. More shows than Apple alone. |
| `YOUTUBE_API_KEY` | Optional | Free from Google Cloud (YouTube Data API v3). Adds podcast episodes posted on YouTube. About 100 searches a day free. |
| `REED_API_KEY` | Optional | Free from reed.co.uk/developers. UK job ads, used when a client's countries include gb. |
| `RESEND_API_KEY` and `ALERT_EMAIL` | Optional | Emails you when a paid service runs out of credits or rejects its key. Free key from resend.com. Until you verify your domain with Resend, it can only email the address you signed up with. |
| `APIFY_ACTOR` | Optional | Defaults to `om_kh~linkedin-jobs-scraper`. Change only if you swap scrapers. |
| `AUTO_RUNS` | Optional | `1` by default. Set to `0` to stop the once a day runs. |

The hiring lane needs at least one job source. The podcast lane needs nothing, because Apple Podcasts search and podcast feeds are free.

## Running cost

- Render Starter plus the 1 GB disk.
- Apify: pay per job ad returned. Each client has a spend cap per run in its settings, $2 by default.
- Adzuna, Apple Podcasts and podcast feeds: free.
- AI guest reading, if switched on: a small charge per run on your Anthropic account.

## Adding a client

1. Press Add client, name it.
2. Under ICP and settings, fill in podcast topics, job titles to keep, roles they are hiring for, words that rule a lead out, countries and their hosts' names.
3. Add their Instantly API key and the two campaign IDs (one for podcast guests, one for hiring).
4. On the Contacted tab, press Pull everyone from this client's Instantly campaigns so past contacts never resurface.
5. Run.

## ICP score out of 10

Every lead's company website is read (free) and scored against that client's ICP. Leads under 7 are left out. Each client can raise the floor to 8 or 9.

| Part | Points | What earns them |
|---|---|---|
| Industry | 2.5 | The site or LinkedIn industry mentions the client's industry words |
| Seniority | 2.0 | The guest's title is one the client wants. Hiring leads always score this, because we invite the CEO |
| Company size | 1.5 | Staff count inside the range set. Unknown size gets 0.7 |
| Sells big deals to businesses | 2.0 | Book a demo, talk to sales, enterprise, sells to businesses. Consumer shops score 0 |
| Country | 1.0 | Based in one of the client's countries |
| Reason to reach out | 1.0 | On 3 or more shows, or 2 or more open roles |

Any word from the "rule a lead out" list caps the score at 2. The reasons for every score show under "Why" on each lead.

## Export file shapes

- **Podcast guests:** `full_name, first_name, last_name, company_name, domain, title, shows, proof, lead_key`. The domain is often blank because podcasts name the company, not its website. Your email finder can search by name plus company name.
- **Hiring:** `company_name, domain, decision_maker_category, hiring_for, proof, lead_key`. One row per person to find (`ceo`, plus `marketing`, `sales` and so on), ready for a decision maker search.

Keep the `lead_key` column through your email finder if you can. The upload then marks the right leads as contacted.

## Alerts

When Prospeo, Anymailfinder, Apify, Anthropic or Instantly runs out of credits or rejects its key, a red box appears at the top of the site with a Top up link, and an email goes out if Resend is set up. Leads that could not be looked up keep their status, so nothing is lost. Press Clear once it is sorted.

## Files

- `app.py`: the site and API
- `lanes.py`: podcast guest and hiring logic
- `sources.py`: Apple Podcasts, feeds, Apify, Adzuna, Instantly, optional AI
- `store.py`: storage on the Render disk
- `alerts.py`: out of credits and bad key alerts
- `static/index.html`: the page

## First live run: what to check

This was tested end to end against recorded sample responses, not the live services. On the first real run, check:

- The Hiring lane log shows LinkedIn jobs pulled. If Apify returns an error about input fields, the scraper may have changed its inputs. The log will say so.
- Send one small upload to a test Instantly campaign before a full file.
- Guest names look right. If many are missed, switch on `ANTHROPIC_API_KEY`.


## Podcast guests and speakers (one lane)

* One run finds podcast guests and event speakers together. Someone found in both is one lead with both reasons, and scores higher
* Event speakers: Claude searches the web for events on each event topic (or the podcast topics), across up to 8 event types (conferences, chapter events, webinars, trade shows, panels and more), 6 months back to 6 months ahead
* Every speaker name is checked on the event page that lists it. Names not on the page are dropped
* It keeps searching events round after round (12 event types, then city by city) until the number asked for is found at 7+
* It only stops early if the spend cap per run is reached (20 dollars by default, set in ICP and settings), the AI credit runs out, or 3 rounds in a row find almost no one new. The log says which

## Weekly goals

* Set "Run every day" to Yes, and set a weekly goal per lane (500 by default)
* Each daily run finds a seventh of the goal, and more when the last 7 days fell short


## Spend limits

* Per run: the event search spend cap in ICP and settings (20 dollars by default)
* Per month, all clients together: MONTHLY_SEARCH_BUDGET_USD in Render (150 by default). When it is used up, event searching stops for everyone and you get an alert
* Per day: daily runs never ask for more than DAILY_MAX people per lane (150 by default), even when catching up on a weekly goal
* Progress is saved after every search round, so a restart mid run keeps what was already found


## Email finding order (cheapest first)

Podcast guests and speakers:
1. Pattern check: the usual addresses (jane@, jane.smith@, jsmith@ and so on) are checked with MillionVerifier on Apify, about $1 per 1,000 clear answers. Used only when exactly one guess is confirmed and the domain is not catch all
2. Prospeo: charged only when it finds a verified email
3. Anymailfinder: last resort

Hiring companies: Anymailfinder finds the CEO and the head of the area (there is no name to guess from).
Set GUESS_EMAILS=0 in Render to switch the pattern check off.

## Written invite emails

* ICP and settings, Invite emails: show name, sender, optional guest list line, the ask
* Write emails (on the lead list) drafts one email per person from what was found: the episode, talk or job ad, and what the company does. House structure, no links, no dashes, first name only
* Each draft shows on its lead card to read and edit before sending
* Set "Send the written emails" to Yes, and set step 1 of the Instantly campaign to subject {{subject}} and body {{email_body}}
* With that on, leads without a written email are held back, so nobody gets a blank email
