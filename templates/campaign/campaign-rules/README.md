# campaign-rules/

Paste the campaign's own rules here, unedited, one file per source: `rules.md`, then `rules-update-<date>.md` for
every later change (a rule found in chat, on the live page or in Discord goes in here **and** into the card's
`extra_rules`).

This folder is the source text `campaign.py card` drafts from and what the agent re-reads when a rule is ambiguous.
Never edit or delete it to make a clip fit: the campaign's rules beat every other instruction.

Then:

```bash
python campaign.py card "<campaign>"      # drafts card.json from these files
# check every field against the rules + the live campaign page, show the owner, then:
python campaign.py approve "<campaign>"
python campaign.py live-checked "<campaign>" "<what you read and when>"
```
