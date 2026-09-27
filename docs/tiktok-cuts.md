# TikTok: one song per post

Decided 2026-09-26 after research on how music accounts perform on TikTok.
Code: `dashboard/tiktok_cuts.py` (planning + render), `seo_generator.write_tiktok_captions`
(captions), `tasks.start_tiktok_cuts` (task), the "TikTok" panel on the project page.

## Format
- Opt-in after Step 3: the project page asks "Do you want to create vertical
  videos from this one?" and the operator picks how many (default 3). Not every
  track becomes a post: playlists reuse songs across long-form videos.
- Songs are chosen to avoid tracks that already have a vertical video anywhere
  on the channel (least-used first, then playlist order); the panel shows the
  order before creating. Each post is the full song (~3 min), 1080x1920, 24 fps.
- Visuals: the channel's existing animated loops, rotated across the channel so no
  two posts share one while the pool lasts (36 loops today). Full-screen center
  crop of the 16:9 loop (operator's choice; it upscales ~3x, letterboxing was
  offered and declined). No overlays, no music bar. Audio fades out over 2 s.
- Nothing new is generated, so the visual cost per post is zero. A render takes
  ~20 s per song with hardware encoding.

## Captions
Written from the same research pack as the YouTube SEO in one Claude call per
playlist (~$0.10): first 100 characters carry the search phrase and hook, track
name mentioned, one to three specific hashtags, no URLs (not clickable), the
full hour is pointed to by channel name, openings vary across the set, same
honesty rules as the YouTube writer. Editable per post in the panel.

## Why (research summary)
- TikTok's API caps uploads at 10 min and 4 GB; the 1-hour video cannot go
  through it, and completion rate (the top ranking signal) collapses on long videos.
- Median views peak at 2 to 3 minutes; videos over 60 s get ~43% more reach than
  30 to 60 s clips (Buffer, 1.1M posts). One full track lands in that window.
- For music accounts the original sound is the discovery engine: each post creates
  a reusable sound page; others can reuse it up to its own length. Eighteen
  single-track posts yield eighteen sounds, one mix yields one unusable one.
- 2 to 5 posts a week is the efficient cadence (Buffer, 11.4M posts); a single
  long-form project supplies a month of posts.
- Since Sept 2025 TikTok strikes unlabeled AI visuals: every post must carry the
  AI label (`is_aigc` in the Direct Post API).

## Not built yet
- Posting: TikTok Content Posting API via OAuth (Login Kit, `video.publish`).
  Needs a TikTok for Developers app (client key/secret). Until TikTok audits the
  app, every post lands private (SELF_ONLY) and is flipped public by hand. No
  scheduled publish exists on TikTok, so our scheduler posts at the planned time.
  Each cut already carries a `tiktok` block (status, scheduled_at, post_id, url).
- Autopilot: stage exists behind the channel autopilot setting `tiktok_count`
  (0 = off, default); no UI control yet.
- Feedback loop from TikTok analytics (completion, saves, sound uses) into the research.
