# RemoteHunt

Finds remote jobs within minutes of posting, scores them against your profile, alerts
Google Chat, and gives you a dashboard to review and apply. You submit every application yourself.

## Run

```bash
cd ~/Projects/remotehunt
cp .env.example .env            # add GEMINI_API_KEY and GCHAT_WEBHOOK_URL (both optional)
.venv/bin/python run.py         # checks every 10 min + dashboard at http://localhost:8000
.venv/bin/python run.py once    # a single check, prints a summary
.venv/bin/python run.py test-chat   # send a test message to GCHAT_WEBHOOK_URL
```

It only checks while it's running. For the 2-3 hour window, keep it running (or host it; see below).

## How it works

1. **Fetch** (every `poll_minutes`): Himalayas search limited to India-eligible jobs, Himalayas
   latest, RemoteOK, We Work Remotely, Jobicy, HN "Who is hiring", and ~90 company boards on
   Greenhouse / Lever / Ashby. Remotive is off: its free API delays jobs by 24h.
2. **Tag & dedupe**: location text becomes region tags (worldwide, india, apac, emea, americas,
   other, unknown); the same company + title from two feeds is kept once.
3. **Score**: keyword fit from `profile.yaml` (title, skills, location; penalties for senior
   titles and 4+ years). With `GEMINI_API_KEY`, jobs passing a filter also get a Gemini score,
   verdict, strengths and gaps.
4. **Alert**: each saved filter with alerts on posts new matches to Google Chat (its own webhook
   or the default one), once per job.
5. **Review**: dashboard with filters, statuses New / Shortlisted / Applied / Skipped.

## Files

- `config.yaml`: sources, company boards, Himalayas search terms, Gemini models, default filter
- `profile.yaml`: your master profile (scoring now, tailored resumes in step 2)
- `data/remotehunt.db`: SQLite database (jobs, filters, alert history)
- `app/`: `sources.py` fetchers, `locations.py` tagging, `filters.py`, `scoring.py`,
  `notify.py`, `poller.py`, `web.py` + `templates/`

## Next steps

- Step 2: tailored resume PDF + draft answers per job, from `profile.yaml` (rewords, never invents)
- Hosting so it runs while your laptop is off (a small always-on VM)
