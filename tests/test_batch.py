"""Dry-run tests for publish.py lane-aware scheduler and watchdog.py (no live uploads, no CR submits, no real ntfy)."""

import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import publish as pub  # noqa: E402


def run():
    s_norm = ROOT / "zz-scratch-auto-qa"
    s_draft = ROOT / "zz-scratch-draft-qa"
    s_proof = ROOT / "zz-scratch-proof-qa"
    tmp = ROOT / ".scratch" / "phase2_qa"
    for d in (s_norm, s_draft, s_proof, tmp):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    try:
        for d, draft, proof in (
            (s_norm, False, ""),
            (s_draft, True, ""),
            (s_proof, False, "analytics screenshot after 24h"),
        ):
            (d / "campaign-rules").mkdir()
            (d / "campaign-rules" / "rules.md").write_text(
                "Platform: YouTube Shorts\n"
                "https://contentrewards.com/c/campaigns/11111111-2222-3333-4444-555555555555\n"
                + ("Drafts must be approved before posting.\n" if draft else ""),
                encoding="utf-8",
            )
            (d / "card.json").write_text(
                json.dumps(
                    {
                        "campaign": d.name,
                        "approved_by_owner": True,
                        "live_checked_at": time.time(),
                        "platforms": ["youtube"],
                        "title_must_have": [],
                        "description_must_have": [],
                        "on_screen_must_have": [],
                        "mention_channels": {},
                        "only_sources": [],
                        "length_s": [1, 60],
                        "vpn_country": ["US"],
                        "tier1_vpn": False,
                        "draft_approval": draft,
                        "proof_needed": proof,
                        "banned": [],
                        "extra_rules": [],
                        "style": {},
                        "approved_plan": "",
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

        # 1. Lane-aware scheduler: 2h gap, verified 3/day, unverified 2/day, live channel counts, YT daily cap hit
        tz = pub._local_tz()
        now = datetime(2026, 12, 6, 9, 0, tzinfo=tz)
        start_dt = datetime(2026, 12, 6, 11, 0, tzinfo=tz)
        hist = {
            "ch-verified": [{"video_id": "LIVE0000001", "published_at": "2026-12-06T10:00:00+08:00"}],
            "ch-unverified": [{"video_id": "LIVE0000002", "published_at": "2026-12-06T10:00:00+08:00"}],
            "ch-capped": [],
        }

        def mk_job(ch, n):
            return {
                "campaign": s_norm.name,
                "dest": "youtube",
                "account": ch,
                "clip": {"path": tmp / f"{n}.mp4", "title": f"Clip {n}"},
                "name": f"{n}.mp4",
            }

        jobs = [
            mk_job("ch-verified", "v1"),
            mk_job("ch-verified", "v2"),
            mk_job("ch-verified", "v3"),
            mk_job("ch-unverified", "u1"),
            mk_job("ch-unverified", "u2"),
            mk_job("ch-capped", "c1"),
        ]
        log_entries = [{"type": "daily_limit_hit", "account": "ch-capped", "date": "2026-12-06"}]
        planned = pub.plan_schedule_slots(
            jobs,
            start_dt,
            hist,
            {"unverified_channels": ["ch-unverified"]},
            now=now,
            log_entries=log_entries,
            plan_dir=tmp / "plans",
        )
        print("=== SCHEDULER PLAN RESULTS ===")
        for sl in planned:
            print(f"  {sl['name']:8} ch={sl['account']:14} ok={sl['ok']} at={sl['publish_at']} live={sl['live_count']} | {sl['reason']}")

        assert planned[0]["ok"] and "12:00:00" in planned[0]["publish_at"], "v1 must shift to 12:00 (2h after 10:00 live)"
        assert planned[1]["ok"] and "14:00:00" in planned[1]["publish_at"], "v2 must space +2h to 14:00"
        assert not planned[2]["ok"] and "3/3" in planned[2]["reason"], "v3 must overflow verified 3/day cap"
        assert planned[3]["ok"] and "12:05:00" in planned[3]["publish_at"], "u1 must stagger +5m after ch-verified 12:00 -> 12:05"
        assert not planned[4]["ok"] and "2/2" in planned[4]["reason"], "u2 must overflow unverified 2/day cap"
        assert not planned[5]["ok"] and "daily upload limit" in planned[5]["reason"].lower(), "c1 must stop on YT daily cap"

        written = pub.record_channel_plan(planned, batch_confirmed=True, dry_run=True, plan_dir=tmp / "plans")
        assert len(written) == 1 and written[0].is_file(), "day plan JSON must be recorded once"
        plan_obj = json.loads(written[0].read_text(encoding="utf-8"))
        assert set(plan_obj["channels"].keys()) == {"ch-verified", "ch-unverified", "ch-capped"}
        print("OK   scheduler 2h gap, verified 3/day, unverified 2/day, live count, YT cap, day plan recorded")

        # 2. Watchdog outside window
        wlog = tmp / "publish-log.jsonl"
        wstate = tmp / "watchdog-state.json"
        wlog.write_text(
            "\n".join(
                json.dumps(x)
                for x in [
                    {
                        "type": "post", "dest": "youtube", "status": "scheduled",
                        "campaign": s_norm.name, "account": "ch-verified",
                        "video_id": "VID_AUTO_01", "url": "https://www.youtube.com/shorts/VID_AUTO_01",
                        "title": "Auto Clip 1", "publish_at": "2026-12-06T12:00:00+08:00",
                    },
                    {
                        "type": "post", "dest": "youtube", "status": "scheduled",
                        "campaign": s_draft.name, "account": "ch-verified",
                        "video_id": "VID_DRFT_02", "url": "https://www.youtube.com/shorts/VID_DRFT_02",
                        "title": "Draft Clip 2", "publish_at": "2026-12-06T12:00:00+08:00",
                    },
                    {
                        "type": "post", "dest": "youtube", "status": "scheduled",
                        "campaign": s_proof.name, "account": "ch-verified",
                        "video_id": "VID_PRUF_03", "url": "https://www.youtube.com/shorts/VID_PRUF_03",
                        "title": "Proof Clip 3", "publish_at": "2026-12-06T12:00:00+08:00",
                    },
                ]
            ) + "\n",
            encoding="utf-8",
        )
        m_status = tmp / "mock_status.json"
        m_status.write_text(
            json.dumps(
                {
                    "VID_AUTO_01": {"privacy": "public", "upload_status": "processed"},
                    "VID_DRFT_02": {"privacy": "public", "upload_status": "processed"},
                    "VID_PRUF_03": {"privacy": "public", "upload_status": "processed"},
                }
            ),
            encoding="utf-8",
        )
        m_cr = tmp / "mock_cr.json"
        m_cr.write_text(
            json.dumps(
                {
                    "VID_AUTO_01": {"status": "submitted", "detail": "Content Rewards showed 'Clip submitted'", "verified": True},
                }
            ),
            encoding="utf-8",
        )

        r_out = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "--once", "--dry-run",
                "--window", "09:00-22:00", "--now", "2026-12-06 03:30",
                "--log-file", str(wlog), "--state-file", str(wstate),
                "--mock-status", str(m_status), "--mock-cr", str(m_cr),
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_out.returncode == 0 and "Outside auto-submit window" in r_out.stdout, r_out.stdout + r_out.stderr
        print("OK   watchdog skips outside auto-submit window")

        # 3. Watchdog inside window: auto-submit + verified + ntfy Live+submitted, draft & proof excluded -> urgent manual flag
        r_in = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "--once", "--dry-run",
                "--window", "09:00-22:00", "--now", "2026-12-06 14:05",
                "--log-file", str(wlog), "--state-file", str(wstate),
                "--mock-status", str(m_status), "--mock-cr", str(m_cr),
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_in.returncode == 0, r_in.stdout + r_in.stderr
        assert "[DRY-RUN ntfy normal] Live + submitted: Auto Clip 1" in r_in.stdout, r_in.stdout
        assert "[DRY-RUN campaign.py log]" in r_in.stdout and "submitted" in r_in.stdout, r_in.stdout
        assert "MANUAL REQUIRED (excluded from auto)" in r_in.stdout and "draft_approval" in r_in.stdout, r_in.stdout
        assert "proof_needed" in r_in.stdout, r_in.stdout
        print("OK   watchdog auto-submits eligible clip and flags draft-approval & proof-needed for manual")

        # 4. Watchdog CAPTCHA / blocked -> immediate halt (exit 2), urgent ntfy, next clip untouched
        wlog2 = tmp / "publish-log-cap.jsonl"
        wstate2 = tmp / "watchdog-state-cap.json"
        wlog2.write_text(
            "\n".join(
                json.dumps(x)
                for x in [
                    {
                        "type": "post", "dest": "youtube", "status": "scheduled",
                        "campaign": s_norm.name, "account": "ch-verified",
                        "video_id": "VID_CAP_01", "url": "https://www.youtube.com/shorts/VID_CAP_01",
                        "title": "Captcha Clip 1", "publish_at": "2026-12-06T12:00:00+08:00",
                    },
                    {
                        "type": "post", "dest": "youtube", "status": "scheduled",
                        "campaign": s_norm.name, "account": "ch-verified",
                        "video_id": "VID_NEXT_02", "url": "https://www.youtube.com/shorts/VID_NEXT_02",
                        "title": "Untouched Clip 2", "publish_at": "2026-12-06T12:00:00+08:00",
                    },
                ]
            ) + "\n",
            encoding="utf-8",
        )
        m_status2 = tmp / "mock_status2.json"
        m_status2.write_text(
            json.dumps(
                {
                    "VID_CAP_01": {"privacy": "public", "upload_status": "processed"},
                    "VID_NEXT_02": {"privacy": "public", "upload_status": "processed"},
                }
            ),
            encoding="utf-8",
        )
        m_cr2 = tmp / "mock_cr2.json"
        m_cr2.write_text(
            json.dumps(
                {
                    "VID_CAP_01": {
                        "status": "blocked",
                        "detail": "STOPPED, nothing else touched: the page shows a CAPTCHA / unusual-activity check",
                        "verified": False,
                    },
                }
            ),
            encoding="utf-8",
        )
        r_cap = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "--once", "--dry-run",
                "--window", "09:00-22:00", "--now", "2026-12-06 14:05",
                "--log-file", str(wlog2), "--state-file", str(wstate2),
                "--mock-status", str(m_status2), "--mock-cr", str(m_cr2),
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_cap.returncode == 2, r_cap.stdout + r_cap.stderr
        assert "[DRY-RUN ntfy URGENT] STOPPED (CAPTCHA / block)" in r_cap.stdout, r_cap.stdout
        assert "Untouched Clip 2" not in r_cap.stdout, r_cap.stdout
        print("OK   watchdog halts immediately on CAPTCHA/block with urgent ntfy and leaves next clip untouched")

        # 5. Studio-scheduled `watchdog.py add` (+3 min delay, public_url mode, hold timeout >15 min)
        qfile = tmp / "watchdog-queue.jsonl"
        qstate = tmp / "watchdog-state-q.json"
        r_add1 = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "add", s_norm.name,
                "https://youtube.com/shorts/STUDIO_0001", "--at", "2026-12-06 14:00",
                "--title", "Studio Short 1", "--queue-file", str(qfile), "--now", "2026-12-06 10:00",
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_add1.returncode == 0 and "14:03" in r_add1.stdout, r_add1.stdout + r_add1.stderr
        r_add2 = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "add", s_norm.name,
                "https://youtube.com/shorts/STUDIO_HOLD", "--at", "2026-12-06 14:00",
                "--title", "Held Short 2", "--queue-file", str(qfile), "--now", "2026-12-06 10:00",
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_add2.returncode == 0, r_add2.stdout + r_add2.stderr

        m_qstatus = tmp / "mock_qstatus.json"
        m_qstatus.write_text(
            json.dumps({
                "STUDIO_0001": {"privacy": "public", "upload_status": "processed"},
                "STUDIO_HOLD": {"privacy": "private", "upload_status": "scheduled_or_private"},
            }),
            encoding="utf-8",
        )
        m_qcr = tmp / "mock_qcr.json"
        m_qcr.write_text(
            json.dumps({
                "STUDIO_0001": {"status": "submitted", "detail": "Content Rewards showed 'Clip submitted'", "verified": True},
            }),
            encoding="utf-8",
        )
        # Before +3 min (14:01): must wait without submitting
        r_early = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "--once", "--dry-run",
                "--window", "09:00-22:00", "--now", "2026-12-06 14:01",
                "--log-file", str(tmp / "empty.jsonl"), "--queue-file", str(qfile), "--state-file", str(qstate),
                "--mock-status", str(m_qstatus), "--mock-cr", str(m_qcr),
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_early.returncode == 0 and "waiting until 14:03" in r_early.stdout and "Live + submitted" not in r_early.stdout, r_early.stdout
        # At +3 min (14:03): STUDIO_0001 submits; STUDIO_HOLD still waits
        r_fire = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "--once", "--dry-run",
                "--window", "09:00-22:00", "--now", "2026-12-06 14:03",
                "--log-file", str(tmp / "empty.jsonl"), "--queue-file", str(qfile), "--state-file", str(qstate),
                "--mock-status", str(m_qstatus), "--mock-cr", str(m_qcr),
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_fire.returncode == 0 and "Live + submitted: Studio Short 1" in r_fire.stdout, r_fire.stdout
        # At +16 min (14:16): STUDIO_HOLD triggers urgent HOLD ALERT
        r_hold = subprocess.run(
            [
                sys.executable, str(ROOT / "watchdog.py"), "--once", "--dry-run",
                "--window", "09:00-22:00", "--now", "2026-12-06 14:16",
                "--log-file", str(tmp / "empty.jsonl"), "--queue-file", str(qfile), "--state-file", str(qstate),
                "--mock-status", str(m_qstatus), "--mock-cr", str(m_qcr),
            ],
            capture_output=True, text=True, cwd=str(ROOT),
        )
        assert r_hold.returncode == 0 and "HOLD ALERT" in r_hold.stdout and "[DRY-RUN ntfy URGENT]" in r_hold.stdout, r_hold.stdout
        print("OK   watchdog add +3m queue waits early, auto-submits at +3m, and alerts urgently on >15m hold")

        # 6. strip.py auto-shrink (1800x1710 -> <=1400; *_hd*.png kept full size)
        import strip as strip_mod
        from PIL import Image
        big_png = tmp / "test_strip_1.png"
        hd_png = tmp / "test_strip_hd_1.png"
        Image.new("RGB", (1800, 1710), (30, 30, 30)).save(big_png)
        Image.new("RGB", (1800, 1710), (30, 30, 30)).save(hd_png)
        strip_mod.shrink_sheet(big_png)
        strip_mod.shrink_sheet(hd_png)
        with Image.open(big_png) as im:
            assert max(im.size) == 1400, f"expected max 1400, got {im.size}"
        with Image.open(hd_png) as im:
            assert im.size == (1800, 1710), f"expected HD untouched, got {im.size}"
        print("OK   strip.py shrinks sheets to 1400 px max (all CLIs) and preserves *_hd*")

        print("\nPASS: scheduled publishing planner, watchdog (+3m & API) & strip auto-shrink suite")
    finally:
        for d in (s_norm, s_draft, s_proof, tmp):
            if d.exists():
                shutil.rmtree(d)


if __name__ == "__main__":
    run()
