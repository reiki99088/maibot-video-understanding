# Video note standard ("reading it ≈ watching it")

Use when the deliverable is a note that should replace watching (explainers, talks, reviews). The test:
after reading the note, does the reader know about as much as if they had watched? A timestamped list
of bullets fails this test.

## Length
- For talk, explainer or review videos, aim the body at about 40–60% of the transcript's character
  count (a 1 h talk with ~15k transcript chars gives ~6–9k chars of body). Trim filler, never the argument.

## Structure (in this order)
1. **One-line gist**: what was done, plus the 2–3 things the speaker is trying to prove.
2. **Claims**: if the title promises "debunking" or "proving" something, list each claim with the
   speaker's conclusion, the evidence and its timestamp, and whether it is shown on screen, inferred,
   or anecdotal. If the speaker never gives an explicit list, say so and derive it from the transcript.
3. **Chapters**: full prose per chapter. Keep reasoning chains, examples, numbers, analogies and
   anecdotes. Add `[mm:ss]` at key points.
4. **Glossary**: one line per term.
5. **Relevance** (optional): why this matters to the reader, if you know their interests.
6. **Credibility notes**: caption/ASR mishearings and their corrections, claims with no on-screen proof,
   limits of the frame resolution.

## Separate three kinds of statement
Keep apart: facts visible in frames; the speaker's claims or guesses; and your own added judgement.
Label anything you added as not the speaker's.

## Images
- Pick about 15–30 informative frames, copy them next to the note (for example
  `<attachments>/<videoID>/<videoID>_MMmSSs.jpg`) and embed each in the paragraph it belongs to.
- Put a caption right below each image that matches the paragraph exactly.
- A text description of a frame is not a substitute for the image.
- After writing, check that every embedded image path exists.

## Storage
- Follow the destination's template if it has one; record the pipeline (profile, frame and drill
  counts, transcript source) in the note's metadata.
- Back up an existing note before overwriting it.
