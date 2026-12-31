# Running several live streams at once: research, 2026-12-31

One snapshot from the YouTube Data API, about 12:30 am Pacific, New Year's Eve. 14 searches found
551 channels that were live, running 2,074 streams. Limits: search favours streams that already do
well, sleep content is high at this hour, streams that failed and were ended are not counted, and
bought ads cannot be ruled out.

## How common
- 329 of 551 channels (60%) run more than one stream. 41 run 10 or more.
- YouTube allows 10 active streams per channel and 3 per stream key (support.google.com/youtube/answer/2474026).

## Does it work?
Focus music channels under 25,000 subscribers (titles about focus or deep work, no jazz, lofi, sleep, rain):

| Streams at once | Channels | Best stream has 10+ watching | Best stream has 50+ |
|---|---|---|---|
| 1 | 26 | 5 | 4 |
| 2 to 3 | 22 | 4 | 4 |
| 4 or more | 21 | 10 | 4 |

- Of the 151 extra streams (everything but each channel's best), 106 had 0 or 1 watching and 6 had 10 or more.
- Where the best stream had 10+, it held a median 78% of that channel's viewers.
- All pure focus streams: 62% had 0 or 1 watching, 14% had 10+, 7% had 50+.
- All themes, channels under 15,000 subs: streams 91+ days old had 10+ watching 50% of the time, against
  21% in the first two days. Partly survivors: weak streams get ended.

## Same theme against different themes (examples, not proof)
- Same: Night Console 157, then nine at 2 to 7. Work Mode Audio 101, then six at 0 to 9.
  Deep Focus Works 188, then five at 1 to 6. Deep Citadel, nine streams, best 17.
- Two hits on similar themes do happen: Calm Focus Music 347 and 86, Focus Music Flow 249, 130 and 38.
- Different: Calm Lofi Room (since July 2026, 11,900 subs) winter cabin 1,286, rainy cafe 299,
  study room 157, sleep 119, jazz bar 12, gaming 8.

## Close to our look
- Desk and window: Deep Work Ambience State, 133 subs, 195 watching, 11 days old. Deep Flow Lab, 141 subs, 106 watching.
- Pool at night, no desk, chillout lounge music: Nightscape Lounge 125, Auralite Lounge 199, Upscale Lounge
  (sunset beach) 234. Each runs one stream.

## Rules that matter
- Spam policy (answer/2801973) gives as an example "Channels that use the exact same background music and
  repetitive AI generated imagery across many videos". A few variations are fine.
- Monetization (answer/1311392) covers live streams and wants each video "materially varied".
- So a second stream needs its own scene AND its own songs.

## Recommendation
1. Leave the Deep Work stream alone.
2. Add one stream with a different job: villa pool at night, no desk, chillout lounge, for evenings.
   Own songs, not the 131 already playing.
3. Judge both on January 21. No third stream until one of them averages 10+.
4. The streamer runs one stream per channel today; it needs a small change to run two.
   Each adds about 65 GB of upload a day.
Pictures: live-winners-2026-12-31.png and live-extra-streams-2026-12-31.png.

## Built the same night
- Second stream slot "lounge": own service (com.ambihub.live.lounge), own files (live/<channel>/lounge/), own songs
  (music/<channel>__lounge/). A public second stream is refused unless it uses its own songs.
- Suno had 0 downloads left until January 18, so the 131 approved songs were split: 86 on Deep Work (5.6 hours),
  45 on the lounge (3.1 hours), none on both. Long videos can still use all of them.
- Scene: night pool, in "Edited Videos/live-scenes/night-pool/". Private test with both streams at once: both healthy.
- Public since 1:21 am Pacific, Dec 31, with the owner's yes: https://youtu.be/tvHMgYOAMpQ
  "Chill Lounge Music to Relax & Unwind | 24/7 Night Villa Pool". Judge with Deep Work on January 21.
