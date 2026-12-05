"""RemoteHunt: find fresh remote jobs, score them, alert, review on a dashboard.

  python run.py            poller (every poll_minutes) + dashboard on http://localhost:8000
  python run.py once       one poll, print the summary, exit
  python run.py test-chat  send a test message to GCHAT_WEBHOOK_URL
"""
import json
import logging
import os
import sys
import threading

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")

from app import db  # noqa: E402
from app.poller import load_config, loop, poll_once  # noqa: E402


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    cfg, profile = load_config()
    db.init(cfg.get("presets") or cfg.get("default_preset"))
    if cmd == "once":
        print(json.dumps(poll_once(cfg, profile), indent=2))
    elif cmd == "resume":
        from app.resume import render
        out, pages, size = render(sys.argv[2] if len(sys.argv) > 2 else None)
        print(f"{out}  ({pages} page{'s' if pages != 1 else ''}, {size}pt)")
    elif cmd == "test-chat":
        # sends a sample alert (real cards, top 3 recent matches) to every webhook
        from datetime import timedelta
        from app.filters import Matcher
        from app.notify import send_gchat, send_job_cards, webhook_list
        from app.poller import dashboard_url
        from app.textutil import iso, utcnow
        urls = webhook_list(os.environ.get("GCHAT_WEBHOOK_URL"))
        if not urls:
            sys.exit("Set GCHAT_WEBHOOK_URL in .env first")
        for i, url in enumerate(urls, 1):
            order = [pr.get("name") for pr in (cfg.get("presets") or [])]
            presets = sorted(db.presets(), key=lambda p: (order.index(p["name"]) if p["name"] in order else 99, p["id"]))
            for p in presets:  # one sample tile per filter, from its last 24h of matches
                m = Matcher(dict(p["filters"], max_age_hours=24))
                sample = [j for j in db.jobs_since(iso(utcnow() - timedelta(hours=24))) if m.match(j)]
                if sample:
                    st = send_job_cards(url, dict(p, name="Sample · " + p["name"]), sample, dashboard_url(cfg))
                else:
                    st = send_gchat(url, f"RemoteHunt: no recent jobs yet for “{p['name']}”.")
                print(f"space {i}, {p['name']}: {len(sample)} jobs, status {st}")
    elif cmd == "run":
        import uvicorn
        from app.web import app
        stop = threading.Event()
        threading.Thread(target=loop, args=(stop,), daemon=True).start()
        try:
            uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", 8000)), log_level="warning")
        finally:
            stop.set()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
