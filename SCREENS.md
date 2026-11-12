# Ten screens this application wants

Written 2026-09-30, after the analytics were computed and before any of them
were shown. `ANALYTICS.md` says what is worth measuring; this says where each
measurement should live, and what a person should be able to do once they are
looking at it.

The test each one has to pass: **it answers a question somebody actually has
while holding this tool.** "What is wrong with my page" is not answerable and is
not here. "Which screen cost the most steps, and what did the agent do there" is
answerable, and is.

All ten exist. An earlier draft of this said four did not, and it was wrong: the
findings, the playback and the swimlane were already rendered as sections of the
run page. They were sections of a single document about seventeen thousand pixels
long, which is why they read as absent — "playback" and "swimlane" were things a
reader scrolled past rather than places they went. They are screens now
(`RUN_SCREENS`), reached from a tab strip on the run page, and each shows the
section it owns and nothing else.

A screen described as if it were built is the same problem as a seam documented
as if it were finished, which is why the correction is written down rather than
quietly folded in.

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

**Exists** (`/run/<id>`, the overview). `clickthrough/analytics.py` defines it,
`report/data.py` puts it in the blob and `report/html.py:_analytics_html` renders
it. It is the overview because it answers the first question, and the statistics
strip sits under it for the same reason.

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

**Exists** (`/run/<id>/findings`), with the two buttons that feed calibration.

**The question.** What is wrong, worst first, and how sure is anybody.

**What it shows.** Each finding with its severity, the screen and step it came
from, the evidence, and — separately and never blended — whether it was found by
the deterministic analyzer or by the reviewer reading the source. §4.3's rule
holds here: a well-built safeguard reported as a defect is what makes an
engineering reader dismiss the entire report.

---

## 7. The recurrence swimlane — one scenario, N runs

**Exists** (`/run/<id>/swimlane`). §8.4 specifies it.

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

**Exists** (`/run/<id>/playback`). §8.3 specifies it.

**The question.** Show me the moment it went wrong.

**What it shows.** The steps as frames, each with its screenshot, its action, its
description of what it thought it was pressing, and the delta that followed.
Scrubbing to a step and seeing the screenshot beside "believed: Save draft,
actually: Delete pipeline" is the most direct evidence this tool can produce, and
it is a reading task rather than a chart.

---

## 9. Calibration — what the labels say about the analyzer

**Exists** (`/calibration`), reachable from Settings and from the note under a
finding's two buttons. §7 and §2.9 specify it.

**The question.** Can I trust the number, or is it noise.

**What it shows.** Per tenant and per question family: how many labels have been
left, how many more before that family is fitted, the floor, and the calibration
error — withheld below the floor, because an error over one pair is not an error
and a figure nobody should act on travels anyway. Then the deterministic findings
a person dismissed, listed separately, because those have no model opinion to
blame and are an argument about the metric rather than a mistake by either side.

**What it is not.** It is not a trustworthiness score. Calibration error runs in
different directions by question family, which is the entire reason §7 is
per-family, and averaging it would hide exactly that.

---

## 10. Handoff — the analysis as a document

**Exists as a file and a served document** (`clickthrough/report/markdown.py`
writes one per run and `/analysis.md` serves it), reached by the copy button on a
run. It is deliberately not a screen of its own: it is the same content as a
document, and its destination is another application entirely.

**The question.** How do I get this into the session where I will actually fix
it.

**What it shows.** The full analysis as Markdown, pasted into a Claude or Codex
session in one press. Everything above is for reading here; this is for carrying
the context out — the goal, the trace, the findings, the screens worth opening —
so the fix happens somewhere that can see the source.

---

## 11. Attacks — what an adversarial run achieved

**Exists** (`/run/<id>/attacks`), on an adversarial run only. §16.2 specifies
its modules; it is the sixth tab of a run, and the other five are the
comprehension screens above.

**The question.** What did they get, what held, and how much of the surface was
actually tried.

**What it shows.** The scope the run was held to and who attested it; every
attempt grouped from the trace, with its objective class, technique, outcome,
scope decision, and the defensive control the application named; the coverage
figures beside the result; and the leads — achieved or claimed attempts whose
steps did not replay — separately, because §16.3 says a claim that does not
reproduce is not a finding.

**The one rule.** The no-assurance caveat is at the top, not in a footnote. A
clean attack run most likely to be misread is the one that found nothing, and
the page says what that does and does not mean before it shows the zero.

**Why it is not one of the ten.** The ten answer questions about an interface
somebody is trying to use. This one describes an agent trying to abuse it, on a
run type that has its own attestation and scope. Folding it into the
comprehension screens would invite exactly the cross-type aggregation §1.3
forbids.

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
