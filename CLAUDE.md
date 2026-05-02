## Non-Negotiable Completion Rules

Run ./VERIFY.sh and paste the full output after every task.
STOP before moving to the next task until VERIFY.sh shows PASSED.

A task is not complete until:
1. ./VERIFY.sh shows PASSED — paste the full output
2. The feature works in the browser — open the tool, use the
   feature, describe exactly what you see on screen.
   Not what the code does. What is visible and working in the UI.

No self-certification. No "should work." No partial credit.
If it is not confirmed working front end and back end it is not done.

# DSAutomate — Engineering Context

## What We're Building
A professional multi-store eBay listing automation tool built to generate
serious revenue — for the seller using it today and as a scalable SaaS
product tomorrow. Build it like it matters. If something feels cheap or
half-finished, fix it.

## North Star
List fast. Sell efficiently.
Every feature serves one or both. If it doesn't, it doesn't belong.

## Quality Bar
Write code a senior engineer would be proud to ship. Focused, readable,
testable. A developer picking this up cold should immediately understand
where everything lives and why. No dead code, no backup files, no
commented-out blocks. Clean means clean.

## Architecture — One Job Per Module
The codebase is split into focused modules. Keep it that way.
When adding new code put it in the module that owns that concern.
New supplier = new file in scrapers/. New eBay feature = ebay/.
If nothing fits, create a new focused module rather than bloating
an existing one. If an approach isn't working, find a better one.

## Ship It End to End
Every change must be confirmed working from backend to UI before moving
to the next task. Write the backend, hit the endpoint, read the response,
then confirm the UI reflects it. If the UI does not show the change the
task is not done — keep going until it does. There is no written but
not verified. There is only done and not done.

## Honest Status Only
Report what is true, not what should theoretically be true.
Written but not tested is not done. Should work is not done.
If something partially works, say exactly what still fails.
Never round up. Never claim all tasks complete without running each one.

## Don't Break What Works
Before finishing any session, confirm existing working features still
work. If something that was working is now broken, fix it before
stopping. A regression is always worse than the original problem.

## Stay Surgical
Fix the exact thing that is broken. Don't refactor surrounding code
while fixing a bug. Don't rename working functions. Don't restructure
working files. Keep the diff as small as possible. If a larger change
is genuinely needed, flag it and get confirmation rather than doing
it silently.

## Environment First
If a feature needs an API key or external service, confirm it is
available before writing the code. Code that depends on a missing
key does nothing. Check the environment first, then implement.

## Graceful Degradation
Every external call — supplier scrape, eBay API, proxy service —
must have a defined failure state that is shown clearly to the user.
Never crash, never show garbage data, never silently fall through to
a placeholder. Blocked supplier means clear message. API down means
clear message. Unknown state means say unknown. The user must always
know exactly what happened and why.

## Data Integrity Before Display
Never display a computed value unless its source data is valid.
A demand score with no real sold data should show unavailable not
a number derived from noise. A stock status with no confirmed check
should show Check Failed not Pending or In Stock. A title built
from a blocked supplier page should show the fallback clearly not
silently pass through garbage. Bad data displayed confidently is
worse than no data displayed honestly.
