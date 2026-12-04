# Campaign folder: the 1:1 layout

One folder per campaign at the repository root, named after the campaign. Nothing in it is committed (see
`.gitignore`); this skeleton is what a fresh setup copies.

```bash
cp -r templates/campaign "<campaign-name>"
python campaign.py card "<campaign-name>"     # drafts card.json from campaign-rules/, then prints it
```

Either let `campaign.py card` draft `card.json` (then check every field against the rules) or copy
`card.example.json` over it as a filled-in start — the draft leaves `"campaign"` right, a copy needs that field
changed to the folder name.

| Path | Who writes it | Purpose |
|---|---|---|
| `card.json` | `campaign.py card` drafts, you approve | the gate: platforms, required tags, length, banned items, VPN country, proof. `campaign.py check` reads only this |
| `campaign-rules/` | you (copied from the campaign page, never edited) | the source text the card is drafted and checked against |
| `resource-materials/videos.txt` | you | one YouTube link per line: the campaign's long-form sources. Ships empty and must exist: `topic_scan.py` reads it directly (`videos.example.txt` shows the format) |
| `resource-materials/footage-links.md` | you | where the clean/original files live (Drive, Dropbox, folder); episode numbers matched to links |
| `resource-materials/cta/` | you | the campaign's CTA video, appended after the edit |
| `creator.md` | `story.py` writes and extends it | who the creator is, facts kept across clips (read by every brief) |
| `word-hints.json` | you (optional) | names and slang Whisper gets wrong: `{"words": ["Name", "Brand"]}` |
| `previews/topics/` | `topic_scan.py` | each run's top-3 scripts, `.md` + `.json` |
| `previews/clips/` | `context_clip.py`, `edit_template.py` | cuts, plans, builds, QA sheets |
| `broll/` | `broll_finder.py` | per-clip b-roll pieces and search notes |
| `story/` | `story.py` | one cached story read per source video |
| `.claim` | `campaign.py claim` | which session owns the campaign (max 2 at once) |
| `status.md` | `campaign.py` | builds, finals, what was posted |

`card.example.json` has every key `campaign.py check` understands; delete what the campaign doesn't use and fill in
the rest from `campaign-rules/` by intent, not word by word.
