# Growth plan: TikTok and YouTube live

> **Changed 2026-12-26:** the owner rejected the 116 songs made in AmbiHub. They are set aside
> and must not be used in videos, clips or the stream. Where this plan relies on them, use the
> older songs. Prompts to match: `docs/original-suno-prompts.md`. The five TikTok clips now
> use older songs (swapped 2026-12-26) and wait for the owner to review them.

Written 2026-12-25. The numbers behind it are in [live-and-social-growth.md](live-and-social-growth.md).
The live stream went public on Dec 31, 2026 (see below).

## The plan in short
| | YouTube live | TikTok and Shorts |
|---|---|---|
| Job | Views and watch time | New people finding us |
| What | One 24/7 stream | 4 vertical clips a week, same clip on both |
| First check | After 3 weeks | After 16 clips (4 weeks) |
| Keep going if | 10 or more people watching on average | At least 3 clips beat 1,000 views on either app |
| If not | New scene and title, up to 3 tries | Change the format, not just the scene |
| Cost | $0 on our Mac, up to about $23 for more songs | $0 a clip |

The pass marks are our own targets, not industry rules. Most focus streams fail:
70% of the 209 we sampled had one viewer or none.

## Part 1: YouTube live

### The first stream
- **Scene:** a desk in the villa at night, glowing pool behind it, one warm lamp.
  Work Mode Audio's 1.24M-view stream is this look.
- **Title:** "Deep Work Music for Work, Study & Coding | 24/7 Night Villa".
  The best small-channel streams nearly all lead with "Deep Work", "Deep Focus" or
  "Hyperfocus" and then say who it is for. No CEO MODE.
- **Thumbnail:** two words on the same scene, for example "DEEP WORK".
- **Music:** at least 12 hours before anything repeats, shuffled again each day.
- **On screen:** the scene only, plus a small channel name.
- **Description and pinned chat:** links to our best full videos.

### Rules for running it
- Do not restart a stream that is working. A new stream starts from zero.
- Change one thing per try: first the title and thumbnail, then the scene.
- Try 2 is the snowy villa if it is still winter. Try 3 is a pool view with no desk.
- Add a second stream only when the first passes the check.

### What is built (Dec 26)
- `dashboard/live_stream.py`, run as its own service (`scripts/install_live.sh`), so the
  dashboard can restart without cutting a stream. Controls are on the Live page.
- It reconnects by itself, keeps the same broadcast, and sends a Telegram alert after
  2 minutes down and again when it is back.
- It plays the approved songs only (136 songs, about 9 hours, all from Dec 2025 to Jan 2026).
- It uploads about 65 GB a day, close to 2 TB a month. Check the internet plan for a cap.
- A private 24-hour test started Dec 26 at 12:19 am. It finished: 23.68 hours sent, 3 reconnects in the first 25 minutes, none after.

### Public since Dec 31, 2026
- Owner said to start it. On air 12:25 am Pacific, Dec 31: https://youtu.be/UpkPNcBpLmE
- Thumbnail "DEEP WORK" on the same scene, AI content label on, runs until stopped.
- 131 songs, 8.7 hours before anything repeats. The target is still 12.
- Judge on January 21: 10 or more people watching on average keeps it.

### Toward monetization
A 24/7 stream probably does not count toward YouTube's 4,000 hours, because streams over
12 hours may not be saved. Once a stream passes the check, add a daily 11-hour stream that
saves as a video. About 4 people watching on average would reach 4,000 hours in 90 days.
YouTube also wants 1,000 subscribers, and can refuse repetitive content, so scenes and
songs must keep changing.

### Music rights to settle first
> **Settled 2026-12-26:** the owner confirmed the older Suno songs were always made on the paid
> Pro plan. Suno allows commercial use of those. The notes below are history.

- 116 songs (6.1 hours) were made in AmbiHub. Its music service marks them for
  commercial use.
- 141 songs (9.3 hours) were added from the older library, and AmbiHub has no record of
  which tool or plan made them. If they came from a free plan on a service like Suno, they
  are not allowed for commercial use.
- If those cannot be confirmed, about 115 new songs at $0.20 each (about $23) gets the
  live stream to 12 hours without them.

## Part 2: TikTok and Shorts

> **Not supported by later research (2026-12-26).** Do not follow this part for TikTok. See
> [tiktok-research-2026-12-26.md](tiktok-research-2026-12-26.md); the owner agreed to that strategy on 2026-12-26.

### Setup (owner)
1. The Ultra Focus Zone TikTok account already exists. Suggested bio: "Night views and
   focus music. Full 2-hour mixes on YouTube."
2. Connect it to Blotato, so clips can be scheduled there. It must not replace the
   personal account that is connected now.

### Every clip
- Full screen, sharp, one song, just under 3 minutes (the Shorts limit).
- The song starts at a strong part. Many of ours open with 10 quiet seconds, which is
  fine in a mix and bad in a feed.
- The first line is on screen from the first frame. Three short lines in 20 seconds,
  then only the view.
- Text stays in the upper part of the screen, clear of TikTok's buttons.
- AI label on. TikTok requires it for realistic AI scenes and says it does not lower reach.
- No medical or brain-science claims.

### The five kinds of clip we are testing
| Kind | First line | Why |
|---|---|---|
| Can't start | "put this on when you can't start working" | Names the problem |
| Late night | "it's late. you still have one thing to finish." | Matches when people watch |
| Season | "snowed in. phone down. one task." | Fits winter |
| Busy mind | "mind won't slow down?" | Reaches past work and study |
| Your hour | "pov: the house is quiet and nobody needs you" | Ends with a question for comments |

Add a sixth in week 2: a clip that explains a sound ("what brown noise actually sounds
like"). On one small account these got 40K to 59K views against about 1,100 to 1,500 for
its recent clips.

### Weekly rhythm
- Post Sunday, Monday, Wednesday and Thursday evenings. This is a starting guess; move to
  the times our own numbers favour after 16 clips.
- Reply to every comment for the first month.
- When a clip gets 3 times our usual views, make 3 more with the same kind of first line
  and a new scene.
- Drop any kind that fails 3 times.

### TikTok LIVE
Wait until about 1,000 followers. Then test 2 hours on two evenings, with someone
answering chat. Looping video shown as live can lose monetization and reach there, so it is
for being found, not for income. Do not run it 24/7.

## Order of work
1. Owner reviews the five clips and connects the TikTok account to Blotato.
2. Finish the 24-hour private live test (running since Dec 26).
3. Post the first clips to TikTok and Shorts.
4. Go live publicly.
5. Add text lines, strong song starts and scheduled posting to AmbiHub's own vertical
   video maker, so this runs without hand work.
6. Check clips after 16 posts, and the stream after 3 weeks.

## Numbers to watch each week
- **Live:** average people watching, watch hours, new subscribers.
- **Clips:** views after 3 days, average watch time, new followers.
- **Channel:** subscribers (69 today) and typical views on a long video (94 today).

## First five captions
1. Put this on when you can't start. Full 2-hour mixes on YouTube: Ultra Focus Zone. #focusmusic #deepwork #studymusic
2. One more thing, then you're done. What are you finishing tonight? #latenight #focusmusic #workmusic
3. Snowed in with one task. What's yours? #winterambience #focusmusic #deepwork
4. For the nights your mind won't slow down. #calmmusic #ambientmusic #nightambience
5. The house is quiet. What are you working on tonight? #deepwork #focusmusic #nightambience
