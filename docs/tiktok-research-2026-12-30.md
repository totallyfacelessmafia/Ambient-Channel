# TikTok research, wide pass, Dec 30 2026 (Ultra Focus Zone)

Replaces the narrow Dec 26 pass, which searched only "1 hour focus music" type terms.

## How it was done
- Signed-out browser, 11 hashtags: ambience, nightambience, ambientmusic, relaxingmusic, calmvibes, focusmusic, nightvibes, ambientaesthetic, dreamscape, peacefulplaces, oceanvilla.
- 578 videos collected, 564 read (length, views, likes, followers, date, AI label).
- Limits: hashtag pages favor posts that did well, so real averages are lower. Views are lifetime. Some views may be paid. Most profile pages would not load signed out. This shows patterns, not causes.

## Length mix
391 of 564 (69%) are 30 s or less. 464 (82%) are 60 s or less. 33 (6%) are over 20 min.

## Accounts under 5,000 followers
| Type | Videos | Middle views | Under 1K | Over 100K |
|---|---|---|---|---|
| 60 s or less, no AI label | 232 | 16,400 | 31% | 33% |
| 60 s or less, AI label | 20 | 450 | 80% | 0% |
| 30 s or less, account under 500 followers | 95 | 800 | 54% | 15% |
| Over 20 min | 15 | 112,100 | 13% | 53% |
| Over 20 min, account under 500 followers | 5 | 2,412 | 20% | 20% |
| Over 20 min, posted in last 90 days | 5 | 24,400 | 20% | 40% |

Night, moon or dark in the caption, 60 s or less, no AI label: 67 videos, middle 37,300.

## Timers (covers of all 33 long videos checked by eye)
- 7 of 33 show a timer: cozyvibermusic (3), rest_hush (2), lunash1nelofi, unwind4me.
- Views with timer: 818K, 112K, 78K, 40K, 38K, 6K, 44. Middle about 40K.
- Middle of the 26 without: about 700K. Account size and age differ, so this does not prove timers hurt.
- Covers only; a timer that appears later would be missed.

## Best small example: @victorialifestylexx
82 days old, 4,820 followers, 41 posts, about one every two days. Dark, moody real-looking scenery, about 12 to 14 s, almost no caption.
32 visible posts: middle about 8,700 views, lowest 686, five over 100K, best 4.2M. Not labelled AI. Whose footage it is: unknown.

## Lives
- TikTok's LIVE monetization rules: looping or prerecorded video shown as live, AI or tool-run streams without a present creator, and passive, unattended or static streams may earn nothing. Some of the same points may be used to judge For You eligibility. Not described as an outright ban.
- Must be 18 or older to go live. TikTok support says 1,000 followers, varying by region (read through search, page not opened): https://www.tiktok.com/support/faq_detail?id=7543604790438451768&category=web_account
- Many music accounts use short clips to point at a 24/7 live on YouTube, Twitch or Kick. A few run nightly TikTok lives. No viewer counts for relaxing-music lives could be read signed out.
- @relaxwithz: a 12 s "LIVE" cabin clip has 3.2M views but 0.5% likes, against about 10% typical for short clips here. Possibly paid promotion, not proven.

## Outside data
- Socialinsider, 8M brand videos from 1K to 1M followers: middle views 1,000 at 15 to 30 s, 11,136 at 2 to 3 min. Hour videos not covered.
- Revid, already popular videos only: faceless clips reach best at 16 to 20 s.

## Sources
- https://www.tiktok.com/live/creators/en-US/rules_and_guidance/live_monetization_guidelines
- https://www.tiktok.com/community-guidelines/en/accounts-features/
- https://www.socialinsider.io/blog/how-long-are-tiktok-videos/
- https://www.revid.ai/case-studies/how-long-should-a-tiktok-be
- https://www.tiktok.com/@victorialifestylexx

## Test clips
- Found: all eight earlier shorts show the same scene (villa glass, pool, dark cliff).
- `Edited Videos/tiktok-short-mood/09-palm-coast.mp4`, built Dec 30: night clifftop, two palms, bay lights, still camera, 9.5 s, song "Deep Flow State". No villa, no pool, phone-photo look (picture model's raw mode). About $0.60. Waiting for the owner's review, not scheduled.
- Recipe: tiktok-scenes/palm-coast (make_pictures, make_loop, steady, finish). steady.py removes the slow camera creep the clip came back with.
- Owner on 09-palm-coast, Dec 30: looks great, simple, "looked so real". The bay lights are a town, kept as is.
- `Edited Videos/tiktok-short-mood/10-snow-street.mp4`, built Dec 30: snowy road, one street lamp, only the snow moves, 9.5 s, song "Ethereal Currents". About $0.60. The clip came back with its light turning yellow; snow_only.py keeps the scene still in night blue and uses only the falling snow. Waiting for the owner's review, not scheduled.
- Owner approved both clips and captions on Dec 31. Scheduled through Blotato, AI label on: palm coast Sat Jan 2, 5 pm Pacific ("Stay here a minute."); snowy street Mon Jan 4, 5 pm Pacific ("Nowhere to be tonight."), replacing 04-villa-terrace in schedule 9262994. The villa terrace file is kept, unused (its caption was "You can slow down here. #nightvibes #calm #focusmusic"). Compare with the pool clips on Jan 1 and Jan 6.
