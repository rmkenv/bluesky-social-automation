# Bluesky Climate and Energy News Auto-Poster

Posts new items from climate, energy and energy management RSS feeds to Bluesky every hour via GitHub Actions. Each post has the headline, a clickable "Read more" link, a link-preview card with the article image, and three clickable hashtags.

Feeds (edit `FEEDS` in `src/post_to_bluesky.py`):

- **Climate** – The Guardian (Climate crisis), Yale Climate Connections, Nature Climate Change
- **Energy** – Utility Dive, Canary Media, EIA Today in Energy
- **Energy management** – Facilities Dive, Higher Ed Dive, K-12 Dive, Smart Cities Dive, energy stories only (the institutional sources the [Delta T](https://buttondown.com/deltaT) newsletter reads)
- **Delta T issues** – each new issue gets its own post with "Read the issue" and "Subscribe free" links

Each feed has its own backup `hashtags`. A feed can also have a `filter`, so only matching stories are posted; the energy management feeds use `ENERGY_FILTER`.

## Setup

1. **Create a Bluesky app password** – Bluesky › Settings › Privacy and security › App passwords. Don't use your main password.
2. **Add secrets** – repo › Settings › Secrets and variables › Actions (repository secrets), or on the `Production` environment the workflow uses:
   - `BLUESKY_HANDLE` – e.g. `yourname.bsky.social` (no `@`)
   - `BLUESKY_PASSWORD` – the app password
   - `GEMINI_API_KEY` – optional; generates hashtags with Gemini
   - `OLLAMA_API_KEY` – optional; generates hashtags with [Ollama Cloud](https://docs.ollama.com/cloud) (create a key at https://ollama.com/settings/keys)
   - `GUARDIAN_API_KEY` – needed for Guardian stories, because the Guardian blocks RSS requests from GitHub. Free for non-commercial use: https://open-platform.theguardian.com/access/

   With both Gemini and Ollama keys, the second provider is the backup for the first. With neither, hashtags come from a keyword map.
3. **Enable the workflow** – Actions tab › *Bluesky RSS Poster* › *Enable workflow*. GitHub disables scheduled workflows after 60 days with no commits, so re-enable it there if it ever stops.
4. **Test it** – *Run workflow* with **dry_run** ticked. The log shows each post it would send.

## Configuration

Optional repository **variables** (Settings › Secrets and variables › Actions › Variables):

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `gemini` | Which provider to try first: `gemini` or `ollama` |
| `GEMINI_MODEL` | `gemini-flash-latest` | Gemini model for hashtags |
| `OLLAMA_MODEL` | `gpt-oss:20b` | Ollama Cloud model for hashtags; use a name from https://ollama.com/api/tags (no `-cloud` suffix) |
| `MAX_POSTS_PER_RUN` | `2` | Cap per run, so a backlog doesn't flood your timeline |

Set in the code or the workflow `env`: `MAX_ENTRY_AGE_DAYS` (default 3; older feed items are skipped) and `RETENTION_DAYS` (default 120; how long `posted_entries.json` keeps records).

Schedule: each hourly run posts at random times within 45 minutes (`POST_WINDOW_MINUTES` in the workflow; keep it below `timeout-minutes`). Manual runs post right away. To change how often it runs, edit the cron line in `.github/workflows/post_to_bluesky.yml`.

## How it works

1. Logs in to Bluesky; **the job fails** if login fails, all feeds fail, or every post fails, so GitHub emails you.
2. Fetches each feed (20 s timeout) and keeps unposted items from the last `MAX_ENTRY_AGE_DAYS`, skipping headlines already posted from another feed.
3. Posts the newest Delta T issue first if one went out in the last `MAX_ENTRY_AGE_DAYS` (outside the cap; set `NEWSLETTER_FEED_URL` / `NEWSLETTER_URL` to change it). Then rotates climate, energy and energy management stories (each feed's `topic`): never the same topic twice in a row, and the topic that has gone longest without a post goes next, oldest story first, up to `MAX_POSTS_PER_RUN`. Hashtags come from Gemini or Ollama Cloud, cleaned and filtered, topped up from the keyword map.
4. Records each post in `posted_entries.json` and commits it back.

## Local run

```bash
pip install -r requirements.txt pytest
python -m pytest -q tests
DRY_RUN=1 python src/post_to_bluesky.py
```

## Troubleshooting

- **Job green but nothing posts** – check the log for `0 entries` per feed (feed URL changed) or nothing within `MAX_ENTRY_AGE_DAYS`.
- **`Bluesky login failed`** – regenerate the app password and update the secret.
- **`Gemini hashtag generation failed`** or **`Ollama Cloud hashtag generation failed`** – posting still works with the other provider or keyword hashtags; check the key, or set `GEMINI_MODEL` / `OLLAMA_MODEL` if the model was retired.
- **`403` for The Guardian** – add the `GUARDIAN_API_KEY` secret. The other feeds keep posting without it.

## License

GPL-3.0 – see `LICENSE`.
