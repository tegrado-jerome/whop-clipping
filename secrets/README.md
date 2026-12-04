# secrets/

Never committed (see `.gitignore`). Create these files only if you use the feature that reads them:

| File | Used by | Content |
|---|---|---|
| `gemini_key.txt` | `gemini_watch.py`, `broll_finder.py` | one free-tier Gemini API key, no quotes |
| `gemini_usage.json` | `gemini_watch.py` | request counter, created automatically |
| `ntfy_topic.txt` | `notify.py` | ntfy.sh topic name for phone alerts |
| `youtube/*.json` | `publish.py` | one OAuth token file per channel |
| `google_client.json` | `publish.py` | the OAuth client used to mint those tokens |

`accounts.json` (at the repo root, also ignored) maps a campaign name to the token names above; start from
`accounts.example.json`.
