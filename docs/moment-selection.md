# Finding stronger moments

Use Gemini to watch and listen for candidates, then judge the actual source before offering a clip. A model's score is an editorial opinion, not a forecast of views. Check the campaign's allowed footage and used moments; do not fill a quota with weak picks.

The default follows the existing Claude Code workflow. Start with `gemini_watch.py` and the owner's Gemini key. For spoken material, save the scan with `--out`. When the scan has a source URL matching the campaign captions, pass it to `topic_scan.py` with `--moments` so the topic scan works from verified source windows. Review the aligned dialogue before showing the pick. For local episodic footage without matching caption URLs, check the source audio and frames directly. Use `gemini_watch.py --visual` for montages and check the visual claims against the footage.

The original `find_moments.py` remains available for a rules-aware scan of several source videos with a specific focus, such as funny or entertaining moments.

For each candidate, identify the opening, the development and the concrete payoff with source timestamps. Ask whether a stranger can understand the stakes and retell what happened. A hook may provide brief truthful context, but must not promise a reveal that is absent from the footage. Keep real dialogue in order and check it against audio; model timestamps and transcripts are approximate until verified.

For film scenes, look for an understandable conflict, reversal, choice, reveal, joke or visible outcome. Strong acting, screaming, a dramatic line or an explosion alone is not a payoff. For interviews, look for a specific question answered, a supported surprising claim, useful insight or complete story. A famous name helps only if it actually matters to the moment. Visual montages need clear progression and a satisfying finish even if there is no dialogue.

Rank by the strength of the opening, clarity, payoff, emotional pull and what the video actually shows. Reject moments that require unexplained lore, a missing scene or invented lines. Prefer fewer strong candidates to ten weak ones. Review actual retention and audience response when available rather than treating the rubric as a guarantee.

For an optional second opinion on scripted footage, use `find_moments.py --scene-search` with `--source-dir` set to the approved library inside `resource-materials`. Use `--only` to pick one export per scene and `--scan-only` to save the shortlist. The Blade Runner trial did not beat the default workflow. Check any surviving picks against campaign history and the source.

References: [YouTube on Shorts and storytelling](https://blog.youtube/creator-and-artist-stories/five-tips-to-master-shorts/); [Google's video understanding guidance on timestamps and frame sampling](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/capabilities/video-understanding); [practical standalone clip and payoff guidance](https://www.usepodswitch.com/blog/how-to-make-podcast-clips-go-viral).
