# Workflow lessons

One entry per clip, written right after `python retro.py "<campaign>"` appends its measurements. Read the last three
entries at the start of every session: this file is the loop that makes the next clip cheaper than the last one.

```markdown
## YYYY-MM-DD <campaign> <what the clip was> — <one-line verdict>

Measured: <tool time>, <idle gaps>, <builds> (retro.py numbers).

1. Rebuild causes: <what forced the second build, and the check that now catches it before the build>
2. Quality misses: <what looked or sounded wrong, and where in the pipeline it should have been caught>
3. Hallucinations / wrong claims: <anything said or shown that the source didn't support>
4. What worked: <keep it, don't "improve" it>
5. Top problem → fix: <the one change worth making, in code, check or rule>

Two days after posting, add the Short's Studio retention (stayed to watch %, swipe-away second) to the entry.
```

A fix that touches the editor or a shared tool lands only when `python tools_lock.py check` says OK and
`tests/test_edit.py` passes.
