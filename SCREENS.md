# Ten screens this application wants

Written 2026-09-30, after the analytics were computed and before any of them
were shown. `ANALYTICS.md` says what is worth measuring; this says where each
measurement should live, and what a person should be able to do once they are
looking at it.

The test each one has to pass: **it answers a question somebody actually has
while holding this tool.** "What is wrong with my page" is not answerable and is
not here. "Which screen cost the most steps, and what did the agent do there" is
answerable, and is.

Six of these exist. Four do not, and they are marked so, because a screen
described as if it were built is the same problem as a seam documented as if it
were finished.

---

## 1. Projects — the landing

**Exists** (`/`).

**The question.** What have I run this against, and is anything running now.

**What it shows.** One card per target: the folder or the address, the number of
runs, the newest run's thumbnail, and which target has a run in progress. Newest
activity first.

**Why it is the landing.** The unit somebody thinks in is *the application they
are testing*, not *run number 7*. A flat list of runs makes the second run
against the same site look like a different project.

---

## 2. Project — one target, every run against it

**Exists** (`/project/<id>`).

**The question.** How has this application fared over time, and what changed
between the runs.

**What it shows.** Every run against that target, newest first, each with its
thumbnail, its outcome and its step count. A button starts a new run against the
same saved target, so the second run is not a re-typing exercise.

**What it is not.** It does not open the application. A project page is a
reading surface; contact with the target happens when a run runs.

---

## 3. New run — point it at something and say what to do

**Exists** (`/new`).

**The question.** What am I about to spend, on what.

**What it shows.** The folder or address, the goal in one sentence, the agent
count, the safety settings, and the sanctioned friction. Above all of it, what
the last capability check said, because a gateway that drops images makes every
run silently worthless (see `SHIP.md` §1.1) and this is the last moment it can be
said cheaply.

---

## 4. Live run — the screen as the agent sees it

**Exists** (`/run/<id>` while the batch runs, and `/watch`).

**The question.** What is it doing right now.

**What it shows.** The newest screenshot, refreshed as the run writes it, beside
the step it belongs to. Read from the trace store rather than from the browser,
so it shows what the agent was *given*, which is the only thing that explains the
decision that followed.

---

## 5. Where to look — the analytics, per screen

**Exists**, as a section at the top of a run's page (`#where`), not as its own
route. `clickthrough/analytics.py` defines it, `report/data.py` puts it in the
blob and `report/html.py:_analytics_html` renders it.

**The question.** I have three hours. Which screen do I open first.

**What it shows.** One row per screen, worst first, with the failure rate and the
denominator beside it — `3 of 4 steps changed nothing`, never a bare percentage.
Then the three lines that are usually the whole answer: the first wrong turn per
run, where each run stopped, and every control that was described as one thing
and labelled another.

**The one rule.** A screen with fewer than three steps is reported and *not
ranked* (`MIN_STEPS_TO_RANK`). Ranking a screen on one step teaches a reader to
ignore the ranking, and the ranking is the product.

**Where it stands.** Section is built and rendered; `tests/test_app_pages.py::
ThePageSaysWhereToLook` holds the two rules that make a number readable — the
denominator, and the unranked floor. It sits after the notices that say what the
page is, and before the statistics strip.

---

## 6. Findings — ranked, each with its evidence

**Partly exists.** Findings render inside a run's report. There is no place that
ranks them across a batch.

**The question.** What is wrong, worst first, and how sure is anybody.

**What it shows.** Each finding with its severity, the screen and step it came
from, the evidence, and — separately and never blended — whether it was found by
the deterministic analyzer or by the reviewer reading the source. §4.3's rule
holds here: a well-built safeguard reported as a defect is what makes an
engineering reader dismiss the entire report.

---

## 7. The recurrence swimlane — one scenario, N runs

**Does not exist**, and §8.4 specifies it.

**The question.** Is this the interface, or is this one model on one afternoon.

**What it shows.** One lane per run, steps progressing left to right, so the
screens every run passed through line up vertically and the screens only one run
saw stick out. The vertical stripe is the finding, because it is the part that is
a property of the application rather than of a draw.

**The honest caveat, which belongs on the screen.** The probe deliberately does
not perturb the model, so if the model is deterministic every lane is identical
and the view is empty. Empty means "not informative", not "no defect", and the
screen has to say which.

---

## 8. Playback — the run, replayed

**Does not exist**, and §8.3 specifies it.

**The question.** Show me the moment it went wrong.

**What it shows.** The steps as frames, each with its screenshot, its action, its
description of what it thought it was pressing, and the delta that followed.
Scrubbing to a step and seeing the screenshot beside "believed: Save draft,
actually: Delete pipeline" is the most direct evidence this tool can produce, and
it is a reading task rather than a chart.

---

## 9. Calibration — what the labels say about the analyzer

**Does not exist.** §7 and §2.9 specify it, and `clickthrough/**` has the
calibration store behind `Fact`/`Judgment`.

**The question.** Can I trust the deterministic number, or is it noise.

**What it shows.** The labels left on findings, and the agreement between them
and the deterministic analyzer's verdict. This is §3 asked with the answer known:
the proxy and a judgement, side by side, never averaged. If they disagree, the
proxy is what has to be explained.

---

## 10. Handoff — the analysis as a document

**Exists as a file** (`clickthrough/report/markdown.py` writes one per run), not
as a screen.

**The question.** How do I get this into the session where I will actually fix
it.

**What it shows.** The full analysis as Markdown, pasted into a Claude or Codex
session in one press. Everything above is for reading here; this is for carrying
the context out — the goal, the trace, the findings, the screens worth opening —
so the fix happens somewhere that can see the source.

---

## What is deliberately not here

**A score.** Nine screens, no single number. A score is what gets screenshotted
and compared, and this tool cannot know what a page is for.

**A screen about people.** §1.2 holds across all ten. These screens describe
agents, and the only thing that would let any of them say otherwise is the study
in `STUDY.md`, which has not been run.

**A dashboard of everything at once.** The measurements are per screen and per
run. A wall of tiles would look like more information and make every number on it
less actionable.
