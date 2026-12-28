# Channels tab: the plan

Written December 27, 2026. Approved by Carlos the same day ("Yep, let's build it"). Step 1 is with the CRM session.

## What it is

One new page in the CRM, called **Channels**. It shows one brand at a time, with every social account that brand has.

- It opens on **Carlos Zepeda**, with YouTube at the top.
- A row of brand buttons at the top switches the whole page to another brand, **Ultra Focus Zone** or **Rey Nico**.
- Adding a brand later adds one more button. The page itself does not change.

## What you will see

```
Channels

[ Carlos Zepeda ]  [ Ultra Focus Zone ]  [ Rey Nico ]

YouTube                                        Open YouTube
  Subscribers   Views on recent videos   Next video
  Recent videos: picture, title, date, views, likes, comments

TikTok              Instagram           Facebook            LinkedIn
  Analytics           Analytics           Analytics           Not available yet
  Recent posts        Recent posts        Recent posts        Recent posts

Going out            today, and the next post on each account
Needs you            files to drag, songs to approve, videos on hold
Calendar             everything scheduled and posted for this brand, by day
```

One switch changes all of it. For each brand you get three things:

1. **Calendar:** all of that brand's posts and videos.
2. **What's going out:** today, next, and everything scheduled.
3. **Analytics:** every YouTube channel and every social account, each with its own numbers.

Rules for the page:

- Everything is clickable, and anything that needs you has a button to act on it. A video opens the video, and a hold opens the place to fix it.
- Every number shows when it was last updated.
- A missing number says "Not available yet". It never shows 0 or a guess.
- Watch time and where viewers come from say "Needs sign-in" until YouTube's owner sign-in is set up.
- An account says "Connected" only once its real numbers show. Until then it says "Not connected" or "Not available yet".
- The calendar reuses the CRM's Calendar and Posts views. There is no second kind of calendar.
- It works on the phone, like the rest of the CRM.

## Which accounts each brand has today

| | Carlos Zepeda | Ultra Focus Zone | Rey Nico |
|---|---|---|---|
| YouTube | The Carlos Zepeda AI | Ultra Focus Zone | Has a channel, details to be filled in |
| TikTok | @thecarloszepeda | @ultrafocuszone | Still warming up |
| Instagram | @thecarloszepeda | None connected | To be filled in |
| Facebook | Carlos Zepeda page | None connected | Has a page, details to be filled in |
| LinkedIn | Carlos Zepeda | None connected | To be filled in |

Rey Nico's details come from the Rey session, after the tab is built.

For the first two brands, these are the accounts connected in Blotato, plus the Ultra Focus Zone YouTube channel that AmbiHub posts to.

## Where each brand's schedule comes from

| Brand | What | Where it is really scheduled | Ready to read? |
|---|---|---|---|
| Carlos Zepeda | All posts | The CRM's own Calendar and Posts pages, sent through Blotato | Yes, already in the CRM |
| Ultra Focus Zone | YouTube videos | AmbiHub | Yes, needs a small link to the CRM |
| Ultra Focus Zone | TikTok short clips | Blotato | Yes |
| Ultra Focus Zone | TikTok hour videos | TikTok Studio, by hand | Only through our own list |
| Ultra Focus Zone | Instagram, Facebook, LinkedIn | Nowhere | Not connected |
| Rey Nico | Videos and Facebook posts | Scheduled by its own Claude session, reported as loaded through January 9. Where that schedule is kept is not checked yet | Not connected |

## Can we get the numbers? What the checks found

| Platform | Result | Where the numbers come from |
|---|---|---|
| YouTube | **Yes** | YouTube's public numbers: subscribers, and views, likes and comments per video |
| Instagram, Facebook | **Should work, not seen yet** | Blotato says it collects them. There were no published posts in the last month to test with |
| TikTok short clips | **Not known yet** | They post through Blotato. Its description does not list TikTok, but it also leaves out YouTube, which does work. The first clip posts December 28, so we can test it that week |
| TikTok hour videos | **Not through Blotato** | They are uploaded by hand in TikTok Studio, so Blotato does not know about them |
| LinkedIn | **No** | All six LinkedIn posts checked came back with no numbers |
| Followers on TikTok, Instagram, Facebook, LinkedIn | **Not found** | Nothing we checked in Blotato gives follower counts |

Blotato's numbers are not live. On the one YouTube video that had numbers, they were updated about once a week.

**If TikTok does not come through Blotato,** the other way is TikTok's own connection. It offers views, likes, comments, shares and followers, and would cover the hour videos too. TikTok has to approve an app first. We have not confirmed how long that takes, or whether it can be used on your own account before approval. Until then the page links to TikTok Studio.

## YouTube's rules

We could read only part of YouTube's policy word for word. The points marked * come from a summary, so they need checking against the full text before step 1 is built.

- Numbers read without the channel owner signing in can be kept for only 30 days*. So the page shows recent numbers and does not build a long history from them.
- Adding channels with different owners into one total is not allowed*. Showing one brand at a time avoids this, so there will be no "all brands" total.
- YouTube's numbers and other platforms' numbers must be clearly labeled*. Each platform gets its own box.

## How the pieces connect

- **CRM:** holds the new page. It only reads. It never posts, changes or deletes anything.
- **YouTube:** public numbers for both channels. These need no sign-in, so this is not a second YouTube connection. They use the YouTube key the CRM side already has, which has a daily limit it shares with the morning video research.
- **Blotato:** what is scheduled and published, and its numbers. The CRM already has code that reads these for your own brand's posts, so we extend it instead of starting over.
- **AmbiHub:** Ultra Focus Zone's YouTube schedule, holds and songs waiting for approval. AmbiHub and the CRM both run on your Mac, so this stays private.
- **TikTok hour videos:** a small list of what was scheduled by hand, replacing today's written log.
- **ChannelOps:** later, for deeper YouTube numbers such as watch time. Its notes say its Google connection is still in testing mode, where sign-ins run out after 7 days, so the first version should not depend on it. We switch to it once Google approves that connection. The CRM session agrees with this order.

## Build order

**Step 1. One small test: your brand.**
The page with the brand buttons, your existing calendar and scheduled posts, and real YouTube numbers for The Carlos Zepeda AI.
*Done when:* the calendar matches the Calendar page, the numbers match YouTube, and it works on your phone.

**Step 2. Ultra Focus Zone.**
The second brand with its calendar, what's going out, its YouTube numbers and the "Needs you" list.
*Done when:* every Ultra Focus Zone post for the next two weeks matches AmbiHub, Blotato and TikTok Studio.

**Step 3. Rey Nico.**
Ask the Rey session for its accounts and where its schedule is kept, then fill in the third button.
*Done when:* its next two weeks match that schedule, and its YouTube numbers match YouTube.

**Step 4. Social analytics.**
Instagram, Facebook and, if the test works, TikTok short clips.
*Done when:* five posts, checked by hand, match the platform.

**Step 5. Fill the gaps.**
Decide on the TikTok connection, add LinkedIn if a way exists, add deeper YouTube numbers, and add more brands.

## Cost

Steps 1 to 4 need no new paid tool. They use YouTube's free public numbers and the Blotato account you already pay for.

## Who builds it

The TheCarlosZepeda Launch session, because it knows the CRM. This session supplies the Ultra Focus Zone part from AmbiHub.

The new page is built in a separate copy of the CRM. That session tests it, then puts it live, so the CRM you use every day is not touched while it is being built.

## What Carlos decides

Approved December 27, 2026.
The page starts with three brands: Carlos Zepeda, Ultra Focus Zone and Rey Nico. Kiwi of The Coast and Epic are clients, so they stay in ChannelOps unless you say otherwise.
