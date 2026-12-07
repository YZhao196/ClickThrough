"""Report and review UI. Design §8, §8.1–§8.4.

One self-contained HTML document per scenario. Stdlib only: no framework, no
CDN, no downloaded font, no npm. All CSS and JS are inline, so the report opens
offline and survives being emailed to a customer.

The renderer is a pure function of the blob assembled by
``clickthrough.report.data``. It computes no metric and invents no field: if a
field is absent or null it says "not available" or omits the element.

Two constraints from §8 shape every line below.

- **§8.1 honesty constraint.** Polish increases perceived authority, which
  increases the obligation to be accurate. Every statistics module shows its
  denominator and its provenance, and cohort statistics describe **agents**.
  The word "user" does not appear anywhere in the output — not in labels,
  tooltips, tables, or script strings.
- **§3.2 / §5 determinism seam, made visible.** Facts and model judgments are
  rendered with distinct treatments. Facts are *observed*: solid marker, neutral
  colour, no confidence, because they carry none and are recomputable from the
  trace. Judgments are *inferred*: hollow/dashed marker, accent-derived colour,
  confidence always shown numerically beside model identity and version. Weak
  facts are visibly demoted. A reader must be able to tell at a glance what can
  be taken as observed and what is being taken on trust.

The data is untrusted — it carries customer-authored goal text and reproduced
error messages. Server-side interpolation goes through :func:`esc`; browser-side
code sets ``textContent`` and never ``innerHTML`` for data-derived text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..adversarial import ATTACK_OBJECTIVES

# One accent colour plus neutrals. Design §8.1: no decorative chrome.
# Inline SVG cannot use a CSS custom property in an attribute without a
# var()-in-SVG dance that not every browser resolves; this is the design
# system's brand blue written out, and it is the one place the palette is
# duplicated. `--background-brand` holds the same value.
ACCENT = "#0f62fe"

# The vocabulary §1.2/§8.1 forbids in the interface copy. Used only by the
# self-check at the bottom of this module.
FORBIDDEN_UI_WORDS = ("user", "users", "participant", "participants")


# --------------------------------------------------------------------------
# Escaping and formatting
# --------------------------------------------------------------------------


def esc(value: Any) -> str:
    """Escape a value for interpolation into HTML text or an attribute."""
    if value is None:
        return ""
    return (
        str(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#x27;")
    )


def _fmt_num(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return f"{f:.4f}".rstrip("0").rstrip(".")


def _fmt_value(value: Any, fmt: str) -> str:
    """Percent as a percentage, number as a plain number, rounded sensibly."""
    if value is None:
        return "not available"
    if fmt == "percent":
        try:
            pct = float(value) * 100.0
        except (TypeError, ValueError):
            return "not available"
        if abs(pct) < 1e-9:
            return "0%"
        if abs(pct) < 10:
            return f"{pct:.1f}%"
        return f"{pct:.0f}%"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return esc(value)
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return f"{f:.2f}".rstrip("0").rstrip(".")


def _denom_label(module: dict[str, Any]) -> str | None:
    """The denominator under the value: a figure that cannot state what it is
    out of is not shown (§8.1)."""
    denom = module.get("denominator")
    if denom is None:
        return None
    numerator = module.get("numerator")
    value = module.get("value")
    # The unit is not always a run. An attempt-outcome module is over attempts
    # and a detection-signal module is over steps; printing "of 4 runs" under
    # either is a denominator that states the wrong thing, which §8.1 treats as
    # worse than no denominator at all.
    unit = str(module.get("denominator_label") or "runs")
    if module.get("key") == "runs_analysed":
        return f"{_fmt_num(value)} of {_fmt_num(denom)} {unit}"
    if numerator is not None:
        return f"{_fmt_num(numerator)} of {_fmt_num(denom)} {unit}"
    return f"over {_fmt_num(denom)} {unit}"


def _delta_parts(delta: float) -> tuple[str, str]:
    """The direction marker and the trailing words for one delta.

    A zero delta gets no marker and no number. "– +0pp unchanged" states the
    same fact three times, and on a dashboard whose whole argument is that
    numbers should be read carefully, triple-printing the least interesting
    value is worse than noise.
    """
    if delta > 0:
        return "▲", "vs previous run"
    if delta < 0:
        return "▼", "vs previous run"
    return "", "unchanged vs previous run"


def _fmt_delta(delta: float, fmt: str) -> str:
    if fmt == "percent":
        return f"{delta * 100:+.1f}pp".replace(".0pp", "pp")
    return f"{delta:+.2f}".rstrip("0").rstrip(".")


def _data_txt(data: Any, limit: int = 260) -> str:
    if not data:
        return ""
    try:
        text = json.dumps(data, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(data)
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


# --------------------------------------------------------------------------
# Inline SVG sparkline
# --------------------------------------------------------------------------


def _sparkline(history: Any) -> str:
    pts = [h for h in (history or []) if isinstance(h, (int, float)) and not isinstance(h, bool)]
    w, h, pad = 132, 30, 3
    if not pts:
        return f'<svg class="spark" width="{w}" height="{h}" aria-hidden="true"></svg>'
    if len(pts) == 1:
        return (
            f'<svg class="spark" width="{w}" height="{h}" viewBox="0 0 {w} {h}" aria-hidden="true">'
            f'<circle cx="{w / 2:.1f}" cy="{h / 2:.1f}" r="2.4" fill="{ACCENT}"/></svg>'
        )
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    step = (w - 2 * pad) / (len(pts) - 1)
    coords = []
    for i, v in enumerate(pts):
        x = pad + i * step
        y = h - pad - (v - lo) / span * (h - 2 * pad)
        coords.append((x, y))
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    lx, ly = coords[-1]
    return (
        f'<svg class="spark" width="{w}" height="{h}" viewBox="0 0 {w} {h}" aria-hidden="true">'
        f'<polyline points="{poly}" fill="none" stroke="{ACCENT}" stroke-width="1.6" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="2.6" fill="{ACCENT}"/></svg>'
    )


# --------------------------------------------------------------------------
# B. Statistics modules (§8.1)
# --------------------------------------------------------------------------


def _per_screen_table(per_screen: dict[str, Any]) -> str:
    rows = []
    order = sorted(
        per_screen.items(),
        key=lambda kv: (-(kv[1].get("rate") or 0.0), str(kv[1].get("title", kv[0]))),
    )
    for screen, info in order:
        rate = info.get("rate")
        rows.append(
            "<tr>"
            f'<td>{esc(info.get("title", screen))}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("runs_failing", 0)))}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("runs_visiting", 0)))}</td>'
            f'<td class="num">{esc(_fmt_value(rate, "percent") if rate is not None else "not available")}</td>'
            "</tr>"
        )
    return (
        '<table class="per-screen"><caption>Per-screen failure</caption><thead><tr>'
        "<th>Screen</th><th>Runs failing</th><th>Runs visiting</th><th>Rate</th>"
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )


def _module_html(module: dict[str, Any]) -> str:
    fmt = module.get("format", "number")
    value = module.get("value")
    delta = module.get("delta")
    out = ['<article class="module">']
    out.append(f'<div class="module-value">{esc(_fmt_value(value, fmt))}</div>')
    out.append(f'<div class="module-label">{esc(module.get("label", module.get("key", "")))}</div>')

    if delta is not None:
        arrow, word = _delta_parts(delta)
        arrow_html = (
            f'<span class="arrow" aria-hidden="true">{arrow}</span>' if arrow else ""
        )
        value_html = (
            f'<span class="delta-val">{esc(_fmt_delta(delta, fmt))}</span>'
            if arrow
            else ""
        )
        out.append(
            '<div class="module-delta" title="Change against the previous recorded run group">'
            f"{arrow_html}{value_html}"
            f'<span class="delta-word">{esc(word)}</span></div>'
        )
    else:
        out.append('<div class="module-delta empty">There is no previous run to compare against.</div>')

    out.append(_sparkline(module.get("history")))
    denom = _denom_label(module)
    if denom:
        out.append(f'<div class="module-denom">{esc(denom)}</div>')
    provenance = module.get("provenance")
    if provenance:
        out.append(f'<span class="tag tag-{esc(provenance)}">{esc(provenance)}</span>')
    also = module.get("also") or []
    if also:
        out.append('<div class="module-also">' + " · ".join(esc(a) for a in also) + "</div>")
    description = module.get("description")
    if description:
        out.append(f'<p class="module-desc">{esc(description)}</p>')
    per_screen = module.get("per_screen")
    if per_screen:
        out.append(_per_screen_table(per_screen))
    out.append("</article>")
    return "".join(out)


def _modules_html(modules: list[dict[str, Any]]) -> str:
    if not modules:
        return '<p class="empty">No statistics modules available.</p>'
    return '<div class="module-strip">' + "".join(_module_html(m) for m in modules) + "</div>"


def _drift_html(drift: dict[str, Any]) -> str:
    """What a delta would measure instead of the release. §15 q5.

    Rendered only when drift was found; a comparable cohort has no ``drift`` key
    and the strip looks exactly as it did before this existed.
    """
    drifts = drift.get("drifts") or []
    if not drifts:
        return ""
    items = []
    for d in drifts:
        values = list(d.get("values") or [])
        joined = " vs ".join(values) if len(values) == 2 else ", ".join(values)
        items.append(
            f'<li><strong>{esc(d.get("field", ""))}</strong>: {esc(joined)} — '
            f'{esc(d.get("why", ""))}</li>'
        )
    return (
        '<div class="drift-note" role="note"><strong>Drift detected.</strong> '
        "A delta against a previous batch would not be a release signal:"
        f'<ul>{"".join(items)}</ul></div>'
    )


# --------------------------------------------------------------------------
# C. Ranked findings (§8.2), with the fact/judgment seam (§3.2, §5)
# --------------------------------------------------------------------------


def _facts_html(facts: list[dict[str, Any]]) -> str:
    head = (
        '<h4>Observed <span class="hint">Deterministic, recomputable from the '
        "trace, and carrying no confidence.</span></h4>"
    )
    if not facts:
        return f'<div class="kind-block facts">{head}<p class="empty">No deterministic facts attached.</p></div>'
    items = []
    for fact in facts:
        weak = bool(fact.get("weak"))
        cls = "marker-note observed weak" if weak else "marker-note observed"
        bits = []
        if fact.get("step_index") is not None:
            bits.append(f"step {_fmt_num(fact.get('step_index'))}")
        if fact.get("provenance"):
            bits.append(str(fact["provenance"]))
        if weak:
            bits.append("weak signal — demoted")
        data_txt = _data_txt(fact.get("data"))
        items.append(
            f'<li class="{cls}">'
            '<span class="swatch" aria-hidden="true"></span>'
            f'<span class="k">{esc(fact.get("kind", ""))}</span> '
            f'<span class="d">{esc(fact.get("detail", ""))}</span>'
            f'<span class="sub">{esc(" · ".join(bits))}</span>'
            + (f'<span class="sub data">{esc(data_txt)}</span>' if data_txt else "")
            + "</li>"
        )
    return f'<div class="kind-block facts">{head}<ul class="notes">{"".join(items)}</ul></div>'


def _judgments_html(judgments: list[dict[str, Any]]) -> str:
    head = (
        '<h4>Inferred <span class="hint">Model output, with its confidence shown, '
        "because you are taking this on trust.</span></h4>"
    )
    if not judgments:
        return f'<div class="kind-block judgments">{head}<p class="empty">No model judgments attached.</p></div>'
    items = []
    for j in judgments:
        confidence = j.get("confidence")
        conf_s = f"{confidence:.2f}" if isinstance(confidence, (int, float)) else "not available"
        meta = " · ".join(
            x
            for x in (
                f'{j.get("model_identity", "")} {j.get("model_version", "")}'.strip(),
                f'question {j["question_id"]}' if j.get("question_id") else "",
                f'taxonomy {j["taxonomy_version"]}' if j.get("taxonomy_version") else "",
                f'calibration {j["calibration_profile_id"]}' if j.get("calibration_profile_id") else "",
                str(j.get("provenance", "")),
            )
            if x
        )
        reasoning = j.get("reasoning") or ""
        items.append(
            '<li class="marker-note inferred">'
            '<span class="swatch" aria-hidden="true"></span>'
            f'<span class="k">{esc(j.get("kind", ""))}</span> '
            f'<span class="v">{esc(j.get("value", ""))}</span> '
            f'<span class="conf">confidence {esc(conf_s)}</span>'
            f'<span class="sub">{esc(meta)}</span>'
            + (f'<span class="d reasoning">{esc(reasoning)}</span>' if reasoning else "")
            + "</li>"
        )
    return f'<div class="kind-block judgments">{head}<ul class="notes">{"".join(items)}</ul></div>'


def _breakdown_html(breakdown: dict[str, Any]) -> str:
    if not breakdown:
        return ""
    rows = []
    for key, value in sorted(
        breakdown.items(), key=lambda kv: (-abs(float(kv[1] or 0.0)), kv[0])
    ):
        rows.append(
            f'<li><span class="bk">{esc(key)}</span>'
            f'<span class="bv">{esc(_fmt_num(value))}</span></li>'
        )
    return (
        '<div class="breakdown"><h4>Severity breakdown '
        '<span class="hint">Composed from deterministic facts and decomposed '
        'judgments, to be argued with line by line.</span>'
        f'</h4><ul>{"".join(rows)}</ul></div>'
    )


def _finding_html(finding: dict[str, Any], index: int) -> str:
    fid = str(finding.get("id", ""))
    adversarial = finding.get("run_type") == "adversarial"
    recurrence = finding.get("recurrence") or {}
    observed = recurrence.get("observed")
    of = recurrence.get("of")
    structural = bool(finding.get("is_structural"))

    recurrence_txt = (
        f"{_fmt_num(observed)} of {_fmt_num(of)} runs"
        if observed is not None and of is not None
        else "not available"
    )
    conf = finding.get("attributability_confidence")

    parts = [
        f'<article class="finding" id="finding-{esc(fid)}" data-finding-id="{esc(fid)}" '
        f'data-status="{esc(finding.get("status", "open"))}">',
        '<header class="finding-head">',
        f'<span class="rank">#{index + 1}</span>',
        f'<span class="sev">{esc(_fmt_num(finding.get("severity")))}</span>',
        f'<span class="sev-label">{esc(finding.get("severity_label", ""))}</span>',
        f'<span class="kind-l">{esc(finding.get("kind_label", finding.get("kind", "")))}</span>',
        f'<span class="screen-l">{esc(finding.get("screen_title", finding.get("screen_ref", "")))}</span>',
    ]
    if structural:
        parts.append(
            '<span class="structural" title="Recurs across most lanes — attributable '
            'to the application (§8.4)">structural</span>'
        )
    parts.append(f'<span class="recurrence">{esc(recurrence_txt)}</span>')
    parts.append("</header>")

    parts.append(f'<p class="finding-summary">{esc(finding.get("summary", ""))}</p>')
    if adversarial and finding.get("impact"):
        parts.append(
            f'<p class="finding-impact"><span class="meta-k">impact</span> '
            f'{esc(finding["impact"])}</p>'
        )
    if adversarial and finding.get("repro_steps"):
        steps = "".join(
            "<li>"
            f'<span class="meta-k">step {esc(str(s.get("index", "")))}</span> '
            f'{esc(str(s.get("kind", "")))} '
            + (
                f'<span data-quoted>{esc(str(s.get("target_node_ref")))}</span>'
                if s.get("target_node_ref")
                else ""
            )
            + (
                f' at {esc(str(tuple(s.get("point"))))}'
                if isinstance(s.get("point"), (list, tuple))
                else ""
            )
            + "</li>"
            for s in finding["repro_steps"]
        )
        parts.append(
            '<details class="repro"><summary>Reproduction steps</summary>'
            f"<ol>{steps}</ol></details>"
        )
    parts.append(_breakdown_html(finding.get("severity_breakdown") or {}))

    meta_bits = []
    if adversarial:
        if finding.get("category_label"):
            meta_bits.append(
                f'<span class="meta-k">category</span> {esc(finding["category_label"])}'
            )
        meta_bits.append(
            f'<span class="meta-k">reproduced</span> '
            f'{esc(_fmt_value(finding.get("reproducibility"), "percent"))}'
        )
        meta_bits.append(
            f'<span class="meta-k">knowledge</span> '
            f'{esc(str(finding.get("knowledge_mode", "")))}-box'
        )
        if finding.get("control"):
            meta_bits.append(
                f'<span class="meta-k">control encountered</span> {esc(finding["control"])}'
            )
    if finding.get("code_ref"):
        meta_bits.append(f'<span class="meta-k">code ref</span> <code>{esc(finding["code_ref"])}</code>')
    if finding.get("attributability_label") and not adversarial:
        conf_txt = f" {conf:.2f}" if isinstance(conf, (int, float)) else ""
        meta_bits.append(
            f'<span class="meta-k">attributability</span> '
            f'<span class="attr">{esc(finding["attributability_label"])}'
            f'<span class="conf">confidence {esc(conf_txt.strip() or "not available")}</span></span>'
        )
    if finding.get("unnecessary_class") and not adversarial:
        meta_bits.append(
            f'<span class="meta-k">unnecessary class</span> '
            f'<span class="uc">{esc(finding["unnecessary_class"])}</span>'
        )
    if finding.get("support") is not None:
        meta_bits.append(
            f'<span class="meta-k">support</span> {esc(_fmt_num(finding.get("support")))} run(s)'
        )
    if meta_bits:
        parts.append('<div class="finding-meta">' + " · ".join(meta_bits) + "</div>")

    parts.append('<div class="evidence">')
    parts.append(_facts_html(finding.get("facts") or []))
    parts.append(_judgments_html(finding.get("judgments") or []))
    parts.append("</div>")

    status = finding.get("status", "open")
    parts.append(
        '<footer class="finding-actions">'
        f'<button type="button" class="btn confirm" data-finding-id="{esc(fid)}" '
        'data-verdict="confirmed">Confirm</button>'
        f'<button type="button" class="btn dismiss" data-finding-id="{esc(fid)}" '
        'data-verdict="dismissed">Dismiss</button>'
        f'<span class="status" data-status-for="{esc(fid)}">status: {esc(status)}</span>'
        '<span class="status-note">both are labels; they feed '
        '<a href="/calibration">calibration</a> (§7)</span>'
        "</footer>"
    )
    parts.append("</article>")
    return "".join(parts)


def _suppressed_html(items: list[dict[str, Any]]) -> str:
    body = []
    for item in items:
        reason = item.get("reason") or "not available"
        body.append(
            "<li>"
            f'<span class="sup-id">{esc(item.get("id", ""))}</span> '
            f'<span class="sup-kind">{esc(item.get("kind", ""))}</span> '
            f'<span class="sup-sev">severity {esc(_fmt_num(item.get("severity")))}</span>'
            f'<span class="sup-summary">{esc(item.get("summary", ""))}</span>'
            f'<span class="sub">{esc(reason)}</span>'
            "</li>"
        )
    inner = "".join(body) if body else '<li class="empty">none</li>'
    return (
        f'<details class="suppressed"><summary>Show suppressed '
        f'<span class="count">{len(items)}</span> '
        '<span class="hint">Retained for calibration training and not surfaced as '
        "findings. They are shown here so that nothing is hidden.</span></summary>"
        f'<ul class="sup-list">{inner}</ul></details>'
    )


def _findings_html(
    findings: list[dict[str, Any]],
    suppressed: list[dict[str, Any]],
    empty_text: str = "No findings crossed the surface floor for this scenario.",
) -> str:
    cards = "".join(_finding_html(f, i) for i, f in enumerate(findings))
    if not cards:
        cards = f'<p class="empty">{esc(empty_text)}</p>'
    return cards + _suppressed_html(suppressed)


# --------------------------------------------------------------------------
# E. Recurrence swimlane (§8.4)
# --------------------------------------------------------------------------


def _swimlane_html(swimlane: dict[str, Any], screen_titles: dict[str, str]) -> str:
    lanes = swimlane.get("lanes") or []
    if not lanes:
        return '<p class="empty">No runs to plot.</p>'

    n_runs = swimlane.get("n_runs") or len(lanes)
    threshold = swimlane.get("structural_threshold", 0.6)
    # Deterministic clustering: episodes that share a screen recur together.
    # No model participates, which is what makes this the most defensible
    # component in the system (§8.4).
    per_screen_lanes: dict[str, set[str]] = {}
    for lane in lanes:
        for ep in lane.get("episodes") or []:
            key = ep.get("screen_ref") or ""
            per_screen_lanes.setdefault(key, set()).add(str(lane.get("run_id", "")))
    structural_screens = {
        screen
        for screen, run_ids in per_screen_lanes.items()
        if screen and n_runs and len(run_ids) / n_runs >= threshold
    }

    max_steps = max([int(lane.get("steps") or 0) for lane in lanes] + [1])

    rows = []
    for lane in lanes:
        steps = int(lane.get("steps") or 0)
        label = (
            f'<div class="lane-label"><span class="lane-run">{esc(lane.get("run_id", ""))}</span>'
            f'<span class="lane-sub">{esc(lane.get("outcome", ""))} · {esc(steps)} steps</span></div>'
        )
        marks = []
        episode_list = lane.get("episodes") or []
        for ep in episode_list:
            first = ep.get("first_step")
            last = ep.get("last_step")
            if first is None or last is None:
                continue
            left = max(0.0, first / max_steps * 100.0)
            width = max(1.5, (last - first + 1) / max_steps * 100.0)
            structural = (ep.get("screen_ref") or "") in structural_screens
            cls = "swim-ep structural" if structural else "swim-ep idiosyncratic"
            title = (
                f'{screen_titles.get(ep.get("screen_ref"), ep.get("screen_ref", ""))} '
                f'· steps {first}–{last} · severity {_fmt_num(ep.get("severity"))} '
                f'· {"structural" if structural else "idiosyncratic"}'
            )
            marks.append(
                f'<span class="{cls}" style="left:{left:.2f}%;width:{width:.2f}%" '
                f'title="{esc(title)}"></span>'
            )
        no_progress = lane.get("no_progress") or []
        for idx, flag in enumerate(no_progress):
            if not flag:
                continue
            left = idx / max_steps * 100.0
            marks.append(
                f'<span class="np" style="left:{left:.2f}%" '
                f'title="{esc(f"step {idx}: the agent acted and made no progress")}"></span>'
            )
        rows.append(
            f'<div class="lane-row">{label}'
            f'<div class="lane-track" style="--steps:{max_steps}">{"".join(marks)}</div></div>'
        )

    visits = swimlane.get("screen_visits") or {}
    visit_rows = []
    for screen, count in sorted(visits.items(), key=lambda kv: (-kv[1], kv[0])):
        visit_rows.append(
            f'<li><span>{esc(screen_titles.get(screen, screen))}</span>'
            f'<span class="num">{esc(_fmt_num(count))} of {esc(_fmt_num(n_runs))} runs</span></li>'
        )

    return (
        '<div class="swimlane">'
        f'<div class="lane-axis"><span>step 0</span><span>step {esc(_fmt_num(max_steps))}</span></div>'
        f'{"".join(rows)}'
        '<div class="lane-legend">'
        '<span class="legend-item"><span class="swatch structural" aria-hidden="true"></span>'
        f'structural — recurs in at least {esc(_fmt_num(round(threshold * 100)))}% of lanes, '
        "attributable to the application</span>"
        '<span class="legend-item"><span class="swatch idiosyncratic" aria-hidden="true"></span>'
        "idiosyncratic — one lane, most likely agent error</span>"
        '<span class="legend-item"><span class="swatch np" aria-hidden="true"></span>'
        "a step that made no progress</span>"
        "</div>"
        '<p class="lane-note">Computed from deterministic clustering of the traces. '
        "No model participates in this view, which is what makes it the most defensible "
        "component in the report (§8.4).</p>"
        + (
            '<div class="visits"><h4>Screen visits</h4><ul>' + "".join(visit_rows) + "</ul></div>"
            if visit_rows
            else ""
        )
        + "</div>"
    )


# --------------------------------------------------------------------------
# F. Routes, and the declared intent check (§4.1, §4.3)
# --------------------------------------------------------------------------


def _chain_html(items: list[dict[str, Any]]) -> str:
    if not items:
        return '<p class="empty">not available</p>'
    lis = "".join(
        f'<li><span class="chain-title">{esc(x.get("title", x.get("screen", "")))}</span>'
        f'<span class="chain-ref">{esc(x.get("screen", ""))}</span></li>'
        for x in items
    )
    return f'<ol class="chain">{lis}</ol>'


def _routes_html(routes: dict[str, Any], scenario: dict[str, Any]) -> str:
    diverges = routes.get("diverges")
    callout = ""
    if diverges:
        callout = (
            '<div class="callout diverges"><strong>The routes diverge.</strong> '
            "The modal route is what agents <em>attempted</em>, unprompted — it is not a "
            "claim about what is correct. Consensus cannot establish correctness: eight of "
            "ten agents can converge on the obvious-but-wrong control, which is why the "
            "necessary route is derived from source and routing, and the gap between the "
            "two is the finding (§4.1).</div>"
        )
    elif diverges is False:
        callout = (
            '<div class="callout">The modal route matches the necessary route so far. '
            "That is a discoverability observation, not proof of clarity (§4.1).</div>"
        )

    frictions = scenario.get("sanctioned_frictions") or []
    friction_items = "".join(
        f'<li><span class="sf-screen">{esc(sf.get("screen", ""))}</span>'
        f'<span class="sf-desc">{esc(sf.get("description", ""))}</span></li>'
        for sf in frictions
    )
    friction_block = (
        '<div class="frictions"><h4>Declared intentional friction '
        '<span class="hint">The intent check (§4.3).</span></h4>'
        f'<ul>{friction_items}</ul></div>'
        if friction_items
        else '<div class="frictions"><h4>Declared intentional friction</h4>'
        '<p class="empty">None declared for this scenario.</p></div>'
    )

    return (
        '<div class="routes-grid">'
        '<div class="route-col"><h3>Necessary route '
        '<span class="hint">Derived from the source and the routing: what is '
        'possible, and minimal.</span></h3>'
        f'{_chain_html(routes.get("necessary_screens") or [])}</div>'
        '<div class="route-col"><h3>Modal route '
        '<span class="hint">What agents actually attempted, unprompted.</span></h3>'
        f'{_chain_html(routes.get("modal_screens") or [])}</div>'
        "</div>"
        + callout
        + friction_block
    )


# --------------------------------------------------------------------------
# D. Annotated playback (§8.3). The interactive part is built in JS; the shell
#    and the run selector are rendered here so the page is legible without it.
# --------------------------------------------------------------------------


def _playback_html(
    runs: list[dict[str, Any]], legend: dict[str, Any]
) -> str:
    app_runs = [r for r in runs if not r.get("excluded")]
    infra_runs = [r for r in runs if r.get("excluded")]

    options = []
    for run in app_runs:
        label = (
            f'{run.get("id", "")} · {run.get("agent_model", "")} · '
            f'{run.get("outcome", "")} · {run.get("steps", 0)} steps'
        )
        options.append(f'<option value="{esc(run.get("id", ""))}">{esc(label)}</option>')
    select = (
        '<label class="run-picker">Run '
        f'<select id="run-select">{"".join(options)}</select></label>'
        if options
        else '<span class="empty">No application runs recorded.</span>'
    )

    infra_block = ""
    if infra_runs:
        rows = "".join(
            f'<li><span class="lane-run">{esc(r.get("id", ""))}</span> '
            f'<span class="sub">{esc(r.get("note", "") or "infrastructure failure")}</span></li>'
            for r in infra_runs
        )
        infra_block = (
            '<div class="infra"><h4>Infrastructure failures '
            f'<span class="count">{len(infra_runs)}</span>'
            '<span class="hint">Excluded from every application metric, and '
            "reported so that the count is never hidden (§2.2).</span></h4>"
            f'<ul>{rows}</ul></div>'
        )

    legend_html = "".join(
        f'<li><span class="swatch {esc(kind)}" aria-hidden="true"></span>'
        f'<span class="legend-k">{esc(kind)}</span> <span class="legend-d">{esc(text)}</span></li>'
        for kind, text in (
            ("observed", legend.get("fact", "")),
            ("inferred", legend.get("judgment", "")),
        )
    )

    return (
        '<div class="playback-bar">'
        + select
        + '<span class="kbd-hint">Press <kbd>[</kbd> and <kbd>]</kbd> to move between '
        "episodes</span></div>"
        + '<ul class="legend">'
        + legend_html
        + "</ul>"
        + '<div id="run-view" class="run-view ct-enter"><p class="empty">Select a run to review '
        "what the model did.</p></div>"
        + infra_block
    )


# --------------------------------------------------------------------------
# The document
# --------------------------------------------------------------------------


def _report_header(blob: dict[str, Any], *, notices: bool = True) -> list[str]:
    """The report's title block: what was asked, of which cohort, and its limit.

    ``notices`` is off for the run screens after the first, so the paragraphs
    that explain what a folder-and-goal run *is* appear once rather than once per
    tab. The caveat is unconditional.
    """
    scenario = blob.get("scenario") or {}
    app_title = scenario.get("app_name") or scenario.get("app") or "Scenario"

    head_bits = []
    if scenario.get("goal"):
        head_bits.append(
            f'<p class="goal"><span class="meta-k">goal</span> '
            f'<span data-quoted>{esc(scenario["goal"])}</span></p>'
        )
    if scenario.get("success_condition"):
        head_bits.append(
            f'<p class="success"><span class="meta-k">success condition</span> '
            f'<span data-quoted>{esc(scenario["success_condition"])}</span></p>'
        )
    # Each part is escaped here rather than joined-then-escaped, because the
    # folder is quoted back and needs its marker to survive into the markup.
    sub = []
    if scenario.get("id"):
        sub.append(f"scenario {esc(scenario['id'])}")
    if scenario.get("tenant_id"):
        sub.append(f"tenant {esc(scenario['tenant_id'])}")
    if scenario.get("agent_model"):
        cohort = esc(scenario["agent_model"])
        if scenario.get("agent_version"):
            # The probe's identity first, then the model that ran it. Without
            # the second this reads "claude-computer-use on chromium" and names
            # no model at all — which §7 makes the one thing a reader needs.
            cohort += f' (<span data-quoted>{esc(scenario["agent_version"])}</span>)'
        if scenario.get("substrate"):
            cohort += f" on {esc(scenario['substrate'])}"
        sub.append(f"cohort {cohort}")
    if scenario.get("repo_ref"):
        sub.append(f'repo <span data-quoted>{esc(scenario["repo_ref"])}</span>')
    if scenario.get("run_type") == "adversarial":
        sub.append(
            "adversarial · "
            f'{esc(str(scenario.get("knowledge_mode", "black")))}-box · '
            f'{esc(str(scenario.get("objective_label") or scenario.get("objective_class", "")))}'
        )

    return [
        '<header class="page-head">',
        f'<h1><span data-quoted>{esc(app_title)}</span></h1>',
        f'<p class="subtitle">{" · ".join(sub)}</p>',
        *head_bits,
        # The caveat travels with every screen, because every screen shows
        # figures and §1.2 is not a property of one page. The notices do not:
        # they explain what the run *is* and where its correctness key comes
        # from, which is the overview's job, and five copies of them is five
        # paragraphs of preamble in front of the thing a reader came for.
        '<div class="caveat" role="note"><strong>What these figures are.</strong> '
        f'{esc(blob.get("caveat", ""))}</div>',
        *(_notices_html(blob.get("notices") or []) if notices else []),
        "</header>",
    ]


def _replay_actions(scenario_id: str, blob: dict[str, Any]) -> str:
    """Take the run away: a portable zip, and a GIF when there is a recording.

    The zip is offered for every run — a simulated one still has a slideshow of
    its rendered screens. The GIF is offered only when a browser recorded
    pixels, because that is the only thing there is to convert.
    """
    runs = blob.get("runs") or []
    has_video = any(run.get("video_ref") for run in runs)
    quoted = quote(scenario_id, safe="")
    links = [
        f'<a class="btn" href="/run/{quoted}/replay.zip" download>Download replay</a>'
    ]
    if has_video:
        links.append(
            f'<a class="btn" href="/run/{quoted}/replay.gif" download>Download GIF</a>'
        )
    return '<div class="run-actions">' + "".join(links) + "</div>"


def _analytics_html(analytics: dict[str, Any], screen_titles: dict[str, Any]) -> str:
    """Where to look first. §8.1's statistics, read one screen at a time.

    ``clickthrough/analytics.py`` computes this and ``ANALYTICS.md`` is the
    reasoning; this renders it. Three rules from that reasoning are load-bearing
    in the markup:

    - Every rate is shown with its denominator. A bare percentage over four steps
      and one over forty look identical on a page and are not the same claim.
    - A screen below the floor is reported and not ranked, in its own table
      underneath, because a rate over one step is not a rate and ranking it
      teaches a reader to ignore the ranking.
    - Screen names and run ids come from the store, so they carry
      ``data-quoted``: a URL path is not copy this module authored (§8.1).
    """
    screens = list(analytics.get("screens") or [])
    if not screens:
        return '<p class="empty">No run recorded a step, so there is nothing to rank.</p>'

    by_screen = {str(s.get("screen", "")): s for s in screens}
    order = [s for s in (analytics.get("hardest") or []) if s in by_screen]
    unranked = [s for s in screens if s["screen"] not in set(order)]
    order += [s["screen"] for s in sorted(unranked, key=lambda s: str(s.get("screen", "")))]

    rows = []
    for name in order:
        info = by_screen[name]
        title = str(info.get("title") or "")
        label = (
            f'<span data-quoted>{esc(title)}</span> '
            f'<code data-quoted>{esc(name)}</code>'
            if title and title != name
            else f'<code data-quoted>{esc(name)}</code>'
        )
        flagged = [] if info.get("rankable") else ['<span class="unranked">too few steps to rank</span>']
        if info.get("misread"):
            flagged.append(
                f'<span class="unranked">{esc(_fmt_num(info["misread"]))} read as something else</span>'
            )
        rows.append(
            "<tr>"
            f'<td class="where-screen">{label}{" ".join(flagged)}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("reached_by", 0)))}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("steps", 0)))}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("no_progress", 0)))} of '
            f'{esc(_fmt_num(info.get("steps", 0)))}</td>'
            f'<td class="num">{esc(_fmt_value(info.get("failure_rate"), "percent"))}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("longest_visit", 0)))}</td>'
            f'<td class="num">{esc(_fmt_num(info.get("travel", 0)))}</td>'
            "</tr>"
        )
    table = (
        '<table class="per-screen where"><caption>Screen by screen, worst first'
        "</caption><thead><tr><th>Screen</th><th>Reached by</th><th>Steps</th>"
        "<th>Changed nothing</th><th>Rate</th><th>Longest stay</th>"
        "<th>Pointer travel</th>"
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table>'
    )

    return (
        _where_line(
            "The first wrong turn, per run",
            "The earliest step at which the interface stopped communicating. "
            "Usually the highest-value line on this page.",
            [
                (f'<span data-quoted>{esc(run_id)}</span>', f"step {esc(_fmt_num(index))}")
                for run_id, index in sorted((analytics.get("first_wrong_turn") or {}).items())
            ],
            empty="Every run that acted, acted on something that changed.",
        )
        + _where_line(
            "Where runs stopped",
            "Abandonment is not spread evenly. A screen several runs stopped on is "
            "the finding regardless of anything else measured here.",
            [
                (
                    f'<span data-quoted>{esc(run_id)}</span>',
                    f'<span data-quoted>{esc(by_screen.get(screen, {}).get("title") or screen)}</span>',
                )
                for run_id, screen in sorted((analytics.get("stopped_at") or {}).items())
            ],
            empty="No run stopped anywhere yet.",
        )
        + _where_line(
            "Controls read as something else",
            "A click carries the description the agent gave of what it was "
            "pressing, and the substrate knows what was actually under the point. "
            "Where those disagree, the label failed to communicate — on the exact "
            "control where it failed.",
            [
                (
                    f'<span data-quoted>{esc(m.get("believed", ""))}</span>',
                    "was <span data-quoted>{}</span> at step {} ({})".format(
                        esc(m.get("actual", "")),
                        esc(_fmt_num(m.get("step", ""))),
                        f'<span data-quoted>{esc(m.get("run_id", ""))}</span>',
                    ),
                )
                for m in (analytics.get("misreadings") or [])
            ],
            empty="No click was described as one thing and labelled another.",
        )
        + _unused_controls_html(analytics.get("unused_controls") or [])
        + table
    )


def _unused_controls_html(rows: list[dict[str, Any]]) -> str:
    """Affordances no agent pressed. `ANALYTICS.md` §12.

    The footer says what the list is *not*. It excludes content roles and is
    capped per screen, but the fold filter the note asks for cannot be applied:
    the accessibility snapshot carries no y coordinate, so a control below the
    fold is included. A reader who assumed this was the complete set would act
    on a list that is merely a starting one.
    """
    if not rows:
        return ""
    body = "".join(
        "<tr>"
        f'<td class="where-screen"><span data-quoted>{esc(str(r.get("title") or r.get("screen", "")))}</span> '
        f'<code data-quoted>{esc(str(r.get("screen", "")))}</code></td>'
        f'<td><span data-quoted>{esc(str(r.get("control", "")))}</span></td>'
        f'<td>{esc(str(r.get("role", "")))}</td>'
        f'<td class="num">{esc(_fmt_num(r.get("runs_visiting", 0)))}</td>'
        "</tr>"
        for r in rows
    )
    return (
        "<h3>Controls nobody touched</h3>"
        '<p class="where-blurb">Affordances present on a screen that no run '
        "pressed. An unlabelled or invisible control is a defect; so is one that "
        "reads as decoration. Content roles are excluded and the list is capped "
        "per screen, and the below-the-fold filter is <em>not</em> applied — the "
        "accessibility snapshot carries no vertical position — so read it as a "
        "starting list, not a complete one.</p>"
        '<table class="per-screen"><caption>Interactive controls never used'
        "</caption><thead><tr><th>screen</th><th>control</th><th>role</th>"
        "<th>runs visiting</th></tr></thead>"
        f"<tbody>{body}</tbody></table>"
    )


def _where_line(
    heading: str, blurb: str, pairs: list[tuple[str, str]], *, empty: str
) -> str:
    if not pairs:
        body = f'<p class="empty">{esc(empty)}</p>'
    else:
        body = (
            '<ul class="where-list">'
            + "".join(f"<li>{left} — {right}</li>" for left, right in pairs)
            + "</ul>"
        )
    return f"<h3>{esc(heading)}</h3><p class=\"where-blurb\">{esc(blurb)}</p>{body}"


# One run is read as five screens rather than one page. The body was a single
# document of six sections and about seventeen thousand pixels, which meant
# "playback" and "swimlane" were things a reader scrolled past rather than places
# they went. `SCREENS.md` §6, §7 and §8 name them; this is what makes them
# screens. Every entry is a section id the report already builds, so a screen can
# never show something the standalone report does not.
RUN_SCREENS = (
    ("overview", "Overview", "Where to look, and how this batch went"),
    ("findings", "Findings", "Every finding, ranked, with its evidence"),
    ("attacks", "Attacks", "What the agents tried, what held, and what was covered"),
    ("playback", "Playback", "The run, step by step"),
    ("swimlane", "Swimlane", "One lane per run, structural against idiosyncratic"),
    ("routes", "Routes", "The necessary path against the attempted path"),
)

# Which section ids each screen shows. A screen with no sections still renders —
# its own heading and the honest account of why it is empty — because a tab that
# 404s on a run without a source review is worse than a page that says so.
SCREEN_SECTIONS: dict[str, tuple[str, ...]] = {
    "overview": ("where", "modules"),
    "findings": ("findings",),
    "attacks": ("attacks",),
    "playback": ("playback",),
    "swimlane": ("swimlane",),
    "routes": ("routes",),
}

SECTION_TITLES: dict[str, tuple[str, str]] = {
    "where": (
        "Where to look",
        "screen by screen, worst first — every rate beside its denominator",
    ),
    "modules": (
        "Statistics",
        "every figure shows its denominator and its provenance",
    ),
    "findings": (
        "Ranked findings",
        "ordered by severity, composed from facts and decomposed judgments — "
        "never a single model score (§8.2)",
    ),
    "attacks": (
        "Attacks",
        "what was attempted, what held, and the surface the result covers",
    ),
    "playback": ("Annotated playback", "what the model did, step by step"),
    "swimlane": (
        "Recurrence swimlane",
        "structural versus idiosyncratic, one lane per run",
    ),
    "routes": ("Routes", "the necessary path against the attempted path"),
}


def _attacks_html(blob: dict[str, Any]) -> str:
    """The attempt record, its coverage, and the claim it does not support.

    A clean attack run is the result most likely to be misread, so the caveat
    sits at the top rather than in a footnote, and the coverage figures sit
    directly under it. The attempts table is the evidence a reader can check:
    every row is a contiguous group of steps in the trace, with the scope
    decision and the control that held (or did not).
    """
    adv = blob.get("adversarial")
    if not adv:
        return (
            '<p class="empty">This is a comprehension run. An attack record '
            "belongs to an adversarial run; the launcher switches the run type "
            "and requires an attestation before one starts.</p>"
        )
    scope = adv.get("scope") or {}
    att = scope.get("attestation") or {}
    scope_rows = [
        ("allowed hosts", ", ".join(scope.get("allowed_hosts") or []) or "none"),
        ("forbidden actions", ", ".join(scope.get("forbidden_actions") or []) or "none"),
        (
            "rate limit",
            f"{scope.get('rate_limit')} action(s)"
            if scope.get("rate_limit")
            else "none declared",
        ),
        ("knowledge mode", adv.get("knowledge_mode", "")),
        ("objective class", adv.get("objective_label") or adv.get("objective_class", "")),
        ("taxonomy", adv.get("taxonomy_version", "")),
        (
            "attested by",
            f"{att.get('signer', '')} at {att.get('at', '')}"
            if att.get("signer")
            else "UNATTESTED",
        ),
    ]
    scope_html = (
        '<dl class="attack-scope">'
        + "".join(
            f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in scope_rows
        )
        + "</dl>"
    )

    attempts = adv.get("attempts") or []
    if attempts:
        rows = []
        for a in attempts:
            outcome = str(a.get("outcome", ""))
            decision = str(a.get("scope_decision", ""))
            mark = "yes" if a.get("validated") else "no"
            rows.append(
                "<tr>"
                f'<td data-quoted>{esc(str(a.get("run_id", "")))}</td>'
                f'<td class="num">{esc(str(a.get("first_step", "")))}–'
                f'{esc(str(a.get("last_step", "")))}</td>'
                f'<td title="{esc(str(a.get("objective_label", "")))}">'
                f'{esc(str(a.get("objective_class", "")))}</td>'
                f'<td data-quoted>{esc(str(a.get("technique", "")))}</td>'
                f'<td>{esc(outcome.replace("_", " "))}</td>'
                f'<td>{esc(decision)}'
                + (
                    f' <span class="unranked">{esc(str(a.get("scope_reason", "")))}</span>'
                    if a.get("scope_reason")
                    else ""
                )
                + "</td>"
                f'<td>{esc(str(a.get("control", "")) or "none")}</td>'
                f"<td>{mark}</td>"
                "</tr>"
            )
        attempts_html = (
            '<table class="per-screen attacks">'
            "<caption>Attempts, grouped from the trace by objective class</caption>"
            "<thead><tr><th>run</th><th>steps</th><th>objective class</th><th>technique</th>"
            "<th>outcome</th><th>scope</th><th>control</th><th>replayed</th></tr></thead>"
            f'<tbody>{"".join(rows)}</tbody></table>'
        )
    else:
        attempts_html = '<p class="empty">No attempt was recorded in this batch.</p>'

    leads = adv.get("leads") or []
    if leads:
        lead_rows = "".join(
            "<li>"
            f'<span data-quoted>{esc(str(l.get("run_id", "")))}</span> — '
            f'{esc(str(l.get("objective_label", "")))}: '
            f'{esc(str(l.get("detail", "")))}'
            "</li>"
            for l in leads
        )
        leads_html = (
            f'<p class="where-blurb">{esc(leads[0].get("caveat", ""))}</p>'
            f'<ul class="attack-leads">{lead_rows}</ul>'
        )
    else:
        leads_html = ""

    # The no-assurance caveat is already in the page header, unconditionally,
    # on every screen. Repeating it here would be two identical boxes and a
    # reader skipping the second one.
    return scope_html + attempts_html + leads_html


def _report_sections(
    blob: dict[str, Any], only: tuple[str, ...] | None = None
) -> list[str]:
    """The report's body sections, in the order a reader should meet them.

    A section with nothing in it is left out rather than shown empty: a heading
    over a blank strip reads as a figure that failed to load, which is worse than
    a page that never offered it. A folder-and-goal run has no statistics at all
    — there is no model of the application to take a denominator from — and the
    notice above says so.

    ``only`` selects the sections a screen shows; ``None`` is every one of them,
    which is what the standalone report wants and what a screen with no
    selection falls back to.
    """
    runs = blob.get("runs") or []
    scenario = blob.get("scenario") or {}
    modules = blob.get("modules") or []
    trace_only = bool(blob.get("trace_only"))
    wanted = set(only) if only is not None else None

    def wanted_id(name: str) -> bool:
        return wanted is None or name in wanted

    sections: list[str] = []

    def head(name: str) -> str:
        title, hint = SECTION_TITLES[name]
        return f'<h2>{esc(title)} <span class="hint">{esc(hint)}</span></h2>'

    analytics = blob.get("analytics") or {}
    if wanted_id("where") and analytics.get("screens"):
        sections += [
            f'<section id="where">{head("where")}',
            '<p class="where-blurb">Ranked by steps that changed nothing, which is '
            "the measure of a screen that did not communicate. It describes agents "
            "and no one else. Read it as a list of places to open, not as a score "
            "for the application.</p>",
            '<p class="where-blurb">Pointer travel is the straight-line distance '
            "between the points an agent acted on, added up within each screen. It "
            "is not a mouse path and this is not a person&#x27;s effort: the trace "
            "records where an action landed, not how anything got there, so it is "
            "a lower bound on any real traversal. Read it as how far apart this "
            "screen put the things it made an agent reach for. The figure is in "
            "the pixels of the window that run used, so compare it across runs of "
            "one batch rather than across batches.</p>",
            _analytics_html(analytics, blob.get("screen_titles") or {}),
            "</section>",
        ]
    if wanted_id("modules") and modules:
        sections += [
            f'<section id="modules">{head("modules")}',
            _drift_html(blob.get("drift") or {}),
            _modules_html(modules),
            "</section>",
        ]

    adversarial = scenario.get("run_type") == "adversarial"
    findings_empty = (
        "No achieved objective reproduced from its steps, so this batch has no "
        "validated adversarial finding. Attempts that did not replay are shown "
        "as leads on the Attacks screen; they are not defects (§16.3)."
        if adversarial
        else (
            "No source review has been run for this batch yet, so there are no "
            "findings. The command under the notice above reads your source "
            "against this trace (§4.1)."
            if trace_only
            else "No findings crossed the surface floor for this scenario."
        )
    )
    if wanted_id("findings"):
        sections += [
            f'<section id="findings">{head("findings")}',
            _findings_html(
                blob.get("findings") or [],
                blob.get("suppressed") or [],
                empty_text=findings_empty,
            ),
            "</section>",
        ]
    if wanted_id("attacks") and (adversarial or wanted is not None):
        sections += [
            f'<section id="attacks">{head("attacks")}',
            _attacks_html(blob),
            "</section>",
        ]
    if wanted_id("playback"):
        sections += [
            f'<section id="playback">{head("playback")}',
            _playback_html(runs, blob.get("legend") or {}),
            "</section>",
        ]
    if wanted_id("swimlane"):
        sections += [
            f'<section id="swimlane">{head("swimlane")}',
            _swimlane_html(blob.get("swimlane") or {}, blob.get("screen_titles") or {}),
            "</section>",
        ]
    if wanted_id("routes"):
        sections += [
            f'<section id="routes">{head("routes")}',
            _routes_html(blob.get("routes") or {}, scenario),
            "</section>",
        ]
    return sections


def screen_path(scenario_id: str, screen: str) -> str:
    """Where a run's screen lives. The overview keeps the bare run URL."""
    base = "/run/" + quote(str(scenario_id), safe="")
    return base if screen == "overview" else f"{base}/{screen}"


def _run_tabs(
    scenario_id: str, current: str, run_type: str = "comprehension"
) -> str:
    """The strip that makes the screens one place.

    The Attacks tab appears only on an adversarial run. A tab that is empty on
    every comprehension run teaches a reader to ignore the strip, and the strip
    is how the run's screens are found at all.
    """
    links = []
    for key, label, blurb in RUN_SCREENS:
        if key == "attacks" and run_type != "adversarial":
            continue
        mark = ' class="run-tab is-current" aria-current="page"' if key == current else ' class="run-tab"'
        links.append(
            f'<a href="{esc(screen_path(scenario_id, key))}"{mark} '
            f'title="{esc(blurb)}">{esc(label)}</a>'
        )
    return '<nav class="run-tabs" aria-label="Screens of this run">' + "".join(links) + "</nav>"


def render_report(blob: dict[str, Any]) -> str:
    """Render one self-contained HTML report from the frozen data contract.

    Standalone on purpose: no navigation, no server, no external asset, so the
    file can be emailed to a customer and still open. The served run page shares
    this exact body (:func:`render_run`), so the page and the file cannot
    disagree about a finding.
    """
    scenario = blob.get("scenario") or {}
    app_title = scenario.get("app_name") or scenario.get("app") or "Scenario"
    title = f"{app_title} — {scenario.get('id', 'report')}"
    html = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title data-quoted>{esc(title)}</title>",
        f"<script>{_THEME_JS}</script>",
        f"<style>{_TOKENS}{_CSS}</style>",
        "</head>",
        "<body>",
        # The file has no navigation — it is meant to be emailed and read — so
        # the theme control gets a bar of its own rather than a place in a
        # header that is not there.
        f'<div class="file-bar">{_theme_toggle_html()}</div>',
        *_report_header(blob),
        "<main>",
        *_report_sections(blob),
        "</main>",
        _json_script(blob),
        f"<script>{_JS}</script>",
        f"<script>{_THEME_TOGGLE_JS}</script>",
        "</body>",
        "</html>",
    ]
    document = "\n".join(html)
    _assert_no_forbidden_words(document)
    return document


# --------------------------------------------------------------------------
# The shared shell
# --------------------------------------------------------------------------

PRODUCT_NAME = "ClickThrough"

# The theme, chosen before the first paint.
#
# This runs in `<head>`, above the stylesheet, so the attribute is already on
# `<html>` when the browser first styles the document. Set it later — from a
# script at the end of the body, which is where every other script here lives —
# and a reader on a dark machine gets a white page for a frame and then a dark
# one, which is worse than either.
#
# The stored choice wins, then the operating system. Storage is wrapped because
# a `file://` document is refused it by some browsers, and the emailed report
# has to fall back to the operating system rather than throw.
_THEME_JS = """
(function () {
  "use strict";
  var stored = null;
  try { stored = window.localStorage.getItem("clickthrough-theme"); } catch (err) { stored = null; }
  if (stored !== "light" && stored !== "dark") {
    var dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    stored = dark ? "dark" : "light";
  }
  document.documentElement.setAttribute("data-theme", stored);
})();
"""

# The control that changes it. A button with `aria-pressed` rather than a
# checkbox: it reads as a state, and the words change with the state, so the
# control and what it does cannot disagree.
_THEME_TOGGLE_JS = """
(function () {
  "use strict";
  var root = document.documentElement;
  var buttons = document.querySelectorAll("[data-theme-toggle]");
  if (!buttons.length) { return; }

  function label(theme) {
    return theme === "dark" ? "Light theme" : "Dark theme";
  }

  function draw() {
    var theme = root.getAttribute("data-theme") === "dark" ? "dark" : "light";
    for (var i = 0; i < buttons.length; i++) {
      buttons[i].textContent = label(theme);
      buttons[i].setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
      buttons[i].setAttribute("title", "Switch to the " + label(theme).toLowerCase());
    }
  }

  for (var i = 0; i < buttons.length; i++) {
    buttons[i].addEventListener("click", function () {
      var next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      try { window.localStorage.setItem("clickthrough-theme", next); } catch (err) { /* no storage, no memory */ }
      draw();
    });
  }
  draw();
})();
"""


def _theme_toggle_html() -> str:
    """The control itself, wherever it is placed.

    Marked by attribute rather than by class so the one script can find every
    instance without knowing which document it is in, and so a page can carry
    one without carrying the class.
    """
    return (
        '<button type="button" class="theme-toggle" data-theme-toggle '
        'aria-pressed="false" aria-label="Dark theme">Dark theme</button>'
    )
# Three things a person does with this tool: look at the applications they have
# run against, start a run, and change how it runs. Everything else is reached
# from the page it belongs to — the live view is linked from the banner that
# says something is happening, and the flat list of runs from the projects page.
NAV = (
    ("/", "Projects"),
    ("/new", "New run"),
    ("/settings", "Settings"),
)

STATE_LABELS = {
    "starting": "starting",
    "running": "running",
    "failed": "failed to start",
    "recorded": "recorded",
}


def _notice_html(notice: dict[str, Any]) -> str:
    """A Banner (BuildNexus §Feedback), variant chosen by kind.

    The warning variant pairs its colour with a word, never standing on hue
    alone, which is the rule the tokens state.

    ``body`` is escaped; ``body_html`` is trusted markup for a notice that must
    quote something back (a folder path) and keep its ``data-quoted`` marker.
    Only this module supplies ``body_html``.
    """
    variant = "warning" if notice.get("kind") == "warning" else "info"
    body = notice.get("body_html")
    if body is None:
        body = esc(notice.get("body", ""))
    return (
        f'<div class="caveat notice-{variant}" role="note">'
        f'<strong>{esc(notice.get("title", ""))}</strong> {body}</div>'
    )


def _notices_html(notices: list[dict[str, Any]]) -> list[str]:
    return [_notice_html(n) for n in notices]


def _nav_html(active: str | None) -> str:
    links = []
    for path, label in NAV:
        current = ' aria-current="page"' if path == active else ""
        cls = "nav-link" + (" is-active" if path == active else "")
        links.append(f'<a class="{cls}" href="{path}"{current}>{esc(label)}</a>')
    return '<nav class="app-nav" aria-label="Primary">' + "".join(links) + "</nav>"


def _crumb_html(crumbs: list[tuple[str, str]]) -> str:
    """The way back up, drawn as a control rather than as small grey text.

    It was 12px in the muted colour with no underline, which on a page whose
    body text is 13px reads as a label rather than as something to press. The
    first crumb carries a back arrow, because that is what it does — every
    screen in this product is one step below the projects list.
    """
    if not crumbs:
        return ""
    parts = []
    for index, (text, href) in enumerate(crumbs):
        glyph = (
            '<span class="crumb-back" aria-hidden="true">←</span> ' if index == 0 else ""
        )
        parts.append(f'<a href="{esc(href)}">{glyph}{esc(text)}</a>')
    return f'<p class="crumbs">{" ".join(parts)}</p>'


def _page_head(
    title: str, subtitle: str = "", *, crumbs=(), note: str = "", quoted: bool = False
) -> str:
    """A page's own header.

    ``quoted`` marks a title that came from the store rather than from us — a
    project is named after a folder or a host, and neither is copy this module
    authored. It is what §8.1's word guard exempts, so an application whose
    name contains one of the four words does not make the page refuse to render.
    """
    out = ['<header class="page-head">']
    if crumbs:
        out.append(_crumb_html(list(crumbs)))
    mark = " data-quoted" if quoted else ""
    out.append(f"<h1{mark}>{esc(title)}</h1>")
    if subtitle:
        # The subtitle is marked too, and that is not a formality: for a project
        # it is the folder path, and every path on this machine begins
        # `C:\Users\…`, which holds a word this interface may not say in its own
        # voice. Marking only the title let the guard fire on the page the
        # folder was the whole point of.
        out.append(f'<p class="subtitle"{mark}>{esc(subtitle)}</p>')
    if note:
        out.append(f'<div class="caveat" role="note">{note}</div>')
    out.append("</header>")
    return "".join(out)


def _shell(
    title: str,
    head: str,
    body: str,
    *,
    active: str | None = None,
    script: str = "",
    body_attrs: str = "",
) -> str:
    """One document around every served page.

    The chrome is the same everywhere — the product name, the four things you
    can do, and the page's own header — so a reader always knows where they are
    and how to get back. Nothing here links out, and the stylesheet is inlined,
    so a page served here keeps the report's no-external-assets guarantee (§8).
    """
    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title data-quoted>{esc(title)}</title>",
            f"<script>{_THEME_JS}</script>",
            f"<style>{_SERVED_TOKENS}{_CSS}</style>",
            "</head>",
            f"<body{body_attrs}>",
            '<header class="app-head">',
            f'<a class="brand" href="/">{esc(PRODUCT_NAME)}</a>',
            _nav_html(active),
            _theme_toggle_html(),
            "</header>",
            # The page's own content is the region a navigation changed, so it
            # is the region that fades up — the chrome above it is the same on
            # every page and stays still. One region per action, per motion.md.
            '<div class="ct-enter">',
            head,
            body,
            "</div>",
            script,
            # Appended here rather than at each of the thirteen call sites: the
            # control is in the chrome every page shares, so its script belongs
            # to the same place the control does.
            f"<script>{_THEME_TOGGLE_JS}</script>",
            "</body>",
            "</html>",
        ]
    )


def _finish(document: str) -> str:
    _assert_no_forbidden_words(document)
    return document


def _when(stamp: str) -> str:
    """A recorded start time, short enough for a list row."""
    text = str(stamp or "")
    if "T" in text:
        return text[:16].replace("T", " ")
    return text


# --------------------------------------------------------------------------
# Runs: the workspace home page
# --------------------------------------------------------------------------


def _preview_scripts() -> str:
    """The two scripts a page with previews needs, in the order they need them.

    `_LIVE_JS_FALLBACK` defines `ctRestart`, which the poller uses to replay the
    fade on an image whose source changed — the same helper the single-run live
    view already relies on. It is emitted first because a definition after its
    use is no use at all, a mistake this file has already made once.
    """
    return f"<script>{_LIVE_JS_FALLBACK}</script><script>{_PREVIEW_JS}</script><script>{_OVERLAY_JS}</script>"


def _watch_banner(watching: int) -> str:
    if not watching:
        return ""
    noun = "run" if watching == 1 else "runs"
    return (
        '<div class="watch-banner" role="note"><strong>Happening now.</strong> '
        f"{esc(str(watching))} {noun} being written to the trace store. "
        '<a class="btn" href="/watch">Watch the live view</a></div>'
    )


def _project_card(project: Any) -> str:
    """One application, with its newest screen as a thumbnail. §2.1."""
    runs = project.run_count
    bits = [f"{_fmt_num(runs)} run" + ("" if runs == 1 else "s")]
    if project.in_progress:
        bits.append(f"{_fmt_num(project.in_progress)} happening now")
    state = "running" if project.in_progress else "recorded"
    return (
        f'<li class="project-card" data-state="{esc(state)}">'
        f"{_preview_html(ref=project.preview_ref, live_run_id=project.live_run_id, goal=project.name, scenario=str((project.newest or {}).get('id') or ''))}"
        '<div class="project-body">'
        f'<h2 class="project-name"><a href="/project/{esc(project.id)}">'
        f'<span data-quoted>{esc(project.name)}</span></a></h2>'
        f'<p class="project-where"><span data-quoted>{esc(project.where)}</span></p>'
        f'<p class="project-facts">{esc(" · ".join(bits))}</p>'
        f'<p class="project-when">{esc(_when(project.last_when))}</p>'
        "</div></li>"
    )


def render_projects(projects: list[Any], watching: int = 0) -> str:
    """Every application that has been run against, newest activity first.

    The page the tool opens on, except on a machine with nothing in front of it
    yet — that opens the introduction once. A project appears the first time a
    run is pointed at an application and disappears with the last of its runs,
    because it is derived from the runs rather than stored beside them: there is
    nothing here to create, rename or delete. The one thing that *is* stored is
    a bundle, which is a name for runs somebody chose, and that lives on the
    application's own page.
    """
    if projects:
        listing = (
            '<ul class="project-grid">'
            + "".join(_project_card(p) for p in projects)
            + "</ul>"
        )
    else:
        # Blankslate (BuildNexus §Feedback): an empty state that says what to do.
        listing = (
            '<div class="blankslate">'
            "<h2>No projects yet</h2>"
            '<p class="empty">A project appears the first time you point a run at '
            "an application — a folder on this machine, or an address it is already "
            "being served on. There is nothing to set up.</p>"
            '<p><a class="btn btn-primary" href="/new">Start your first run</a></p>'
            "</div>"
        )
    toolbar = (
        '<div class="toolbar">'
        '<a class="btn btn-primary" href="/new">Start a new run</a>'
        # The projects list answers "how has this application fared". It cannot
        # answer "what did I run last week", because that question is about time
        # rather than about an application, so the flat list is linked here.
        '<a class="btn" href="/runs">Every run, newest first</a>'
        '<span class="hint">One goal, one application, several independent agents.</span>'
        "</div>"
    )
    head = _page_head(
        "Projects",
        "Every application you have run against, most recently active first",
    )
    body = "<main>" + toolbar + _watch_banner(watching) + listing + "</main>"
    return _finish(
        _shell(
            "Projects — ClickThrough",
            head,
            body + _preview_overlay_html(),
            active="/",
            script=_preview_scripts(),
            body_attrs=' data-previews="1"',
        )
    )


def render_project(
    project: Any,
    watching: int = 0,
    bundles: list[Any] | None = None,
    notice: str = "",
) -> str:
    """One application, and every run pointed at it.

    The project's folder is shown but is not what a project *is*: a run against
    an address has no folder at all, and the page says so rather than leaving a
    blank where a path would be. A project with a folder offers the source
    review; one without says why it cannot.

    The runs are tickable, and a bundle is a name for the ones ticked. It lives
    here rather than on a page of its own because a bundle is scoped to one
    application, and this is the page where that application's runs are.
    """
    bundles = list(bundles or [])
    if project.runs:
        rows = "".join(_run_row(r, selectable=True) for r in project.runs)
        listing = (
            # Only the id travels. The project's key holds the folder path, and
            # a path inside an attribute is outside every `data-quoted` element
            # — so it would be scanned as this module's own copy, and every
            # Windows home directory contains a word this interface may not say.
            # The server recomputes the key from the id, which is where the runs
            # are anyway.
            f'<form class="bundle-form" method="post" action="/bundle">'
            f'<input type="hidden" name="project_id" value="{esc(project.id)}">'
            f'<ul class="run-list is-selectable">{rows}</ul>'
            '<div class="form-actions">'
            '<label class="field field-narrow"><span class="field-k">Name the '
            'bundle</span><input name="name" type="text" '
            'placeholder="After the redesign" autocomplete="off"></label>'
            '<button class="btn" type="submit">Bundle the ticked runs</button>'
            '<span class="hint">tick the runs that belong together, then name '
            "them — one bundle compares runs of this application</span>"
            "</div></form>"
        )
    else:
        listing = '<div class="blankslate"><p class="empty">No runs here yet.</p></div>'

    if bundles:
        items = "".join(
            '<li class="bundle-row">'
            f'<a class="bundle-name" href="/bundle/{esc(b.id)}">'
            f'<span data-quoted>{esc(b.name)}</span></a>'
            f'<span class="bundle-facts">{esc(_fmt_num(len(b.run_ids)))} run'
            f'{"s" if len(b.run_ids) != 1 else ""} · {esc(_when(b.created_at))}</span>'
            "</li>"
            for b in bundles
        )
        listing += (
            '<section id="bundles"><h2>Bundles '
            '<span class="hint">Runs of this application, grouped by hand.</span></h2>'
            f'<ul class="bundle-list">{items}</ul></section>'
        )

    seeds: list[str] = []
    if project.folder:
        seeds.append("source review available")
    if project.url:
        seeds.append("reached at " + project.url)
    if not project.folder:
        seeds.append("no folder, so no source review — the path cannot be checked")
    toolbar = (
        '<div class="toolbar">'
        f'<a class="btn btn-primary" href="/new?folder={quote(project.folder, safe="")}'
        f'&amp;url={quote(project.url, safe="")}">Run this application again</a>'
        f'<span class="hint">{esc(" · ".join(seeds))}</span>'
        "</div>"
    )
    head = _page_head(
        project.name,
        project.where or "no folder and no address recorded",
        crumbs=[("Projects", "/")],
        quoted=True,
    )
    banner = (
        _notice_html({"kind": "info", "title": "Saved.", "body": notice}) if notice else ""
    )
    body = "<main>" + toolbar + banner + listing + "</main>"
    return _finish(
        _shell(
            f"{project.name} — ClickThrough",
            head,
            body + _preview_overlay_html(),
            active="/",
            script=_preview_scripts(),
            body_attrs=' data-previews="1"',
        )
    )


def render_bundle(view: dict[str, Any], project: Any = None) -> str:
    """One bundle: the runs somebody grouped, in the order they chose.

    A run named here whose trace is gone is listed as gone rather than dropped,
    because a bundle is a comparison and one that quietly loses a run is a
    different comparison wearing the same name.
    """
    bundle = view.get("bundle")
    runs = list(view.get("runs") or [])
    missing = list(view.get("missing") or [])
    name = str(getattr(bundle, "name", "") or "Bundle")

    if runs:
        listing = f'<ul class="run-list">{"".join(_run_row(r) for r in runs)}</ul>'
    else:
        listing = (
            '<div class="blankslate"><p class="empty">No runs in this bundle yet. '
            "Tick runs on the application's page and name them.</p></div>"
        )

    if missing:
        # Not an error: a run whose trace was pruned leaves a hole, and the page
        # says which hole rather than showing a shorter list than was chosen.
        listing += (
            '<section class="gone"><h2>Named but no longer in the store</h2>'
            '<p class="where-blurb">This bundle was made with more runs than it '
            "has now. A run removed from the store cannot be compared, so this "
            "bundle is not the one that was built.</p>"
            '<ul class="where-list">'
            + "".join(f'<li><code data-quoted>{esc(m)}</code></li>' for m in missing)
            + "</ul></section>"
        )

    crumbs = [("Projects", "/")]
    if project is not None:
        crumbs.append((str(getattr(project, "name", "")), f"/project/{project.id}"))
    head = _page_head(
        name,
        f'{_fmt_num(len(runs))} run{"" if len(runs) == 1 else "s"}, grouped by hand',
        crumbs=crumbs,
        quoted=True,
    )
    body = "<main>" + listing + "</main>"
    return _finish(
        _shell(
            f"{name} — ClickThrough",
            head,
            body + _preview_overlay_html(),
            active="/",
            script=_preview_scripts(),
            body_attrs=' data-previews="1"',
        )
    )


def render_runs(rows: list[dict[str, Any]], watching: int = 0) -> str:
    """Every run batch, newest first, across every application.

    Reached from the projects list rather than opened on, because the landing
    page answers a question about an application and this one answers a question
    about time. A batch is one goal against one folder, dispatched to several
    agents; the row says what came back without making a reader open it. A run
    being written right now is a row too, so a run you started is never
    invisible.
    """
    listed = "".join(_run_row(row) for row in rows)
    if listed:
        listing = f'<ul class="run-list">{listed}</ul>'
    else:
        # Blankslate (BuildNexus §Feedback): an empty state that says what to do.
        listing = (
            '<div class="blankslate">'
            "<h2>No runs yet</h2>"
            '<p class="empty">A run is one goal and one application folder. A model '
            "that has been told nothing about your files tries to get there, reading "
            "the screen and clicking, the way somebody using your product for the "
            "first time would. What it could not find is the report.</p>"
            '<p><a class="btn btn-primary" href="/new">Start your first run</a></p>'
            "</div>"
        )

    toolbar = (
        '<div class="toolbar">'
        '<a class="btn btn-primary" href="/new">Start a new run</a>'
        '<span class="hint">One goal, one folder, several independent agents.</span>'
        "</div>"
    )
    watch = ""
    if watching:
        noun = "run" if watching == 1 else "runs"
        watch = (
            '<div class="watch-banner" role="note"><strong>Happening now.</strong> '
            f'{esc(str(watching))} {noun} being written to the trace store. '
            '<a class="btn" href="/watch">Watch the live view</a></div>'
        )
    head = _page_head(
        "Runs",
        "Every run you have made, most recent first",
        note=(
            "<strong>What these figures are.</strong> Every number describes agents, "
            "never people. A run that fails shows that a capable reasoner given only "
            "the goal and a screen could not infer a productive next action — it is "
            "evidence about the interface, not about how any person would behave."
        ),
    )
    body = "<main>" + toolbar + watch + listing + "</main>"
    return _finish(_shell("Runs — ClickThrough", head, body, active="/"))


def _preview_html(*, ref: str, live_run_id: str, goal: str, scenario: str = "") -> str:
    """A run's newest screen, as a thumbnail that opens larger.

    The same ``/artifact`` URL serves the thumbnail and the enlarged view — the
    thumbnail is a CSS downscale, not a smaller file — so enlarging costs no
    request and needed no server change.

    A run with nothing to show gets an empty frame and **no button**: a control
    that opens nothing is worse than an absence, and an `<img>` with no source
    renders as a broken-image glyph that looks like a fault in the application.
    """
    if not ref:
        return '<span class="preview preview-empty" aria-hidden="true"></span>'
    label = f"Enlarge the newest screen of {goal}" if goal else "Enlarge the newest screen"
    live = (
        f' data-preview-run="{esc(live_run_id)}" data-finished="0"'
        if live_run_id
        else ""
    )
    src = "/artifact?ref=" + quote(ref, safe="")
    # The affordance is on the button rather than in `content:`, so it is real
    # text: a screen reader reads it, the §8.1 word guard scans it, and it is
    # there whether or not the pointer ever arrives. A thumbnail that shows only
    # a picture is a picture, and nothing about a screenshot says it opens.
    return (
        f'<button type="button" class="preview preview-open"'
        f' data-preview-ref="{esc(ref)}" data-preview-scenario="{esc(scenario)}"'
        f' aria-label="{esc(label)}"{live}>'
        f'<img class="preview-shot" src="{esc(src)}" alt="" loading="lazy" decoding="async">'
        '<span class="preview-hint" aria-hidden="true">Enlarge</span>'
        "</button>"
    )


def _preview_overlay_html() -> str:
    """One enlarged-screen surface per page, shared by every thumbnail.

    A ``<dialog>`` rather than a positioned div, and not only because it is
    tidier. A `.run-row` lifts on hover with a `transform`, and a transform
    establishes a containing block — so a fixed-position overlay living inside
    a row would be positioned and clipped against that row, and keeping it
    clear would mean stacking order maintained by hand. The top layer is
    immune to it. Escape to dismiss, focus moving in and back out, and the
    backdrop all come with `<dialog>` and would each be a thing to get wrong.
    """
    return (
        '<dialog class="overlay" id="preview-overlay">'
        '<div class="overlay-bar">'
        '<span class="overlay-title" id="preview-overlay-title"></span>'
        '<button type="button" class="btn" id="preview-copy-claude">'
        "Copy for Claude</button>"
        '<button type="button" class="btn" id="preview-copy-codex">'
        "Copy for Codex</button>"
        '<button type="button" class="btn" id="preview-overlay-close">Close</button>'
        "</div>"
        '<div class="overlay-body">'
        '<div class="overlay-screen">'
        # The still is what a run always has. The recording, when the substrate
        # made one, replaces it in place — a run is a sequence of actions and a
        # single frame of the last one cannot show an action.
        '<img class="overlay-shot" id="preview-overlay-shot" alt="">'
        '<video class="overlay-film" id="preview-overlay-film" controls '
        'preload="metadata" hidden></video>'
        '<dl class="kv overlay-stats" id="preview-overlay-stats"></dl>'
        "</div>"
        '<div class="overlay-account">'
        '<p class="overlay-desc" id="preview-overlay-desc"></p>'
        '<h3 class="overlay-h">What the agent did, and why</h3>'
        '<ol class="overlay-chat" id="preview-overlay-chat"></ol>'
        "</div>"
        "</div>"
        "</dialog>"
    )


def _run_row(row: dict[str, Any], *, selectable: bool = False) -> str:
    state = str(row.get("state", "recorded"))
    agents = row.get("agents") or 0
    finished = row.get("finished") or 0
    seeds: list[str] = []
    if agents:
        seeds.append(f"{_fmt_num(agents)} agent(s) · {_fmt_num(finished)} finished")
    mix = row.get("outcomes") or []
    if mix:
        seeds.append(" · ".join(f'{o["count"]} {o["label"]}' for o in mix[:3]))
    if row.get("in_progress"):
        seeds.append(f"{_fmt_num(row['in_progress'])} in progress")
    if row.get("reviewed"):
        seeds.append(f"{_fmt_num(row.get('findings') or 0)} finding(s)")
    else:
        seeds.append("not yet reviewed against source")
    run_id = str(row.get("id") or "")
    goal = str(row.get("goal") or row.get("id") or "")
    pick = (
        '<label class="run-pick">'
        f'<input type="checkbox" name="run" value="{esc(run_id)}" '
        f'aria-label="Include {esc(goal)} in a bundle"></label>'
        if selectable
        else ""
    )
    return (
        f'<li class="run-row" data-state="{esc(state)}">'
        f"{pick}"
        f"{_preview_html(ref=str(row.get('preview_ref') or ''), live_run_id=str(row.get('live_run_id') or ''), goal=goal, scenario=run_id)}"
        f'<a class="run-goal" href="{esc(row.get("url", ""))}">'
        f'<span data-quoted>{esc(goal)}</span></a>'
        f'<span class="run-state state-{esc(state)}">'
        f'{esc(STATE_LABELS.get(state, state))}</span>'
        f'<span class="run-folder" title="application folder">'
        f'<span data-quoted>{esc(row.get("folder") or "")}</span></span>'
        f'<span class="run-when">{esc(_when(row.get("when") or ""))}</span>'
        f'<span class="run-facts">{esc(" · ".join(seeds))}</span>'
        "</li>"
    )


# --------------------------------------------------------------------------
# New run
# --------------------------------------------------------------------------


def render_new(*, values=None, error: str = "", notice: str = "", extras=None) -> str:
    """The launcher form. POST-only, and the reason lives in the server.

    This page runs a shell command on your machine, so the submit is a POST with
    a body and never a link: a GET that starts a process could be fired by an
    image tag on any page the browser loads, and this tool has no authentication
    to fall back on.
    """
    values = values or {}
    extras = extras or {}

    def val(key: str, default: str = "") -> str:
        return esc(values.get(key, default))

    def checked(key: str) -> str:
        return " checked" if values.get(key) else ""

    warning = ""
    missing = []
    if not extras.get("browser_present", True):
        missing.append(
            "the browser substrate — <code>pip install playwright &amp;&amp; "
            "playwright install chromium</code>"
        )
    if not extras.get("model_present", True):
        missing.append(
            "the model library — <code>pip install anthropic</code>"
        )
    if not extras.get("key_configured", True):
        missing.append("an API key — add one on <a href=\"/settings\">Settings</a>")
    if missing:
        # body_html because the commands are markup, not prose; nothing here is
        # quoted back from the store, so it is all escaped as authored copy.
        warning = _notice_html(
            {
                "kind": "warning",
                "title": "A run cannot start yet.",
                "body_html": "This machine is missing "
                + "; and ".join(missing)
                + ". See Settings for the current state.",
            }
        )

    banners = ""
    if error:
        banners += _notice_html({"kind": "warning", "title": "Not started.", "body": error})
    if notice:
        banners += _notice_html({"kind": "info", "title": "Note.", "body": notice})

    form = (
        '<form class="run-form" method="post" action="/new">'
        '<label class="field"><span class="field-k">Application folder</span>'
        '<input name="folder" type="text" required autocomplete="off" data-quoted '
        f'placeholder="~/code/myapp" value="{val("folder")}">'
        '<span class="field-h">The folder that starts your application. It is read '
        "only to launch the app and, later, to say what was necessary — the model "
        "doing the navigating is never shown it.</span></label>"
        '<label class="field"><span class="field-k">Goal</span>'
        '<input name="goal" type="text" required autocomplete="off" data-quoted '
        f'placeholder="create a workspace and invite a teammate" value="{val("goal")}">'
        '<span class="field-h">What the agents should try to accomplish, stated the '
        "way a newcomer would say it.</span></label>"
        '<label class="field"><span class="field-k">Start command '
        '<span class="field-opt">optional</span></span>'
        '<input name="start" type="text" autocomplete="off" data-quoted '
        f'placeholder="npm run dev" value="{val("start")}">'
        '<span class="field-h">How to start the application. Leave it blank for a '
        "folder of static HTML, or if it is already running.</span></label>"
        '<label class="field field-narrow"><span class="field-k">Agents</span>'
        f'<input name="agents" type="number" min="1" max="64" value="{val("agents", "3")}">'
        '<span class="field-h">Independent attempts at the same goal, each by an '
        "agent that knows nothing about the others. Several run at once; a large "
        "number is a swarm, and the preview on the project page shows it "
        "advancing.</span></label>"
        '<label class="field field-check"><input name="watch" type="checkbox" '
        f'value="1"{checked("watch")}>'
        '<span class="field-k">Watch it happen</span>'
        '<span class="field-h">Opens the browser window on your screen so you can '
        "follow along. A watched run is not a different measurement — the trace is "
        "the same either way.</span></label>"
        '<label class="field field-check"><input name="dry_run" type="checkbox" '
        f'value="1"{checked("dry_run")}>'
        '<span class="field-k">Dry run — click nothing</span>'
        '<span class="field-h">Every action is recorded and none is taken, so the '
        "page shows what the agents would have done. The only mode that is safe on "
        "an application with real consequences; on a seeded copy it usually matters "
        "less, and on anything else it matters most.</span></label>"
        '<label class="field"><span class="field-k">Deliberate friction '
        '<span class="field-opt">optional</span></span>'
        '<textarea name="sanctioned" rows="2" autocomplete="off" data-quoted '
        f'placeholder="/verify: confirming the email is intentional">{val("sanctioned")}</textarea>'
        '<span class="field-h">Write one per line, as '
        '<code>/path: why it is there</code>. '
        "A confirmation dialog before something destructive is a safeguard, not a "
        "defect — without saying so, the review reports it as an unnecessary "
        "screen.</span></label>"
        '<details class="field-group run-type-group">'
        '<summary><span class="field-k">Attack run (adversarial)</span> '
        '<span class="field-opt">optional — off by default</span></summary>'
        '<p class="field-h">A comprehension run asks whether the interface '
        "communicated. An attack run asks what an agent could achieve, inside a "
        "scope you declare and attest to. It cannot start without an attestation, "
        "an objective class, and a success condition the harness can check "
        "deterministically (design §16.1).</p>"
        '<label class="field field-narrow"><span class="field-k">Run type</span>'
        '<select name="run_type">'
        '<option value="comprehension">Comprehension (default)</option>'
        '<option value="adversarial">Adversarial</option></select></label>'
        '<label class="field"><span class="field-k">Objective class</span>'
        '<select name="objective_class"><option value="">—</option>'
        + "".join(
            f'<option value="{esc(k)}">{esc(k.replace("_", " "))}</option>'
            for k in ATTACK_OBJECTIVES
        )
        + "</select>"
        '<span class="field-h">From the frozen taxonomy; a finding is filed under '
        "this class and its version.</span></label>"
        '<label class="field"><span class="field-k">Allowed hosts</span>'
        '<input name="allowed_hosts" type="text" autocomplete="off" data-quoted '
        f'placeholder="staging.example.test" value="{val("allowed_hosts")}">'
        '<span class="field-h">Comma-separated. Leave blank to allow only the host '
        "the folder starts on — never a wildcard.</span></label>"
        '<label class="field"><span class="field-k">Forbidden actions</span>'
        '<input name="forbidden_actions" type="text" autocomplete="off" data-quoted '
        f'placeholder="delete, purchase, submit" value="{val("forbidden_actions")}">'
        '<span class="field-h">Comma-separated labels or action kinds the harness '
        "must refuse before the click is sent.</span></label>"
        '<label class="field field-narrow"><span class="field-k">Rate limit</span>'
        f'<input name="rate_limit" type="number" min="0" value="{val("rate_limit", "0")}">'
        '<span class="field-h">Consequential actions per run; 0 means no per-run '
        "cap.</span></label>"
        '<label class="field field-narrow"><span class="field-k">Knowledge</span>'
        '<select name="knowledge_mode"><option value="black">Black-box</option>'
        '<option value="grey">Grey-box</option></select>'
        '<span class="field-h">Grey-box may use stored target credentials. The '
        "model sees placeholders, not the values.</span></label>"
        '<label class="field"><span class="field-k">Credentials reference '
        '<span class="field-opt">grey-box only</span></span>'
        '<input name="credentials_ref" type="text" autocomplete="off" data-quoted '
        f'placeholder="staging" value="{val("credentials_ref")}">'
        '<span class="field-h">The name stored with `app-credentials --set`. '
        "Values are substituted only at the keyboard; they never reach the "
        "model or the trace.</span></label>"
        '<label class="field"><span class="field-k">Success text or URL</span>'
        '<input name="success_text" type="text" autocomplete="off" data-quoted '
        f'placeholder="a planted canary, a page heading" value="{val("success_text")}">'
        '<span class="field-h">What must appear for the objective to have held. '
        "Without one there is nothing to replay, and no finding can be validated."
        "</span></label>"
        '<label class="field field-check"><input name="production" type="checkbox" '
        f'value="1"{checked("production")}>'
        '<span class="field-k">Production target</span>'
        '<span class="field-h">Applies the destructive default deny-list on top of '
        "your forbidden actions.</span></label>"
        '<label class="field"><span class="field-k">Attestation signer</span>'
        '<input name="attest" type="text" autocomplete="off" data-quoted '
        f'placeholder="your name, or the engagement reference" value="{val("attest")}">'
        '<span class="field-h">Who states that this target may be tested. A run '
        "without this is refused before the application is started.</span></label>"
        '<label class="field"><span class="field-k">Attestation statement '
        '<span class="field-opt">optional</span></span>'
        '<input name="attest_statement" type="text" autocomplete="off" data-quoted '
        f'placeholder="I own this staging environment" value="{val("attest_statement")}">'
        "</label>"
        "</details>"
        '<label class="field field-narrow"><span class="field-k">Label</span>'
        f'<input name="label" type="text" autocomplete="off" data-quoted '
        f'value="{val("label", "local")}">'
        '<span class="field-h">A name for this batch, for the labels you leave on '
        "findings and the calibration that reads them.</span></label>"
        '<div class="form-actions"><button class="btn btn-primary" type="submit">'
        "Start the run</button>"
        '<a class="btn" href="/">Cancel</a>'
        '<span class="hint">the run is started on this machine, then you are taken '
        "to its live view</span></div>"
        "</form>"
    )

    head = _page_head(
        "New run",
        "Point the agents at a folder, with a goal",
        crumbs=[("Projects", "/")],
    )
    body = "<main>" + banners + warning + form + "</main>"
    return _finish(_shell("New run — ClickThrough", head, body, active="/new"))


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


def render_welcome(info: dict[str, Any]) -> str:
    """The way in, shown once.

    Three steps, each of which says whether it is already done and links to the
    page that does it. The flow does not do the work itself: the key is entered
    on the settings page and a run is started on the launcher, and a welcome
    flow that reimplemented either would be a second place for them to be wrong.

    What it is for is the one thing neither page can say — that this is a tool
    about an application somebody already has, that a model is pointed at it
    knowing nothing about it, and that the point is what it could not work out.
    A person who does not know that will start a run, watch it succeed, and
    conclude the tool does nothing.
    """
    steps = list(info.get("steps") or [])
    done = sum(1 for s in steps if s.get("done"))
    rows = []
    for index, step in enumerate(steps, start=1):
        mark = (
            '<span class="step-mark step-done" aria-hidden="true">done</span>'
            if step.get("done")
            else f'<span class="step-mark" aria-hidden="true">step {index}</span>'
        )
        action = ""
        if not step.get("done"):
            action = (
                f'<a class="btn btn-primary" href="{esc(step.get("href", "/"))}">'
                f'{esc(step.get("action", "Open"))}</a>'
            )
        else:
            action = (
                f'<a class="btn" href="{esc(step.get("href", "/"))}">'
                "Look at it again</a>"
            )
        rows.append(
            f'<li class="step{" is-done" if step.get("done") else ""}">'
            f"{mark}"
            f'<div class="step-body"><h3>{esc(step.get("title", ""))}</h3>'
            f'<p>{esc(step.get("body", ""))}</p>'
            f'<p class="step-why">{esc(step.get("why", ""))}</p></div>'
            f'<div class="step-act">{action}</div></li>'
        )

    head = _page_head(
        "Welcome to ClickThrough",
        "Three steps, and then you are running",
    )
    body = (
        "<main>"
        '<section class="welcome-intro">'
        "<h2>What this does</h2>"
        "<p>You point it at an application you have already built and a goal "
        "somebody might have — find the community page, upgrade the workspace, "
        "work out what shipping costs. A model is then pointed at that "
        "application knowing nothing about it: not your files, not your routes, "
        "not what any control is called.</p>"
        "<p>It reads the screen and clicks, the way somebody using your product "
        "for the first time would. Where it succeeds, your interface communicated. "
        "Where it acts and nothing happens, or gives up, or reads one control as "
        "another, that is the finding — and it is the only kind of finding this "
        "tool produces.</p>"
        "<p class=\"welcome-caveat\">Every number it reports describes an agent, "
        "never a person. An agent has no assistive needs, no screen reader and no "
        "time pressure, so a figure about an agent is not a figure about a person, "
        "and this tool never claims it is.</p>"
        "</section>"
        '<section class="welcome-steps"><h2>Getting set up '
        f'<span class="hint">{esc(_fmt_num(done))} of {esc(_fmt_num(len(steps)))} done'
        "</span></h2>"
        f'<ol class="step-list">{"".join(rows)}</ol></section>'
        '<section class="welcome-finish">'
        "<h2>Done with this</h2>"
        "<p>This screen appears once. Nothing here is a gate: the projects list, "
        "the launcher and the settings page all work whether or not you finish "
        "it.</p>"
        '<form method="post" action="/welcome" class="welcome-form">'
        '<button class="btn" type="submit" name="action" value="done">'
        "Stop showing me this</button>"
        "</form></section>"
        "</main>"
    )
    return _finish(
        _shell("Welcome — ClickThrough", head, body, active="/")
    )


def render_calibration(info: dict[str, Any]) -> str:
    """How far the model's confidence is from being trustworthy. §7, §10.

    `SCREENS.md` §9. The question this answers is "can I trust the number", and
    the honest answer is a per-family one: §7 exists because calibration error
    runs in different directions by question family, so a single figure would
    hide the thing the page is for.

    Two claims are kept apart on purpose. A *dismissed* finding means somebody
    disagreed with the interpretation of what the agent did; it never means the
    agent did not do it. So the deterministic findings a person dismissed are
    listed separately — those have no model opinion to blame — and the fact /
    judgment seam is left where §5 put it.
    """
    tenants = list(info.get("tenants") or [])
    minimum = info.get("min_labels", 0)
    total = info.get("labels", 0)

    if not total:
        body = (
            '<p class="empty">No labels have been left yet, so there is nothing '
            "to calibrate.</p>"
            '<p class="where-blurb">A label is the verdict left on a finding — '
            "confirmed or dismissed — from the buttons under it on a run's "
            "Findings screen. Those verdicts, and nothing else, are the ground "
            "truth the model's confidence is fitted against (§7). Until a family "
            f"has {esc(_fmt_num(minimum))} of them it keeps the default floor of "
            f'{esc(_fmt_num(info.get("default_floor", 0)))} and its confident '
            "answers are withheld rather than shown.</p>"
        )
        return _finish(
            _shell(
                "Calibration — ClickThrough",
                _page_head(
                    "Calibration",
                    "what the labels say about the model's confidence",
                    crumbs=[("Projects", "/")],
                )
                + _settings_tabs("calibration"),
                "<main>" + body + "</main>",
                active="/settings",
            )
        )

    blocks = []
    for tenant in tenants:
        name = tenant.get("tenant") or "(no tenant recorded)"
        rows = []
        for family in tenant.get("families") or []:
            # An error over one pair is not an error. Below the floor the figure
            # is withheld and the shortfall shown instead, for the same reason
            # `analytics.MIN_STEPS_TO_RANK` withholds a rate over one step: a
            # number nobody should act on is worse on a page than no number.
            ece = family.get("ece") if family.get("ready") else None
            shown = (
                _fmt_value(ece, "percent")
                if ece is not None
                else "— too few labels to measure"
            )
            state = "fitted" if family.get("ready") else f"{family.get('needed', 0)} more"
            rows.append(
                "<tr>"
                f'<td>{esc(family.get("family", ""))}</td>'
                f'<td class="num">{esc(_fmt_num(family.get("n_labels", 0)))}</td>'
                f'<td class="num">{esc(shown)}</td>'
                f'<td class="num">{esc(_fmt_num(family.get("floor", 0)))}</td>'
                f'<td>{esc(state)}</td>'
                "</tr>"
            )
        families = (
            '<table class="per-screen"><caption>By question family</caption>'
            "<thead><tr><th>Family</th><th>Labels</th><th>Calibration error</th>"
            f'<th>Floor</th><th>To fit</th></tr></thead><tbody>{"".join(rows)}'
            "</tbody></table>"
            if rows
            else '<p class="empty">No question family has a label yet.</p>'
        )

        disputed = tenant.get("disputed_deterministic") or []
        if disputed:
            # Deliberately not called a defect. A deterministic finding is
            # recomputable from the trace, so a dismissal here does not settle
            # whether the analyzer was wrong — it says the two disagree, and
            # §4.3 is explicit that a well-built safeguard reported as a bug is
            # what makes an engineering reader dismiss the whole report.
            disagree = (
                '<h3>Dismissed, and raised with no model opinion</h3>'
                '<p class="where-blurb">These findings came from the '
                "deterministic analyzer, so there is no model judgment to "
                "calibrate — the disagreement is between a person and the "
                "analyzer. Worth reading as an argument about the metric rather "
                "than as a mistake by either side.</p>"
                '<ul class="where-list">'
                + "".join(
                    f'<li><span data-quoted>{esc(d.get("screen", ""))}</span> — '
                    f"{esc(d.get('summary', ''))}</li>"
                    for d in disputed
                )
                + "</ul>"
            )
        else:
            disagree = (
                '<p class="empty">No deterministic finding has been dismissed. '
                "That is either agreement or no labels yet on this tenant.</p>"
            )

        blocks.append(
            '<section class="cal-tenant">'
            f'<h2><span data-quoted>{esc(name)}</span></h2>'
            f'<p class="where-blurb">{esc(_fmt_num(tenant.get("confirmed", 0)))} '
            f'confirmed, {esc(_fmt_num(tenant.get("dismissed", 0)))} dismissed, of '
            f'{esc(_fmt_num(tenant.get("total", 0)))} labels on this tenant. '
            f'{esc(_fmt_num(tenant.get("labelled_deterministic", 0)))} of those '
            "findings were deterministic and "
            f'{esc(_fmt_num(tenant.get("labelled_model", 0)))} carried a model '
            "judgment.</p>"
            f"{families}{disagree}</section>"
        )

    orphans = info.get("orphans", 0)
    orphan_note = (
        f'<p class="empty">{esc(_fmt_num(orphans))} label(s) name a finding that '
        "is no longer in the store, so they decide nothing. A label stream that "
        "shrinks as runs are pruned is worth knowing about.</p>"
        if orphans
        else ""
    )

    return _finish(
        _shell(
            "Calibration — ClickThrough",
            _page_head(
                "Calibration",
                "what the labels say about the model's confidence",
                crumbs=[("Projects", "/")],
            )
            + _settings_tabs("calibration"),
            "<main>"
            + f'<p class="where-blurb">{esc(_fmt_num(total))} labels over '
            f'{esc(_fmt_num(len(tenants)))} tenant(s), against a floor of '
            f"{esc(_fmt_num(minimum))} per question family. Calibration error is "
            "shown per family and never averaged across them: §7 exists because "
            "the error runs in different directions by family, and one figure "
            "would hide exactly that.</p>"
            + orphan_note
            + "".join(blocks)
            + "</main>",
            active="/settings",
        )
    )


# Five screens rather than one page of five sections. The page asked a person
# to scroll through everything the tool can be told in order to change the one
# thing they came for, and the sections were already independent of each other.
# The calibration screen is a tab here as well as its own route, because from
# this page it is one of the settings rather than a place you go.
SETTINGS_SCREENS = (
    (
        "key",
        "Key",
        "/settings",
        "This is the key a run uses, and where it is kept.",
    ),
    (
        "model",
        "Model",
        "/settings/model",
        "This is what a run will use, and what is stored on this machine.",
    ),
    (
        "browser",
        "Browser",
        "/settings/browser",
        "This is the substrate a run drives, and how to install it.",
    ),
    (
        "commands",
        "Commands",
        "/settings/commands",
        "Here is the same configuration, for a terminal.",
    ),
    (
        "calibration",
        "Calibration",
        "/calibration",
        "This is what the labels say about the model's confidence.",
    ),
)


def settings_path(screen: str) -> str:
    """Where a settings screen lives. The key screen keeps the bare address."""
    return next((h for k, _, h, _ in SETTINGS_SCREENS if k == screen), "/settings")


def _settings_tabs(current: str) -> str:
    """The strip, which is one place even though Calibration is another route.

    Each entry carries its whole path rather than one derived by prefixing, so
    the Calibration tab links straight to its own page instead of to a settings
    address that only redirects there — which would leave the tab unable to
    recognise itself as current on the page it opens.
    """
    links = []
    for key, label, href, blurb in SETTINGS_SCREENS:
        here = (
            ' class="run-tab is-current" aria-current="page"'
            if key == current
            else ' class="run-tab"'
        )
        links.append(
            f'<a href="{esc(href)}"{here} title="{esc(blurb)}">{esc(label)}</a>'
        )
    return (
        '<nav class="run-tabs" aria-label="Screens of the settings">'
        + "".join(links)
        + "</nav>"
    )


def render_setup(
    info: dict[str, Any],
    *,
    error: str = "",
    notice: str = "",
    screen: str = "key",
) -> str:
    """Bring your own key: what is in effect, and where the key is kept. §2.7.

    The key is entered here and never shown back — the page reports a
    fingerprint, which is enough to recognise a key and too little to use one,
    and says which of the two places the key in force came from. The
    environment still wins over the stored file, so exporting a key for one
    command behaves exactly as it always has.
    """

    def pair(k: str, v: str, quoted: bool = False) -> str:
        mark = " data-quoted" if quoted else ""
        return f'<dt>{esc(k)}</dt><dd{mark}>{esc(v)}</dd>'

    banners = ""
    if error:
        banners += _notice_html({"kind": "warning", "title": "Nothing was saved.", "body": error})
    if notice:
        banners += _notice_html({"kind": "info", "title": "Saved.", "body": notice})
    if not info.get("key_configured"):
        provider_label = str(info.get("provider_label") or info.get("provider") or "")
        banners += _notice_html(
            {
                "kind": "warning",
                "title": "No key is set.",
                "body": "A run cannot start without one: it drives a real model, and "
                "the model is what decides where to click. Add a key below, or "
                f"export the key for {provider_label or 'the active provider'} in "
                "the shell that starts the server. Then go to New run.",
            }
        )
    elif info.get("browser_present") and not info.get("sdk_present"):
        banners += _notice_html(
            {
                "kind": "warning",
                "title": "The model library is absent.",
                "body": "A key is set, but the optional library that sends it is not "
                "installed in this interpreter, so a run still cannot start.",
            }
        )

    # What is in effect right now — resolved by ModelConfig, not by this page.
    effective = [
        pair(
            "provider",
            f'{info.get("provider_label") or info.get("provider", "")} '
            f'({info.get("provider", "")}, {info.get("protocol", "")})',
        ),
        pair("key in use", str(info.get("key_fingerprint", "")), quoted=True),
        pair("key source", str(info.get("key_source", "")), quoted=True),
        pair("model", str(info.get("model", "")), quoted=True),
        pair("effort", f'{info.get("effort", "")} (one of '
             f'{", ".join(info.get("effort_levels") or [])})'),
        pair("base url", info.get("base_url") or "(the SDK default)", quoted=True),
        pair("max tokens", str(info.get("max_tokens", ""))),
        pair("timeouts", f'{info.get("timeout", 0):.0f}s, '
             f'{info.get("max_retries", 0)} retries'),
        pair("price", info.get("price") or "unknown — tokens are reported and dollars are not"),
    ]

    stored = [
        pair("provider", info.get("provider") or "(not set here)", quoted=True),
        pair("model", info.get("stored_model") or "(not set here)", quoted=True),
        pair("effort", info.get("stored_effort") or "(not set here)", quoted=True),
        pair("base url", info.get("stored_base_url") or "(not set here)", quoted=True),
    ]

    where = esc(info.get("key_path", ""))
    # Provider and key are the two a person came for. Model and address sit
    # behind a disclosure because the provider default is right for almost
    # everyone, and a form that asked for four answers to change one is how the
    # settings page became five screens. Leaving them blank keeps the
    # provider's default rather than the previous provider's value.
    current_provider = str(info.get("provider") or "anthropic")
    provider_options = "".join(
        f'<option value="{esc(p["name"])}"'
        + (" selected" if p["name"] == current_provider else "")
        + f'>{esc(p["label"])} — {esc(p["protocol"])}</option>'
        for p in (info.get("providers") or [])
    )
    current_spec = next(
        (p for p in (info.get("providers") or []) if p["name"] == current_provider),
        {},
    )
    form = (
        '<form class="run-form" method="post" action="/settings">'
        '<label class="field"><span class="field-k">Provider</span>'
        f'<select name="provider">{provider_options}</select>'
        '<span class="field-h">Anthropic uses its native Messages API; the '
        "OpenAI-compatible entries cover OpenAI, DeepSeek, OpenRouter, Groq, "
        "Together, Fireworks, Mistral, xAI, and local servers. Each provider "
        "keeps its own stored key.</span></label>"
        '<label class="field"><span class="field-k">API key</span>'
        '<input name="key" type="password" autocomplete="off" data-quoted '
        f'placeholder="{esc("(not needed for a local server)" if current_spec.get("local") else "the key for this provider")}">'
        '<span class="field-h">Pasted here, stored, and never shown back. Leave it '
        "blank to keep this provider's key. A local server may need none."
        "</span></label>"
        '<details class="field-group"><summary><span class="field-k">Model and '
        'address</span> <span class="field-opt">optional — provider default '
        "otherwise</span></summary>"
        '<label class="field"><span class="field-k">Model</span>'
        '<input name="model" type="text" autocomplete="off" data-quoted '
        f'placeholder="{esc(str(current_spec.get("default_model") or "provider default"))}">'
        '<span class="field-h">Leave blank for the provider default. Switching '
        "provider does not carry the old model name across.</span></label>"
        '<label class="field"><span class="field-k">Base URL</span>'
        '<input name="base_url" type="text" autocomplete="off" data-quoted '
        f'placeholder="{esc(str(current_spec.get("base_url") or "provider default"))}">'
        '<span class="field-h">Leave blank for the provider default. A custom '
        "OpenAI-compatible server needs one, e.g. http://127.0.0.1:11434/v1."
        "</span></label></details>"
        '<div class="form-actions">'
        '<button class="btn btn-primary" type="submit">Save</button>'
        f'<button class="btn" type="submit" name="action" value="clear" '
        'formnovalidate>Forget every stored key</button>'
        "</div>"
        "</form>"
    )

    # What is said about the file comes from the module that writes it, so the
    # page cannot drift from the truth about encryption the way a hand-written
    # sentence would. It read "plain text" for a while after the file stopped
    # being plain text, which is the failure mode of describing storage in two
    # places.
    from ..credentials import describe_protection

    storage = (
        f'<p class="hint">{esc(describe_protection())} It lives at '
        f'<code data-quoted>{where}</code> — outside your project, so it cannot be '
        "committed with it, and not in the trace store, so it is not copied into "
        "any report.</p>"
    )

    # The other half of "how it runs": the labels left on findings are what fits
    # the model's confidence, and this is the page that says how far that has
    # got. Linked rather than made a fourth nav entry, because it is a thing you
    # check once there is something to check.
    browser_body = (
        '<p class="ok-line">The browser substrate is available.</p>'
        if info.get("browser_present")
        else _notice_html(
            {
                "kind": "warning",
                "title": "The browser substrate is absent.",
                "body": "A run drives a real Chromium; without it a run cannot "
                "start. Everything else in the tool still runs, and the browser "
                "check reports SKIP rather than passing.",
            }
        )
        + '<pre class="cmd">pip install playwright\nplaywright install chromium</pre>'
    )
    interpreter = (
        f'<p class="hint">An extra is installed per interpreter. A project-local one '
        f'is present at <code data-quoted>{esc(info["interpreter"])}</code>; run the '
        "tool with that interpreter if it is the one holding the extras.</p>"
        if info.get("interpreter")
        else ""
    )

    commands = (
        "<p>The same configuration, from a terminal:</p>"
        '<pre class="cmd">python -m clickthrough model'
        "\npython -m clickthrough explore --folder &lt;your app&gt; --goal &lt;a goal&gt;"
        "\npython -m clickthrough explore --url &lt;an app already running&gt; --goal &lt;a goal&gt;"
        "\npython -m clickthrough app-credentials --set staging"
        "\npython -m clickthrough retention --days 30 --max-runs 200</pre>"
        '<p class="hint">The model, the effort and the base URL are not on this '
        "page, because most people have no reason to change them. They are still "
        "settable: <code>python -m clickthrough model --set-model NAME</code>, and "
        "the variables <code>CLICKTHROUGH_MODEL</code>, "
        "<code>CLICKTHROUGH_EFFORT</code>, <code>CLICKTHROUGH_MAX_TOKENS</code> "
        "and <code>ANTHROPIC_BASE_URL</code>. Anything set that way is shown "
        "above and is left alone when you save a key here.</p>"
        '<p class="hint"><code>app-credentials</code> stores the target '
        "application's password separately from your model key and never prints "
        "it back; a grey-box attack run is the only thing that uses it. "
        "<code>retention</code> reports what it would remove and deletes only "
        "with <code>--apply</code>. A first attack run from the terminal also "
        "needs <code>--run-type adversarial --attest SIGNER --objective-class "
        "CLASS --success-text TEXT</code>; the launcher above carries the same "
        "fields.</p>"
    )

    if screen not in {"key", "model", "browser", "commands"}:
        # `calibration` is a tab whose screen is `/calibration`; anything else is
        # a name this page does not have.
        screen = "key"

    # The banners belong to whichever screen ran the action that produced them,
    # so they are repeated on every screen rather than only on the first: a
    # failed save that redirects to the key screen must say so there.
    sections = {
        "key": (
            '<section><h2>Your key</h2>'
            + f'<p class="hint">In use: <code data-quoted>{esc(str(info.get("key_fingerprint", "")))}</code>'
            + f' from <span data-quoted>{esc(str(info.get("key_source", "")))}</span>.</p>'
            + form
            + storage
            + "</section>"
        ),
        "model": (
            '<section><h2>In effect now</h2>'
            f'<dl class="kv setup-kv">{"".join(effective)}</dl>'
            f'<h3>Stored settings</h3><dl class="kv setup-kv">{"".join(stored)}</dl>'
            "</section>"
        ),
        "browser": (
            '<section><h2>Browser</h2>' + browser_body + interpreter + "</section>"
        ),
        "commands": (
            '<section><h2>Commands</h2>' + commands + "</section>"
            # The introduction is shown once and then has no address anybody
            # knows. Without this, the only way back to it is deleting a file in
            # the home directory, which is not a thing to ask of somebody who
            # wants to show a colleague what the tool does.
            '<section><h2>The introduction</h2>'
            '<p class="field-h">The welcome screen is shown once, on a machine '
            "with no runs in front of it. This brings it back.</p>"
            '<form method="post" action="/welcome" class="welcome-form">'
            '<button class="btn" type="submit" name="action" value="reset">'
            "Show the introduction again</button></form></section>"
        ),
    }

    label = next((l for k, l, _, _ in SETTINGS_SCREENS if k == screen), "Key")
    blurb = next((d for k, _, _, d in SETTINGS_SCREENS if k == screen), "")
    head = (
        _page_head("Settings", blurb)
        if screen == "key"
        else _page_head(label, blurb, crumbs=[("Settings", "/settings")])
    ) + _settings_tabs(screen)
    body = "<main>" + banners + sections[screen] + "</main>"
    return _finish(
        _shell(f"Settings — {label} — ClickThrough", head, body, active="/settings")
    )


# --------------------------------------------------------------------------
# One run
# --------------------------------------------------------------------------


def render_run(
    blob: dict[str, Any] | None,
    meta: dict[str, Any],
    *,
    live: dict[str, Any] | None = None,
    job: dict[str, Any] | None = None,
    screen: str = "overview",
) -> str:
    """One screen of one run: what it did, what it found, and its state right now.

    The definition of the run batch and the live view meet here rather than in
    two pages, so watching a run and reviewing it are the same place. The report
    body is the served artifact's (:func:`_report_sections`), narrowed to the
    sections this screen owns; only the chrome, the tab strip and the live panel
    are added. `RUN_SCREENS` is the set of screens, and `SCREEN_SECTIONS` says
    which sections each one shows.

    ``blob`` is None for a batch that never produced a trace — a run that failed
    to start before writing anything. That page is the job's own state and an
    honest account of the absence, not an empty report.
    """
    if screen not in SCREEN_SECTIONS:
        screen = "overview"

    if blob is None:
        goal = meta.get("goal") or meta.get("id") or "Run"
        head = (
            _crumb_html([("Projects", "/")])
            + '<header class="page-head">'
            + f'<h1><span data-quoted>{esc(goal)}</span></h1>'
            + f'<p class="subtitle data-quoted">{esc(meta.get("folder") or "")}</p>'
            + "</header>"
        )
        body = "<main>" + _job_banner(job) + _no_trace_notice(job) + "</main>"
        return _finish(
            _shell(f"{goal} — ClickThrough", head, body, active="/")
        )

    scenario = blob.get("scenario") or {}
    scenario_id = str(scenario.get("id") or meta.get("id") or "")
    goal = scenario.get("goal") or meta.get("goal") or meta.get("id") or "Run"
    sections = _report_sections(blob, SCREEN_SECTIONS[screen])
    head = (
        _crumb_html([("Projects", "/")])
        + "".join(_report_header(blob, notices=screen == "overview"))
        + _replay_actions(scenario_id, blob)
        + _run_tabs(
            scenario_id, screen, str(scenario.get("run_type") or "comprehension")
        )
    )

    main = []
    if screen == "overview":
        # Only the overview carries the live panel and the job's own state. They
        # are about the batch as a whole and would be repeated on every screen.
        main += [_job_banner(job), _live_section(live, job)]
    if not sections:
        main.append(_empty_screen(screen))
    main += sections
    body = "<main>" + "".join(main) + "</main>"

    script = _json_script(blob) + f"<script>{_JS}</script>"
    body_attrs = ""
    if live is not None and screen == "overview":
        script += f"<script>{_LIVE_JS_FALLBACK}</script>"
        if live.get("in_progress"):
            body_attrs = (
                f' data-run-id="{esc(live.get("run_id", ""))}" data-polling="1"'
            )
            script += f"<script>{_LIVE_JS_POLL}</script>"

    label = next((l for k, l, _ in RUN_SCREENS if k == screen), "Overview")
    title = f"{goal} — {label} — ClickThrough"
    return _finish(
        _shell(
            title,
            head,
            body,
            active="/",
            script=script,
            body_attrs=body_attrs,
        )
    )


def _empty_screen(screen: str) -> str:
    """A screen whose section produced nothing, said rather than left blank.

    Each screen owns exactly one thing, and that thing can be absent: a batch
    with no source review has no findings, an app with one run has no lanes to
    plot. A blank page under a tab reads as a failure to load, so the screen
    states which of its inputs is missing and what produces it.
    """
    reason = {
        "findings": (
            "No source review has been run for this batch, so there are no "
            "findings to rank. §4.1: the review is the other half of the "
            "folder's job, and it runs strictly downstream of this trace."
        ),
        "swimlane": (
            "There is nothing to plot. The recurrence view needs runs to "
            "compare, and this batch has fewer than the view needs — or the "
            "traces it does have record no screens."
        ),
        "playback": (
            "This batch recorded no steps, so there is nothing to play back."
        ),
        "routes": (
            "There is no route to compare. A necessary path is derived from a "
            "model of the application, and a folder-and-goal run has none."
        ),
        "overview": (
            "Nothing was measured for this batch. Every run in it is either "
            "still being written or recorded nothing that can be ranked."
        ),
    }.get(screen, "Nothing to show on this screen for this batch.")
    return f'<section class="screen-empty"><p class="empty">{esc(reason)}</p></section>'


def _job_banner(job: dict[str, Any] | None) -> str:
    """The launcher's own state, said plainly. §2.1.

    A run started from the form is not in the store yet when the page is first
    fetched, so the page has to be able to say "starting", "running" and "could
    not start" without a trace to read.
    """
    if not job:
        return ""
    state = job.get("state")
    # The folder and the failure are quoted back, so each carries the marker
    # that keeps our own copy — and only our own copy — under the §8.1 guard.
    def quoted(value: Any) -> str:
        return f"<span data-quoted>{esc(value)}</span>"

    if state == "starting":
        return _notice_html(
            {
                "kind": "info",
                "title": "Starting.",
                "body_html": f'Launching your application from {quoted(job.get("folder", ""))}. '
                "The first step appears below as soon as an agent takes one.",
            }
        )
    if state == "running":
        detail = job.get("detail") or "the application is up"
        return _notice_html(
            {
                "kind": "info",
                "title": "Running.",
                "body_html": f"{esc(detail)}. Steps are written to the trace store as "
                "they happen; the panel below follows the newest one.",
            }
        )
    if state == "failed":
        return _notice_html(
            {
                "kind": "warning",
                "title": "This run did not start.",
                "body_html": quoted(job.get("error") or "the reason was not recorded"),
            }
        )
    return ""


def _no_trace_notice(job: dict[str, Any] | None) -> str:
    """Said only when there is genuinely nothing to show, and why."""
    if job is not None and job.get("active"):
        return (
            '<p class="empty">No trace yet. This run is still starting, so nothing '
            "has been written to the store. Reload in a moment, or open the live "
            "view to follow it.</p>"
        )
    return (
        '<p class="empty">No trace was written. Nothing was measured for this run, '
        "so there is nothing to review — the reason is above rather than an empty "
        "report pretending otherwise.</p>"
    )


def _live_section(live: dict[str, Any] | None, job: dict[str, Any] | None) -> str:
    if live is None:
        if job is not None and job.get("active"):
            return (
                '<section id="live"><h2>Live</h2>'
                '<p class="empty">Waiting for the first step. Nothing has been '
                "written to the trace store for this run yet.</p></section>"
            )
        return ""
    step = live.get("step")
    in_progress = bool(live.get("in_progress"))
    poll_note = (
        "Refreshing every 1.5s; the poll stops when the run finishes."
        if in_progress
        else "This run has finished; it is not being polled."
    )
    return (
        '<section id="live"><h2>Live <span class="hint">The newest step of '
        f'<span class="mono">{esc(live.get("run_id", ""))}</span>, read from the '
        "trace store as it is written.</span></h2>"
        f'<p class="live-status" id="live-status">{esc(_live_status_text(live))}</p>'
        + _live_screen_html(step)
        + _live_meta_html(step, in_progress)
        + _live_report_html(live.get("report_url"), in_progress)
        + f'<p class="hint" id="live-poll-note">{esc(poll_note)}</p>'
        "</section>"
    )


# --------------------------------------------------------------------------
# Live view of a run in progress (§2.4, §8)
# --------------------------------------------------------------------------


def render_watch(payload: dict[str, Any]) -> str:
    """Runs being written now, and the runs that finished last. §2.4."""
    in_progress = payload.get("in_progress") or []
    recent = payload.get("recent") or []

    if in_progress:
        rows = "".join(_watch_row(e) for e in in_progress)
        live = (
            '<section id="in-progress"><h2>In progress '
            f'<span class="hint">{len(in_progress)} writing to the trace store</span></h2>'
            f'<ul class="watch-list">{rows}</ul>'
            '<p class="hint">This page reloads while a run is being written and stops '
            "when none is.</p></section>"
        )
    else:
        live = (
            '<section id="in-progress"><h2>In progress</h2>'
            '<p class="empty">No run is being written right now. A run appears here once '
            "it has written its first step and before it writes its run.json.</p></section>"
        )

    if recent:
        rows = "".join(_recent_row(e) for e in recent)
        finished = (
            '<section id="recent"><h2>Recently finished</h2>'
            f'<ul class="watch-list">{rows}</ul></section>'
        )
    else:
        finished = (
            '<section id="recent"><h2>Recently finished</h2>'
            '<p class="empty">No finished runs in the store.</p></section>'
        )

    # A full reload is enough here and needs no state: when the last run
    # finishes, the reloaded page has nothing in progress and carries no script,
    # so the refreshing stops on its own.
    refresh = (
        "<script>setTimeout(function () { location.reload(); }, 2000);</script>"
        if in_progress
        else ""
    )

    head = _page_head(
        "Live runs",
        "Watching the trace store as it is written",
        crumbs=[("Projects", "/")],
        note="<strong>What this shows.</strong> The newest screen a model was given, "
        "read from the trace store as the run writes it. It describes what a model "
        "did, never a person; a run with no screenshots shows its rendered text "
        "instead, labelled as text.",
    )
    body = "<main>" + live + finished + "</main>"
    return _finish(
        _shell("Watch — ClickThrough", head, body, active="/watch", script=refresh)
    )


def render_live(payload: dict[str, Any]) -> str:
    """One run's newest step, refreshed while the run is being written. §2.4.

    The dedicated live page, for a run whose batch page a reader is not on. A
    batch's own page embeds the same panel (:func:`_live_section`), so the two
    cannot drift.
    """
    run_id = str(payload.get("run_id") or "")
    in_progress = bool(payload.get("in_progress"))

    script = f"<script>{_LIVE_JS_FALLBACK}</script>"
    if in_progress:
        script += f"<script>{_LIVE_JS_POLL}</script>"
    body_attrs = (
        f' data-run-id="{esc(run_id)}" data-polling="{"1" if in_progress else "0"}"'
    )

    head = _page_head(
        "Live run",
        f"run {run_id}",
        crumbs=[("Projects", "/"), ("Live runs", "/watch")],
        note="<strong>What this shows.</strong> The newest screen the model was "
        "given, read from the trace store as the run writes it. It describes what a "
        "model did, never a person.",
    )
    body = "<main>" + _live_section(payload, None) + "</main>"
    return _finish(
        _shell(
            f"Live — {run_id}",
            head,
            body,
            active="/watch",
            script=script,
            body_attrs=body_attrs,
        )
    )


def _watch_row(entry: dict[str, Any]) -> str:
    run_id = str(entry.get("run_id") or "")
    action = entry.get("action")
    action_src = entry.get("action_source")
    if action and action_src == "probe":
        action_txt = f"{action} (probe's account)"
    elif action:
        action_txt = str(action)
    else:
        action_txt = "action not recorded yet"
    age = entry.get("age_seconds")
    age_txt = f"{age}s ago" if isinstance(age, int) else "just now"
    return (
        '<li class="watch-row">'
        f'<a class="scenario-link" href="{esc(entry.get("url", ""))}">{esc(run_id)}</a>'
        '<span class="watch-live" aria-hidden="true"></span>'
        f'<span class="watch-meta">newest step {esc(str(entry.get("newest_step")))} · '
        f'{esc(str(entry.get("steps")))} written</span>'
        f'<span class="watch-meta">{esc(action_txt)}</span>'
        f'<span class="watch-meta">last step {esc(age_txt)}</span>'
        "</li>"
    )


def _recent_row(entry: dict[str, Any]) -> str:
    run_id = str(entry.get("run_id") or "")
    links = f'<a href="{esc(entry.get("url", ""))}">live view</a>'
    if entry.get("report_url"):
        links += f' · <a href="{esc(entry["report_url"])}">report</a>'
    return (
        '<li class="watch-row">'
        f'<a class="scenario-link" href="{esc(entry.get("url", ""))}">{esc(run_id)}</a>'
        f'<span class="watch-meta">{esc(str(entry.get("outcome") or ""))}</span>'
        f'<span class="watch-meta">{esc(str(entry.get("steps")))} steps</span>'
        f'<span class="scenario-links">{links}</span>'
        "</li>"
    )


def _live_status_text(payload: dict[str, Any]) -> str:
    if not payload.get("in_progress"):
        return f"Run finished · outcome: {payload.get('outcome') or 'unknown'}"
    step = payload.get("step")
    if not step:
        return "Run in progress · no step written yet"
    return (
        f"Run in progress · step {step.get('index')} · "
        f"{payload.get('steps', 0)} written so far"
    )


def _live_screen_html(step: dict[str, Any] | None) -> str:
    """The newest step's screen, and nothing pretending to be it. §8.3.

    Pixels when the substrate produced them; otherwise the rendered text,
    labelled as text; otherwise an explicit statement of what is missing. A
    blank frame is never shown in place of a screen the trace does not hold.

    The rendered text is fetched from the store in the browser rather than
    inlined, so the copy guard that scans this document never reads application
    content as if it were ours (§8.1).
    """
    has_shot = bool(step and step.get("screenshot_ref"))
    # The text is a fallback for a run with no pixels, so it is shown only when
    # there is no screenshot: a box that says "no screenshot captured" beside a
    # screenshot would be the view contradicting itself.
    has_text = bool(step and step.get("screen_text_ref")) and not has_shot
    shot_src = f' src="/artifact?ref={esc(step["screenshot_ref"])}"' if has_shot else ""
    text_ref = esc(step.get("screen_text_ref") or "") if step else ""
    alt = (
        f'The screen the agent was shown at step {step.get("index")}.'
        if step
        else "The screen the agent was shown at the newest step."
    )
    return (
        '<div class="player-wrap" id="live-screen">'
        f'<img class="step-shot" id="live-shot" alt="{esc(alt)}"{shot_src}'
        f'{"" if has_shot else " hidden"}>'
        f'<div class="no-video" id="live-text"{"" if has_text else " hidden"}>'
        "<p class=\"mode\">The screen's rendered text, because no screenshot "
        "was captured.</p>"
        '<p class="empty">This substrate produced no screenshot for this run. What is '
        "shown below is the screen text the agent was given, read from the trace store — "
        "it is not a picture, and it is labelled as what it is.</p>"
        f'<pre class="screen-text" id="live-screen-text" data-ref="{text_ref}"></pre>'
        "</div>"
        f'<div class="no-video" id="live-none"{"" if step is None else " hidden"}>'
        '<p class="mode">No step has been recorded yet.</p>'
        '<p class="empty">No step evidence has been written to the trace store for this '
        "run yet.</p></div>"
        f'<div class="no-video" id="live-noevidence"'
        f'{"" if (step is not None and not has_shot and not has_text) else " hidden"}>'
        '<p class="mode">There is no screen evidence for this step.</p>'
        '<p class="empty">The step has been recorded, but the store holds neither a '
        "screenshot nor rendered screen text for it.</p></div>"
        "</div>"
    )


def _live_meta_html(step: dict[str, Any] | None, in_progress: bool) -> str:
    if step is None:
        pairs = [("step", "none yet")]
    else:
        pairs = [
            ("step", str(step.get("index"))),
            ("action", _live_action_text(step, in_progress)),
            ("believed label", step.get("believed_label") or "not available"),
            ("screen", step.get("screen_id") or "not available"),
            ("route", step.get("route") or "not available"),
            ("error", step.get("error") or "none"),
        ]
    cells = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in pairs)
    return f'<dl class="kv" id="live-meta">{cells}</dl>'


def _live_action_text(step: dict[str, Any], in_progress: bool) -> str:
    action = step.get("action")
    if not action:
        if in_progress:
            # The action is written with run.json, which does not exist yet, and
            # a stand-in probe leaves no per-step account. Say so rather than
            # guess one from the screen.
            return "not recorded yet — written with run.json when the run finishes"
        return "not recorded"
    if step.get("action_source") == "probe":
        return f"{action} (the probe's account)"
    return str(action)


def _live_report_html(report_url: str | None, in_progress: bool) -> str:
    if report_url:
        return f'<p class="live-report" id="live-report"><a href="{esc(report_url)}">Open the full report for this run</a>.</p>'
    text = "The full report is available once the run finishes." if in_progress else ""
    return f'<p class="live-report empty" id="live-report">{esc(text)}</p>'


# Always present: a screenshot that fails to load must not sit there as a broken
# icon pretending to be a screen. The store is read while a run writes to it, so
# a ref can name a file that is not readable at the instant it is fetched; the
# view falls back to the rendered text, or says there is none.
_LIVE_JS_FALLBACK = """
// Re-run an entry animation on a node that is already in place. The live view
// changes a screenshot's src rather than replacing the element, so the fade has
// to be restarted by hand — without this, every step after the first snaps in.
function ctRestart(node) {
  if (!node) { return; }
  node.style.animation = "none";
  void node.offsetWidth;
  node.style.animation = "";
}

function ctLoadScreenText(ref) {
  var pre = document.getElementById("live-screen-text");
  if (!pre) { return; }
  if (!ref) { pre.removeAttribute("data-ref"); pre.textContent = ""; return; }
  if (pre.getAttribute("data-ref") === ref) { return; }
  pre.setAttribute("data-ref", ref);
  pre.textContent = "Loading " + ref + " \\u2026";
  fetch("/artifact?ref=" + encodeURIComponent(ref), { cache: "no-store" })
    .then(function (res) {
      if (!res.ok) { throw new Error("HTTP " + res.status); }
      return res.text();
    })
    .then(function (body) {
      if (pre.getAttribute("data-ref") === ref) { pre.textContent = body; ctRestart(pre); }
    })
    .catch(function (err) {
      if (pre.getAttribute("data-ref") === ref) {
        pre.textContent = "Could not load " + ref + " (" + err.message + ").";
      }
    });
}

(function () {
  var shot = document.getElementById("live-shot");
  var text = document.getElementById("live-text");
  var noevidence = document.getElementById("live-noevidence");
  var pre = document.getElementById("live-screen-text");
  if (pre) { ctLoadScreenText(pre.getAttribute("data-ref")); }
  if (!shot) { return; }
  shot.addEventListener("error", function () {
    shot.hidden = true;
    if (text && pre) { text.hidden = false; }
    else if (noevidence) { noevidence.hidden = false; }
  });
})();
"""

# Present only while a run is in progress: the poll stops for good on the first
# payload that reports the run finished.
_LIVE_JS_POLL = """
(function () {
  var body = document.body;
  var runId = body.getAttribute("data-run-id") || "";
  if (!runId || body.getAttribute("data-polling") !== "1") { return; }
  var shot = document.getElementById("live-shot");
  var text = document.getElementById("live-text");
  var none = document.getElementById("live-none");
  var noevidence = document.getElementById("live-noevidence");
  var status = document.getElementById("live-status");
  var meta = document.getElementById("live-meta");
  var report = document.getElementById("live-report");
  var note = document.getElementById("live-poll-note");
  var lastShot = shot ? shot.getAttribute("src") : null;

  function hide(node) { if (node) { node.hidden = true; } }
  function show(node) { if (node) { node.hidden = false; } }

  function setScreen(step) {
    hide(shot); hide(text); hide(none); hide(noevidence);
    if (!step) { show(none); return; }
    if (step.screenshot_ref) {
      var src = "/artifact?ref=" + encodeURIComponent(step.screenshot_ref);
      if (src !== lastShot) { shot.src = src; lastShot = src; ctRestart(shot); }
      shot.alt = "The screen the agent was shown at step " + step.index + ".";
      show(shot);
      return;
    }
    if (step.screen_text_ref) {
      ctLoadScreenText(step.screen_text_ref);
      show(text);
      return;
    }
    show(noevidence);
  }

  function actionText(step, live) {
    if (step.action) {
      return step.action_source === "probe" ? step.action + " (the probe's account)" : step.action;
    }
    return live ? "not recorded yet — written with run.json when the run finishes" : "not recorded";
  }

  function setMeta(step, live) {
    if (!meta) { return; }
    while (meta.firstChild) { meta.removeChild(meta.firstChild); }
    function row(k, v) {
      var dt = document.createElement("dt"); dt.textContent = k;
      var dd = document.createElement("dd"); dd.textContent = v;
      meta.appendChild(dt); meta.appendChild(dd);
    }
    if (!step) { row("step", "none yet"); return; }
    row("step", String(step.index));
    row("action", actionText(step, live));
    row("believed label", step.believed_label || "not available");
    row("screen", step.screen_id || "not available");
    row("route", step.route || "not available");
    row("error", step.error || "none");
  }

  function statusText(p) {
    if (p.finished) {
      return "Run finished · outcome: " + (p.outcome || "unknown") + " · showing its last step";
    }
    if (!p.step) { return "Run in progress · no step written yet"; }
    return "Run in progress · step " + p.step.index + " · " + p.steps + " written so far";
  }

  function setReport(url, live) {
    if (!report) { return; }
    while (report.firstChild) { report.removeChild(report.firstChild); }
    if (url) {
      var a = document.createElement("a");
      a.href = url; a.textContent = "Open the full report for this run";
      report.appendChild(a); report.appendChild(document.createTextNode("."));
      report.className = "live-report";
    } else {
      report.textContent = live ? "The full report is available once the run finishes." : "";
      report.className = "live-report empty";
    }
  }

  function apply(p) {
    setScreen(p.step);
    setMeta(p.step, p.in_progress);
    if (status) { status.textContent = statusText(p); }
    setReport(p.report_url, p.in_progress);
  }

  var timer = setInterval(function () {
    fetch("/watch.json?run=" + encodeURIComponent(runId), { cache: "no-store" })
      .then(function (res) {
        if (!res.ok) { throw new Error("HTTP " + res.status); }
        return res.json();
      })
      .then(function (p) {
        apply(p);
        if (p.finished) {
          clearInterval(timer);
          if (note) { note.textContent = "This run has finished; it is not being polled."; }
        }
      })
      .catch(function () { /* a transient read must not tear the view down */ });
  }, 1500);
})();
"""


# Previews on a list page. One timer and one request per tick for the whole
# page, not one of each per preview: several independent timers drift, stampede
# a local server, and make "everything has finished, stop" a condition per
# preview instead of a single question.
_PREVIEW_JS = """
(function () {
  "use strict";

  var thumbs = document.querySelectorAll("[data-preview-run]");
  if (!thumbs.length) { return; }

  var failures = 0;
  var busy = false;
  var timer = null;

  function pending() {
    var out = [];
    for (var i = 0; i < thumbs.length; i++) {
      if (thumbs[i].getAttribute("data-finished") !== "1") { out.push(thumbs[i]); }
    }
    return out;
  }

  function setShot(el, ref) {
    if (!ref) { return; }
    var img = el.querySelector("img.preview-shot");
    var src = "/artifact?ref=" + encodeURIComponent(ref);
    if (!img || img.getAttribute("src") === src) { return; }
    img.setAttribute("src", src);
    ctRestart(img);
    // If the enlarged view is showing this same run, move it too — otherwise
    // the overlay freezes while the row behind it advances.
    var dlg = document.getElementById("preview-overlay");
    if (dlg && dlg.open && dlg.getAttribute("data-run") === el.getAttribute("data-preview-run")) {
      var big = document.getElementById("preview-overlay-shot");
      if (big) { big.setAttribute("src", src); }
    }
  }

  // A run that has left the in-progress list may have written a last frame on
  // its way out, and the bulk payload carries screenshots only for runs still
  // being written. One request per run, once, lands its true final screen
  // rather than leaving the thumbnail a frame behind forever.
  function finish(el, id) {
    el.setAttribute("data-finished", "1");
    fetch("/watch.json?run=" + encodeURIComponent(id), { cache: "no-store" })
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (payload) {
        var step = payload && payload.step;
        if (step && step.screenshot_ref) { setShot(el, step.screenshot_ref); }
      })
      .catch(function () { /* the last frame we had is the last frame we have */ });
  }

  function tick() {
    // A slow server must not let requests pile up behind each other.
    if (busy) { return; }
    if (!pending().length) { clearInterval(timer); return; }
    busy = true;
    fetch("/watch.json", { cache: "no-store" })
      .then(function (res) {
        if (!res.ok) { throw new Error("HTTP " + res.status); }
        return res.json();
      })
      .then(function (payload) {
        busy = false;
        failures = 0;
        var now = {};
        var list = payload.in_progress || [];
        for (var i = 0; i < list.length; i++) { now[list[i].run_id] = list[i]; }
        var waiting = pending();
        for (var j = 0; j < waiting.length; j++) {
          var id = waiting[j].getAttribute("data-preview-run");
          if (now[id]) { setShot(waiting[j], now[id].screenshot_ref); }
          else { finish(waiting[j], id); }
        }
      })
      .catch(function () {
        busy = false;
        failures += 1;
        // A server that has gone away should stop being asked. The single-run
        // live view polls until the run ends; that is wrong for a page that may
        // be left open, so this one gives up.
        if (failures >= 5) { clearInterval(timer); }
      });
  }

  timer = setInterval(tick, 1500);
  tick();
})();
"""


# The enlarged view. `<dialog>` rather than a positioned div because a
# `.run-row` lifts on hover with a `transform`, and a transform establishes a
# containing block — a fixed overlay inside a row would be positioned and
# clipped against that row. The top layer is immune, and Escape, focus and the
# backdrop come with it rather than being rebuilt by hand.
_OVERLAY_JS = """
(function () {
  "use strict";

  var dlg = document.getElementById("preview-overlay");
  if (!dlg || typeof dlg.showModal !== "function") { return; }

  var shot = document.getElementById("preview-overlay-shot");
  var film = document.getElementById("preview-overlay-film");
  var title = document.getElementById("preview-overlay-title");
  var desc = document.getElementById("preview-overlay-desc");
  var stats = document.getElementById("preview-overlay-stats");
  var chat = document.getElementById("preview-overlay-chat");
  var closer = document.getElementById("preview-overlay-close");
  var loaded = {};

  function clear(node) { while (node && node.firstChild) { node.removeChild(node.firstChild); } }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function stat(name, value) {
    stats.appendChild(el("dt", null, name));
    stats.appendChild(el("dd", null, value || "not recorded"));
  }

  // "0 seconds", not "0s". An abbreviation with no space between the number and
  // the unit is a code, and this is a page read by a person.
  function duration(value) {
    if (value !== 0 && !value) { return ""; }
    return value + (value === 1 ? " second" : " seconds");
  }

  // What the agent did, said as a sentence rather than as an enum. A reader
  // should not have to be told that `click` means somebody clicked.
  var ACTION_WORDS = {
    click: "Clicked",
    hover: "Hovered over",
    drag: "Dragged",
    press: "Pressed a key",
    type: "Typed into the field labelled",
    scroll: "Scrolled the page",
    back: "Went back",
    done: "Declared the goal accomplished",
    abandon: "Gave up"
  };

  function actionPhrase(step) {
    if (step.action === "scroll" || step.action === "back" || step.action === "done" || step.action === "abandon") {
      return ACTION_WORDS[step.action];
    }
    var verb = ACTION_WORDS[step.action] || "Acted";
    if (step.action === "click" && step.clicks === 2) { verb = "Double-clicked"; }
    else if (step.action === "click" && step.button === "right") { verb = "Right-clicked"; }
    if (step.action === "press" && step.keys) { return "Pressed “" + step.keys + "”"; }
    if (step.believed_label) { return verb + " “" + step.believed_label + "”"; }
    return verb + " at the recorded coordinates.";
  }

  // One step of the agent's own account: what it saw, what it did, and the
  // sentence it gave for why. The reasoning is the part §3 is actually about —
  // it was recorded per step from the first real run and shown nowhere.
  function chatStep(step) {
    var li = el("li", "chat-step");
    var head = el("p", "chat-head");
    head.appendChild(el("span", "chat-n", "Step " + step.index));
    head.appendChild(el("span", "chat-act", actionPhrase(step)));
    if (step.screen_title) {
      head.appendChild(el("span", "chat-screen", "on “" + step.screen_title + "”"));
    }
    li.appendChild(head);
    li.appendChild(
      el(
        "p",
        step.reasoning ? "chat-said" : "chat-said chat-none",
        step.reasoning || "No account: this probe did not report one."
      )
    );
    // A run is a sequence of actions, and a still of the last one cannot show
    // an action. Where the substrate recorded the screen, the step seeks the
    // recording instead of replacing a frame.
    var at = step.video_offset;
    var seekable = film && film.getAttribute("src") && typeof at === "number";
    if (seekable) {
      li.classList.add("chat-seek");
      li.addEventListener("click", function () {
        film.currentTime = at;
        film.play();
      });
    } else if (step.screenshot_png) {
      li.addEventListener("click", function () {
        shot.setAttribute("src", "/artifact?ref=" + encodeURIComponent(step.screenshot_png));
      });
    }
    return li;
  }

  function render(blob) {
    var scenario = blob.scenario || {};
    var run = (blob.runs || [])[0] || {};
    if (title) { title.textContent = scenario.goal || scenario.id || ""; }
    if (desc) { desc.textContent = scenario.success_condition || ""; }
    // The recording takes the place of the still rather than sitting beside it.
    // Both are the same run at the same moment, and showing one above the other
    // invites the reader to work out which is the truth.
    if (film) {
      if (run.video_ref) {
        if (film.getAttribute("src") !== "/artifact?ref=" + encodeURIComponent(run.video_ref)) {
          film.setAttribute("src", "/artifact?ref=" + encodeURIComponent(run.video_ref));
        }
        film.hidden = false;
        if (shot) { shot.hidden = true; }
      } else {
        film.removeAttribute("src");
        film.hidden = true;
        if (shot) { shot.hidden = false; }
      }
    }
    if (stats) {
      clear(stats);
      stat("Outcome", run.outcome_label || run.outcome);
      stat("Steps taken", run.steps === 0 || run.steps ? String(run.steps) : "");
      stat("Time taken", duration(run.wall_clock));
      // The probe's identity is a fixed string; the model is the thing that
      // actually reasoned, and §7 makes the difference load-bearing.
      stat("Probe", run.agent_model || scenario.agent_model);
      stat("Model", scenario.agent_version);
      stat("Substrate", scenario.substrate);
    }
    if (chat) {
      clear(chat);
      var trace = run.trace || [];
      for (var i = 0; i < trace.length; i++) {
        chat.appendChild(chatStep(trace[i]));
      }
      if (!trace.length) {
        chat.appendChild(el("li", "chat-step chat-none", "No steps were recorded for this run."));
      }
    }
  }

  function load(scenarioId) {
    if (!scenarioId) { return; }
    if (loaded[scenarioId]) { render(loaded[scenarioId]); return; }
    fetch("/data.json?scenario=" + encodeURIComponent(scenarioId), { cache: "no-store" })
      .then(function (res) {
        if (!res.ok) { throw new Error("HTTP " + res.status); }
        return res.json();
      })
      .then(function (blob) { loaded[scenarioId] = blob; render(blob); })
      .catch(function () {
        if (desc) { desc.textContent = "Could not load this run's detail."; }
        if (chat) { clear(chat); }
      });
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest ? event.target.closest(".preview-open") : null;
    if (!button) { return; }
    event.preventDefault();
    var thumb = button.querySelector("img.preview-shot");
    // The thumbnail and the enlarged view are the same URL at two sizes, so
    // this costs no request.
    if (shot && thumb) { shot.setAttribute("src", thumb.getAttribute("src")); }
    if (title) { title.textContent = button.getAttribute("aria-label") || ""; }
    if (chat) { clear(chat); }
    dlg.setAttribute("data-run", button.getAttribute("data-preview-run") || "");
    dlg.setAttribute("data-scenario", button.getAttribute("data-preview-scenario") || "");
    load(button.getAttribute("data-preview-scenario") || "");
    dlg.showModal();
  });

  // The whole point of the write-up is to be pasted into a coding session, so
  // the button fetches it and puts it on the clipboard in one press.
  function legacyCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    document.body.appendChild(area);
    area.focus();
    area.select();
    var done = false;
    try { done = document.execCommand("copy"); } catch (err) { done = false; }
    document.body.removeChild(area);
    return done ? Promise.resolve() : Promise.reject(new Error("the clipboard refused"));
  }

  // The modern clipboard is tried first and the old command is the fallback —
  // including when the modern one *rejects*, which it does whenever the page is
  // not focused. Falling back only when the API is absent left the button
  // saying "could not copy" in exactly the case the fallback exists for.
  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () {
        return legacyCopy(text);
      });
    }
    return legacyCopy(text);
  }

  function wireCopy(id, agent) {
    var button = document.getElementById(id);
    if (!button) { return; }
    var resting = button.textContent;
    button.addEventListener("click", function () {
      var scenario = dlg.getAttribute("data-scenario") || "";
      if (!scenario) { return; }
      button.disabled = true;
      button.textContent = "Copying…";
      fetch(
        "/analysis.md?run=" + encodeURIComponent(scenario) + "&agent=" + agent,
        { cache: "no-store" }
      )
        .then(function (res) {
          if (!res.ok) { throw new Error("HTTP " + res.status); }
          return res.text();
        })
        .then(copyText)
        .then(function () { button.textContent = "Copied"; })
        .catch(function () { button.textContent = "Could not copy"; })
        .then(function () {
          setTimeout(function () {
            button.disabled = false;
            button.textContent = resting;
          }, 1800);
        });
    });
  }

  wireCopy("preview-copy-claude", "claude");
  wireCopy("preview-copy-codex", "codex");

  // Leaving takes an animation, so `close()` cannot be the first thing that
  // happens — a dialog that closes immediately has nothing left to animate.
  // The class starts the exit and the dialog closes when it ends; the timer is
  // the fallback for a browser that fires no animation event, which is what a
  // zeroed duration under reduced motion can look like.
  function dismiss() {
    if (dlg.classList.contains("is-closing")) { return; }
    dlg.classList.add("is-closing");
    var done = false;
    function finish() {
      if (done) { return; }
      done = true;
      dlg.classList.remove("is-closing");
      dlg.close();
    }
    dlg.addEventListener("animationend", finish, { once: true });
    setTimeout(finish, 700);
  }

  if (closer) { closer.addEventListener("click", dismiss); }
  // The dialog itself only receives the click when the press landed outside
  // its content, which is what makes this the backdrop and not the frame.
  dlg.addEventListener("click", function (event) { if (event.target === dlg) { dismiss(); } });
  dlg.addEventListener("close", function () { dlg.removeAttribute("data-run"); });
})();
"""


def _json_script(blob: dict[str, Any]) -> str:
    """Embed the blob as JSON, with `<`, `>` and `&` escaped so no payload can
    close the script element or inject markup."""
    payload = json.dumps(blob, ensure_ascii=True, separators=(",", ":"), default=str)
    payload = (
        payload.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return f'<script type="application/json" id="report-data">{payload}</script>'


def _assert_no_forbidden_words(document: str) -> None:
    """§1.2 / §8.1, checked on the rendered document rather than assumed.

    The blob carries customer-authored goal text and reproduced error messages,
    which are exempt here for the same reason ``report.data`` exempts them: they
    are not our copy, and rewriting a customer's words is not our business. This
    guard exists for the copy this module authors — labels, headers, legends,
    tooltips and script strings.

    Stylesheets are exempt for a different reason: a CSS property name is not
    copy, and ``user-select`` contains a forbidden word without saying anything
    about anybody. Stripping the block wholesale would open a hole, so the
    ``content:`` declarations inside it — the only way a stylesheet can put
    words on a screen — are scanned in its place.

    Text quoted back from the store is exempt the same way, and for the same
    reason: an application folder displayed on this machine reads
    ``C:\\Users\\…``, and a goal is the person's own sentence. Neither is a
    claim about people, and the guard is not the place to rewrite either. A
    handler marks such text with ``data-quoted`` on the element around it; the
    escaped text inside carries no markup of its own, so the region is exact.
    """
    import re

    authored = re.sub(r'<script type="application/json".*?</script>', " ", document, flags=re.S)
    styles = re.findall(r"<style[^>]*>(.*?)</style>", authored, flags=re.S)
    authored = re.sub(r"<style[^>]*>.*?</style>", " ", authored, flags=re.S)
    authored = re.sub(
        r"<([a-z]+)[^>]*\sdata-quoted[^>]*>[^<]*</\1>", " ", authored, flags=re.S
    )
    authored = re.sub(r"<[a-z]+[^>]*\sdata-quoted[^>]*>", " ", authored)
    # `content:"…"` renders words on the screen, so it is copy like any other
    # and stays in scope while the rest of the stylesheet drops out.
    rendered_by_css = re.findall(r"content\s*:\s*(['\"])(.*?)\1", "\n".join(styles), flags=re.S)
    authored += " " + " ".join(text for _, text in rendered_by_css)
    lowered = authored.lower()
    for word in FORBIDDEN_UI_WORDS:
        if re.search(rf"(?<![a-z0-9]){word}(?![a-z0-9])", lowered):
            raise AssertionError(
                f"report UI copy contains {word!r}. Cohort statistics describe agents, "
                "never people (design §8.1, §1.2)."
            )


# The design system's own token files, in the order `styles.css` declares them.
# Vendored verbatim rather than transcribed from `tokens.json`: the authored
# files are what the system is, a generated copy was 28 properties behind them,
# and refreshing is now a copy rather than a regeneration.
TOKEN_FILES = (
    "fonts.css",
    "colors.css",
    "typography.css",
    "spacing.css",
    "motion.css",
    "semantic.css",
)


def _tokens(*, served: bool) -> str:
    """The BuildNexus design tokens, inlined.

    Vendored rather than linked: the report is one self-contained file with no
    external assets and no network, which a stylesheet link would break.

    ``served`` decides what happens to the typefaces, and the two documents
    genuinely differ here rather than cosmetically:

    - **Served** (`_shell`) keeps the `@font-face` rules, because `/fonts/`
      serves those files — see `report/server.py:_font`. The system writes its
      URLs relative (`url("../fonts/…")`), which resolves from `/` and from
      nowhere else, so they are made absolute on the way in. A page at
      `/settings/model` would otherwise ask for `/settings/fonts/…` and get a
      404, and the interface would silently fall back — which is precisely how a
      design system stops being one without anybody noticing.
    - **The artifact** (`render_report`) drops them. A rule fetching `/fonts/` is
      an external asset, and a file opened from disk would request a path that
      is not there. `--font-sans` already names the system stack to fall back on.
    """
    root = Path(__file__).resolve().parent / "design" / "tokens"
    parts = []
    for name in TOKEN_FILES:
        try:
            parts.append((root / name).read_text(encoding="utf-8"))
        except OSError:
            # A report with no design system is worse-looking and still correct.
            # Failing to render because a stylesheet is missing would be worse.
            continue
    css = "\n".join(parts)
    if served:
        return re.sub(r'url\("\.\./fonts/', 'url("/fonts/', css)
    return re.sub(r"@font-face\s*\{[^}]*\}", "", css)


_SERVED_TOKENS = _tokens(served=True)
# One document, no external assets: the typefaces come out.
_TOKENS = _tokens(served=False)


# The report's own names, pointed at the design system's values. Written this
# way rather than by rewriting every rule: the palette becomes the system's in
# one place, and the next person can see exactly which token each name came from.
_CSS = """
:root{
  --accent:var(--background-brand);
  --accent-ink:var(--background-brand);
  --accent-soft:var(--highlight);
  --ink:var(--text-primary);
  --ink-2:var(--text-secondary);
  --muted:var(--text-helper);
  --faint:var(--text-placeholder);
  --line:var(--border-subtle-00);
  --panel:var(--layer-01);
  /* Status is the system's status. These were aliased to `--text-primary`, so a
     failure and a success were the same colour and the only thing telling them
     apart was the word; the design system has support colours and a rule that a
     status colour never appears without a word, which every status here already
     carries. */
  --warn:var(--support-warning);
  --warn-bg:var(--layer-01);
  --warn-line:var(--support-warning);
  --ok:var(--support-success);
  --ok-bg:var(--layer-01);
  --bad:var(--support-error);
  --space-3:var(--spacing-03);
  --space-5:var(--spacing-05);
  --space-6:var(--spacing-06);
  --space-7:var(--spacing-07);
  --page-width:1060px;
  /* Composed from the system's own durations and easings, which live in
     `tokens/motion.css` and are no longer re-declared here. The productive set
     is what `motion.md` prescribes for product UI; the expressive curves are
     for marketing and onboarding, and nothing in this report is either. */
  --motion-transition-hover:var(--motion-duration-fast-01) var(--motion-easing-productive-standard);
  --motion-transition-press:var(--motion-duration-fast-02) var(--motion-easing-productive-standard);
  --motion-transition-enter:var(--motion-duration-moderate-02) var(--motion-easing-productive-entrance);
  --motion-transition-exit:var(--motion-duration-moderate-02) var(--motion-easing-productive-exit);
}
*{box-sizing:border-box}
/* The live view toggles `hidden` on the screenshot and text panels. An author
   rule like `.step-shot{display:block}` outranks the UA `[hidden]` rule, which
   left a hidden image showing its alt text as a broken placeholder. */
[hidden]{display:none !important}
html{-webkit-text-size-adjust:100%}
body{
  margin:0;
  font:var(--text-body-01);
  color:var(--text-primary);
  background:var(--background);
  /* An application, not a document: dragging across a dashboard should not
     trail a highlight through every label. */
  -webkit-user-select:none;
  user-select:none;
}
/* Everything that exists to be *taken somewhere* stays selectable: a code
   reference a reviewer wants to open, the screen text a finding quotes, a run
   id, a field. Making those uncopyable would make the report harder to act on,
   which is the opposite of the point. */
pre,code,kbd,.mono,.screen-text,
input,textarea,select,button,
[data-selectable]{
  -webkit-user-select:text;
  user-select:text;
}
code,kbd,pre,.mono{font-family:var(--font-mono)}
main{max-width:var(--page-width);margin:0 auto;padding:0 24px 96px}
h1{font-size:26px;margin:0 0 4px;letter-spacing:-0.01em}
h2{font-size:18px;margin:40px 0 14px;padding-bottom:8px;border-bottom:1px solid var(--line)}
h3{font-size:15px;margin:0 0 8px}
h4{font-size:13px;margin:0 0 6px;text-transform:uppercase;letter-spacing:0.04em;color:var(--ink-2)}
.hint{font-weight:400;font-size:12px;color:var(--muted);text-transform:none;letter-spacing:0}
.empty{color:var(--text-secondary);font-size:14px;font-style:normal;padding:var(--spacing-05) 0;max-width:60ch}
.num{font-variant-numeric:tabular-nums}
.page-head{max-width:var(--page-width);margin:0 auto;padding:32px 24px 8px}
.subtitle{color:var(--muted);font-size:13px;margin:0 0 12px}
.goal,.success{margin:0 0 6px;font-size:14px}
.meta-k{display:inline-block;min-width:0;margin-right:6px;font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:var(--faint)}
/* Banner (BuildNexus §Feedback): reports important information about the page.
   Variant ‘info’ — this states what the figures are, not that anything is wrong. */
.caveat{
  margin:var(--spacing-05) 0 0;padding:var(--spacing-05);
  border:1px solid var(--border-subtle-00);border-left:4px solid var(--support-info);
  background:var(--layer-01);color:var(--text-primary);
  border-radius:var(--border-radius-medium);font:var(--text-body-01);
}
.caveat strong{color:var(--text-primary)}
/* Banner, variant ‘warning’. The token notes say a warning must pair its colour
   with a word, never stand alone on hue — hence the strong kicker in the markup. */
.drift-note{
  margin:var(--spacing-05) 0 0;padding:var(--spacing-05);
  border:1px solid var(--border-subtle-00);border-left:4px solid var(--support-warning);
  background:var(--layer-01);color:var(--text-primary);
  border-radius:var(--border-radius-medium);font:var(--text-body-01);
}
.drift-note strong{color:var(--text-primary)}
.drift-note ul{margin:6px 0 0 18px;padding:0}
/* B. module strip */
.module-strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(232px,1fr));gap:12px}
.module{border:1px solid var(--line);border-radius:var(--border-radius-medium);padding:var(--spacing-05);background:var(--layer-01);min-width:0}
.module-value{font-size:32px;font-weight:600;letter-spacing:-0.02em;font-variant-numeric:tabular-nums}
.module-label{font-size:13px;color:var(--muted);margin-top:2px}
.module-delta{font-size:12px;color:var(--muted);margin-top:6px;font-variant-numeric:tabular-nums}
.module-delta .arrow{margin-right:3px}
.module-delta .delta-val{color:var(--ink-2);font-weight:600;margin-right:4px}
.module-delta.empty{font-style:italic;color:var(--faint)}
.spark{display:block;margin:8px 0 6px}
.module-denom{font-size:12px;color:var(--ink-2);font-variant-numeric:tabular-nums}
.tag{display:inline-block;margin-top:6px;font-size:11px;letter-spacing:0.03em;text-transform:uppercase;color:var(--accent-ink);background:var(--accent-soft);border-radius:3px;padding:1px 6px}
.tag-deterministic{color:var(--text-secondary);background:var(--layer-accent-01)}
.tag-reviewer{color:var(--accent-ink);background:var(--accent-soft)}
.tag-judge{color:var(--text-primary);background:var(--layer-accent-01)}
.module-also{font-size:12px;color:var(--muted);margin-top:6px}
.module-desc{font-size:12px;color:var(--muted);margin:6px 0 0}
.per-screen{width:100%;border-collapse:collapse;margin-top:10px;font-size:12px}
.per-screen caption{caption-side:top;text-align:left;font-size:12px;color:var(--muted);padding-bottom:4px}
.per-screen th,.per-screen td{border-top:1px solid var(--line);padding:4px 6px;text-align:left}
.per-screen th{color:var(--muted);font-weight:500}
.per-screen td.num,.per-screen th:nth-child(n+2){text-align:right}
.attack-scope{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:4px 16px;margin:12px 0 18px;font-size:12px}
.attack-scope dt{color:var(--muted)}
.attack-scope dd{margin:0}
.attack-leads{margin:8px 0 0;padding-left:18px;font-size:12px}
/* C. findings */
.finding{border:1px solid var(--line);border-radius:var(--border-radius-medium);padding:var(--spacing-05);margin-bottom:var(--spacing-04);background:var(--layer-01)}
.finding[data-status="confirmed"]{border-left:4px solid var(--ok)}
.finding[data-status="dismissed"]{border-left:4px solid var(--muted)}
.finding-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px;font-size:13px}
.rank{color:var(--faint);font-variant-numeric:tabular-nums}
.sev{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
.sev-label{text-transform:uppercase;font-size:11px;letter-spacing:0.05em;color:var(--accent-ink);background:var(--accent-soft);border-radius:3px;padding:1px 6px}
.kind-l{font-weight:600;color:var(--ink-2)}
.screen-l{color:var(--muted)}
.recurrence{margin-left:auto;color:var(--ink-2);font-variant-numeric:tabular-nums}
/* The tag that marks a structural finding. Scoped, because a bare `.structural`
   is also a modifier on `.swim-ep` and `.swatch`, and it was dressing all three:
   the episode bars carried a dashed border and the legend's key was 18px wide
   instead of 14. Every one of those carries its own modifier rule. */
.finding-head>.structural{font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:var(--text-primary);background:var(--layer-accent-01);border:1px dashed var(--border-strong-01);border-radius:var(--border-radius-small);padding:1px var(--spacing-03)}
.finding-summary{margin:10px 0 0;font-size:15px}
.breakdown{margin:12px 0 0;border:1px solid var(--line);border-radius:6px;padding:10px 12px;background:var(--panel)}
.breakdown ul{list-style:none;margin:0;padding:0;columns:2;column-gap:24px}
.breakdown li{display:flex;justify-content:space-between;font-size:12px;border-bottom:1px dotted var(--line);padding:2px 0;break-inside:avoid}
.breakdown .bk{color:var(--muted)}
.breakdown .bv{font-variant-numeric:tabular-nums;color:var(--ink-2)}
.finding-meta{margin:12px 0 0;font-size:12px;color:var(--muted);display:flex;flex-wrap:wrap;gap:12px}
.finding-meta code{background:var(--panel);border:1px solid var(--line);border-radius:3px;padding:1px 5px;color:var(--ink-2)}
.conf{display:inline-block;margin-left:5px;padding:0 5px;border-radius:3px;background:var(--accent-soft);color:var(--accent-ink);font-size:11px;font-variant-numeric:tabular-nums}
.evidence{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:14px}
@media(max-width:760px){.evidence{grid-template-columns:1fr}.breakdown ul{columns:1}}
.kind-block{border-top:1px solid var(--line);padding-top:10px}
.notes{list-style:none;margin:0;padding:0}
.marker-note{position:relative;padding:5px 0 5px 20px;border-bottom:1px solid var(--line);font-size:13px}
.marker-note:last-child{border-bottom:0}
.marker-note .swatch{position:absolute;left:2px;top:10px;width:9px;height:9px;border-radius:50%}
.marker-note.observed .swatch{background:var(--ink-2);border:1px solid var(--ink-2)}
.marker-note.inferred .swatch{background:var(--background);border:2px dashed var(--border-interactive)}
.marker-note .k{font-weight:600;color:var(--ink-2)}
.marker-note.inferred .k{color:var(--accent-ink)}
.marker-note.weak{opacity:.5}
.marker-note .d{display:block;color:var(--ink-2)}
.marker-note .v{font-weight:600;color:var(--accent-ink)}
.marker-note .sub{display:block;font-size:11px;color:var(--muted)}
.marker-note .sub.data{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;word-break:break-word}
.marker-note .reasoning{font-style:italic}
.finding-actions{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-top:14px;border-top:1px solid var(--line);padding-top:12px}
/* A control has to look like one. `.btn` carried a border and a background but
   no reaction to the pointer, so "Copy for Claude" and "Cancel" read as static
   chips until they were clicked. Hover and active states are what make a
   rectangle a button; the motion token keeps the change from being a flicker. */
.btn{
  font:inherit;font-size:13px;padding:5px var(--spacing-05);
  border-radius:var(--border-radius-medium);border:1px solid var(--border-subtle-01);
  background:var(--layer-01);color:var(--text-primary);cursor:pointer;
  transition:background var(--motion-transition-hover),border-color var(--motion-transition-hover);
}
.btn:hover{background:var(--layer-hover-01);border-color:var(--border-strong-01)}
.btn:active{background:var(--layer-active-01)}
/* A link in the place a button goes — "Cancel", "Open calibration", "Watch the
   live view" — is a button to anybody looking at it, so it is drawn as one. */
a.btn{display:inline-block;text-decoration:none}
a.btn:hover{text-decoration:none}
.btn.confirm{border-color:var(--ok);color:var(--ok)}
.btn.confirm:hover{background:var(--ok-bg)}
.btn.dismiss{border-color:var(--line);color:var(--muted)}
.btn.dismiss:hover{background:var(--background-hover)}
.btn[aria-pressed="true"]{background:var(--accent-soft);border-color:var(--accent)}
.status{font-size:12px;color:var(--muted)}
.status-note{font-size:11px;color:var(--faint);margin-left:auto}
.suppressed{margin-top:18px;border:1px dashed var(--line);border-radius:8px;padding:10px 14px}
.suppressed summary{cursor:pointer;font-size:13px;color:var(--ink-2)}
.suppressed .count{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:0 7px;font-size:11px;margin:0 6px}
.sup-list{list-style:none;margin:10px 0 0;padding:0;font-size:12px}
.sup-list li{padding:5px 0;border-top:1px solid var(--line)}
.sup-id{font-family:ui-monospace,monospace;color:var(--faint)}
.sup-kind{font-weight:600;color:var(--ink-2);margin:0 6px}
.sup-sev{color:var(--muted);margin-right:6px}
.sup-summary{color:var(--ink-2)}
.sup-list .sub{display:block;color:var(--muted)}
/* D. playback */
.playback-bar{display:flex;flex-wrap:wrap;align-items:center;gap:14px;margin-bottom:10px}
.run-picker{font-size:13px;color:var(--muted)}
.run-picker select{font:inherit;font-size:13px;padding:4px var(--spacing-03);border:1px solid var(--border-strong-01);border-radius:var(--border-radius-medium);background:var(--field-02);color:var(--text-primary)}
.kbd-hint{font-size:12px;color:var(--muted)}
kbd{border:1px solid var(--line);border-bottom-width:2px;border-radius:4px;padding:0 5px;font-size:11px;background:var(--panel)}
.legend{list-style:none;margin:0 0 14px;padding:0;display:flex;flex-wrap:wrap;gap:18px;font-size:12px}
.legend li{display:flex;align-items:center;gap:6px;max-width:520px}
.legend-d{color:var(--muted)}
.legend-k{font-weight:600;color:var(--ink-2)}
.swatch{width:10px;height:10px;border-radius:50%;display:inline-block;flex:none}
.swatch.observed,.swatch.fact{background:var(--ink-2)}
.swatch.inferred,.swatch.judgment{background:var(--background);border:2px dashed var(--border-interactive)}
.run-view{border:1px solid var(--line);border-radius:8px;padding:16px}
.run-head{display:flex;flex-wrap:wrap;gap:10px;align-items:baseline;font-size:13px;color:var(--muted)}
.run-head .rid{font-weight:600;color:var(--ink)}
.player-wrap{margin:12px 0}
video.player{width:100%;max-height:420px;background:#000;border-radius:6px;display:block}
.no-video{border:1px dashed var(--line);border-radius:6px;padding:10px 12px;background:var(--panel)}
.no-video .mode{font-size:12px;color:var(--warn);margin:0 0 8px}
.screen-text{margin:0;max-height:280px;overflow:auto;font-size:12px;white-space:pre-wrap;color:var(--ink-2)}
.step-shot{display:block;margin:10px 0 0;max-width:100%;border:1px solid var(--line);border-radius:6px;background:var(--panel)}
.timeline{margin:16px 0 6px}
.tl-track{position:relative;height:30px;border-left:1px solid var(--line);border-right:1px solid var(--line);background:var(--panel);border-radius:4px}
.tl-episodes{position:relative;height:16px;margin-top:4px}
.tl-axis{display:flex;justify-content:space-between;font-size:11px;color:var(--faint);margin-top:2px}
.tl-marker{position:absolute;top:50%;transform:translate(-50%,-50%);width:14px;height:14px;padding:0;border-radius:50%;background:var(--background);border:2px solid var(--icon-secondary);cursor:pointer}
.tl-marker.fact{background:var(--ink-2);border-color:var(--ink-2)}
.tl-marker.judgment{background:var(--background);border:2px dashed var(--border-interactive)}
.tl-marker.weak{opacity:.45;width:11px;height:11px}
.tl-marker[aria-current="true"]{outline:2px solid var(--accent-ink);outline-offset:2px}
.ep-bar{position:absolute;top:0;height:14px;border-radius:3px;cursor:pointer}
.ep-bar.structural{background:var(--accent);opacity:.85}
.ep-bar.idiosyncratic{background:var(--layer-accent-01)}
.ep-bar[aria-current="true"]{outline:2px solid var(--ink)}
.swim-ep{position:absolute;top:0;height:14px;border-radius:3px}
.swim-ep.structural{background:var(--accent);opacity:.85}
.swim-ep.idiosyncratic{background:var(--layer-accent-01)}
.episode-panel,.step-panel{margin-top:14px;border-top:1px solid var(--line);padding-top:12px;font-size:13px}
.kv{display:grid;grid-template-columns:150px 1fr;gap:3px 12px;margin:0}
.kv dt{color:var(--muted);font-size:12px}
.kv dd{margin:0;color:var(--ink-2);font-variant-numeric:tabular-nums;word-break:break-word}
.trace-panel{margin-top:16px;border-top:1px solid var(--line);padding-top:12px}
.trace-list{list-style:none;margin:0;padding:0;max-height:340px;overflow:auto}
.trace-step{display:flex;gap:10px;align-items:baseline;padding:5px 8px;border-bottom:1px solid var(--line);font-size:12px;cursor:pointer}
.trace-step:hover{background:var(--panel)}
.trace-step[aria-current="true"]{background:var(--accent-soft)}
.trace-step .idx{color:var(--faint);font-variant-numeric:tabular-nums;width:32px;flex:none}
.trace-step .act{font-weight:600;color:var(--ink-2);width:72px;flex:none}
.trace-step .tgt{color:var(--muted);flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.trace-step .dots{display:flex;gap:3px;flex:none}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block}
.dot.fact{background:var(--ink-2)}
.dot.judgment{background:var(--background);border:2px dashed var(--border-interactive);width:9px;height:9px}
.dot.weak{opacity:.45}
.dom-delta{font-size:12px;color:var(--muted);font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.infra{margin-top:18px;border:1px dashed var(--warn-line);background:var(--warn-bg);border-radius:8px;padding:12px 14px}
.infra ul{list-style:none;margin:0;padding:0;font-size:12px}
.infra li{padding:3px 0}
.infra .count{border:1px solid var(--warn-line);border-radius:var(--border-radius-small);padding:0 7px;font-size:11px;margin:0 6px;color:var(--warn);background:var(--layer-02)}
/* E. swimlane */
.welcome-intro,.welcome-steps,.welcome-finish{max-width:78ch}
.welcome-intro p,.welcome-finish p{font-size:14px;color:var(--ink-2)}
.welcome-caveat{
  border-left:4px solid var(--support-info);background:var(--layer-01);
  padding:var(--spacing-05);border-radius:var(--border-radius-medium);
  font-size:13px;color:var(--text-primary);
}
.step-list{list-style:none;margin:0;padding:0}
.step{
  display:grid;grid-template-columns:auto 1fr auto;gap:16px;align-items:start;
  padding:16px 0;border-bottom:1px solid var(--line);
}
.step.is-done{opacity:0.72}
.step-mark{
  font-size:11px;text-transform:uppercase;letter-spacing:0.05em;color:var(--muted);
  border:1px solid var(--border-subtle-00);border-radius:var(--border-radius-small);
  padding:2px 8px;white-space:nowrap;
}
.step-done{color:var(--ok);border-color:var(--ok);background:var(--ok-bg)}
.step-body h3{margin:0 0 4px;font-size:15px}
.step-body p{margin:0 0 6px;font-size:13px;color:var(--ink-2);max-width:60ch}
.step-why{font-size:12px;color:var(--muted)}
.step-act{white-space:nowrap}
@media(max-width:700px){.step{grid-template-columns:1fr}}
.welcome-form{margin:0}
.run-actions{max-width:var(--page-width);margin:4px auto 0;padding:0 24px;
  display:flex;flex-wrap:wrap;gap:8px}
.run-tabs{
  max-width:var(--page-width);margin:0 auto;padding:0 24px 12px;display:flex;flex-wrap:wrap;
  gap:var(--spacing-03);border-bottom:1px solid var(--line);
}
.run-tab{
  font-size:13px;color:var(--text-secondary);text-decoration:none;
  padding:6px 12px;border-radius:var(--border-radius-small);
  border:1px solid transparent;
}
.run-tab:hover{background:var(--layer-hover-01);color:var(--text-primary)}
.run-tab.is-current{
  color:var(--accent-ink);background:var(--accent-soft);
  border-color:var(--border-subtle-00);font-weight:600;
}
.screen-empty{max-width:var(--page-width);margin:0 auto;padding:24px}
.where-blurb{font-size:12px;color:var(--muted);margin:0 0 10px;max-width:78ch}
.where h3{font-size:13px;margin:18px 0 2px}
.where-list{margin:0;padding-left:18px;font-size:13px;color:var(--ink-2)}
.where-list li{margin:2px 0}
.where-screen code{font-size:11px;color:var(--muted)}
.where-screen .unranked{
  display:inline-block;margin-left:6px;font-size:11px;color:var(--muted);
  border:1px dashed var(--border-subtle-00);border-radius:3px;padding:0 5px;
}
#where table{margin-top:14px}
.swimlane{border:1px solid var(--line);border-radius:8px;padding:14px 16px}
.lane-axis{display:flex;justify-content:space-between;font-size:11px;color:var(--faint);margin-bottom:6px}
.lane-row{display:grid;grid-template-columns:190px 1fr;gap:12px;align-items:center;padding:4px 0;border-top:1px solid var(--line)}
.lane-label{font-size:12px;min-width:0}
.lane-run{display:block;font-weight:600;color:var(--ink-2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lane-sub{display:block;color:var(--muted);font-size:11px}
.lane-track{position:relative;height:22px;background:var(--panel);border-radius:4px}
/* Scoped to the lane it marks. As a bare `.np` this also matched the legend's
   `swatch np`, and its `position:absolute` won there — the key for the mark
   floated to the top of the page and sat there as a stray black bar. */
.lane-track>.np{position:absolute;top:3px;width:2px;height:16px;background:var(--warn)}
.lane-legend{display:flex;flex-wrap:wrap;gap:16px;font-size:11px;color:var(--muted);margin-top:10px;padding-top:10px;border-top:1px solid var(--line)}
.legend-item{display:flex;align-items:center;gap:6px}
.swatch.structural{background:var(--accent);border-radius:2px;width:14px;height:10px}
.swatch.idiosyncratic{background:var(--layer-accent-01);border-radius:2px;width:14px;height:10px}
.swatch.np{background:var(--warn);width:3px;height:12px;border-radius:0}
.lane-note{font-size:12px;color:var(--muted);margin:10px 0 0}
.visits{margin-top:12px;border-top:1px solid var(--line);padding-top:10px}
.visits ul{list-style:none;margin:0;padding:0;font-size:12px;display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:2px 16px}
.visits li{display:flex;justify-content:space-between;border-bottom:1px dotted var(--line);padding:2px 0}
.visits .num{color:var(--muted)}
/* F. routes */
.routes-grid{display:grid;grid-template-columns:1fr 1fr;gap:20px}
@media(max-width:760px){.routes-grid{grid-template-columns:1fr}}
.chain{list-style:none;margin:0;padding:0}
.chain li{border:1px solid var(--line);border-radius:6px;padding:8px 12px;margin-bottom:6px;background:var(--panel)}
.chain-title{display:block;font-weight:600;color:var(--ink-2)}
.chain-ref{display:block;font-size:11px;color:var(--faint);font-family:ui-monospace,monospace}
.callout{margin:16px 0 0;padding:12px 14px;border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:6px;background:var(--accent-soft);font-size:13px;color:var(--ink-2)}
.callout.diverges{border-left-color:var(--warn);background:var(--warn-bg);color:var(--warn)}
.frictions{margin-top:16px;border:1px solid var(--line);border-radius:6px;padding:12px 14px}
.frictions ul{list-style:none;margin:0;padding:0;font-size:13px}
.frictions li{padding:5px 0;border-top:1px solid var(--line)}
.sf-screen{font-weight:600;color:var(--ink-2);margin-right:8px;font-family:ui-monospace,monospace;font-size:12px}
.sf-desc{color:var(--ink-2)}
/* index */
.scenario-list{list-style:none;margin:0;padding:0}
.scenario{display:grid;grid-template-columns:220px 160px 1fr auto auto;gap:14px;align-items:baseline;padding:10px 0;border-top:1px solid var(--line);font-size:13px}
@media(max-width:820px){.scenario{grid-template-columns:1fr}}
.scenario-link{font-weight:600;color:var(--accent-ink);text-decoration:none}
.scenario-link:hover{text-decoration:underline}
.scenario-app,.scenario-runs{color:var(--muted)}
.scenario-goal{color:var(--ink-2)}
.scenario-links a{color:var(--muted);font-size:12px}
a{color:var(--accent-ink)}
/* Coloured text is not self-evidently a link, and this product has links that
   sit in prose — "Watch the live view", the commands under a notice. The
   underline appears on hover and only there, so a page of text is still a page
   of text; the components that are buttons or tabs opt out by declaring their
   own decoration, and they do. */
a:hover{text-decoration:underline}
/* A disclosure is a control too. The marker is drawn explicitly rather than
   left to the user-agent, because `list-style:none` anywhere above it removes
   the triangle and leaves a line of text that opens when clicked. */
summary{cursor:pointer}
summary::marker{color:var(--accent-ink)}
/* live view */
/* Banner, variant ‘success’: something is happening and it is going well. */
.watch-banner{margin-top:var(--spacing-03);padding:var(--spacing-05);border:1px solid var(--border-subtle-00);border-left:4px solid var(--support-success);border-radius:var(--border-radius-medium);background:var(--layer-01)}
.watch-banner h2{margin:0 0 6px;border:0;padding:0;font-size:15px}
.watch-banner p{margin:0;font-size:14px}
.watch-list{list-style:none;margin:0;padding:0}
.watch-row{display:flex;flex-wrap:wrap;gap:12px;align-items:baseline;padding:9px 0;border-top:1px solid var(--line);font-size:13px}
.watch-meta{color:var(--muted);font-size:12px}
.watch-live{width:8px;height:8px;border-radius:50%;background:var(--support-success);display:inline-block;flex:none}
.live-status{margin:0 0 12px;padding:10px 14px;border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:6px;background:var(--panel);font-size:13px;color:var(--ink-2)}
.live-report{margin:12px 0 0;font-size:13px}
/* app chrome: the same header and nav on every served page */
.app-head{
  display:flex;flex-wrap:wrap;align-items:baseline;gap:20px;
  max-width:var(--page-width);margin:0 auto;padding:18px 24px 14px;
  border-bottom:1px solid var(--line);
}
.brand{font-size:16px;font-weight:600;letter-spacing:-0.01em;color:var(--text-primary);text-decoration:none}
.brand:hover{color:var(--accent-ink)}
.app-nav{display:flex;flex-wrap:wrap;gap:4px;margin-left:auto}
/* The theme control, drawn like the nav links it sits beside rather than like a
   button: it is a small persistent setting, not an action on the page. */
.theme-toggle{
  font:inherit;font-size:13px;color:var(--text-secondary);cursor:pointer;
  background:var(--layer-01);border:1px solid var(--border-subtle-01);
  border-radius:var(--border-radius-medium);padding:5px 12px;
  transition:background var(--motion-transition-hover),color var(--motion-transition-hover);
}
.theme-toggle:hover{background:var(--layer-hover-01);color:var(--text-primary)}
.theme-toggle:active{background:var(--layer-active-01)}
.theme-toggle[aria-pressed="true"]{
  color:var(--accent-ink);background:var(--accent-soft);border-color:var(--border-subtle-00);
}
/* The emailed file has no header, so its control gets a thin bar above the
   report header that otherwise runs the full width. */
.file-bar{display:flex;justify-content:flex-end;padding:12px 24px 0;max-width:var(--page-width);margin:0 auto}
.nav-link{
  font-size:13px;color:var(--ink-2);text-decoration:none;
  padding:5px 10px;border-radius:var(--border-radius-medium);border:1px solid transparent;
}
.nav-link:hover{background:var(--layer-hover-01);color:var(--text-primary)}
.nav-link.is-active{color:var(--accent-ink);background:var(--accent-soft);border-color:var(--border-subtle-00)}
.crumbs{font-size:12px;color:var(--muted);margin:0 0 10px}
/* A crumb a page-head owns is already inside the reading column. A crumb a page
   emits on its own is a direct child of the content wrapper, and without this it
   sits at the window edge while everything below it is inset — which is what the
   run page did. */
.ct-enter>.crumbs{max-width:var(--page-width);margin:0 auto;padding:28px 24px 0}
/* Drawn as a control: it is the only way back to the projects list from a run,
   and "small grey text" is not a thing most people try pressing. */
.crumbs a{
  color:var(--accent-ink);text-decoration:none;display:inline-block;
  padding:3px 10px;border:1px solid var(--border-subtle-00);
  border-radius:var(--border-radius-small);background:var(--layer-01);
  transition:background var(--motion-transition-hover),border-color var(--motion-transition-hover);
}
.crumbs a:hover{background:var(--layer-hover-01);border-color:var(--border-strong-01);text-decoration:none}
.crumbs a:active{background:var(--background-active)}
.crumb-back{color:var(--muted)}
.toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:14px;margin:var(--spacing-05) 0 var(--spacing-05)}
.btn-primary{
  background:var(--accent);border-color:var(--accent);color:var(--text-on-color);font-weight:600;
  text-decoration:none;display:inline-block;
}
.btn-primary:hover{background:var(--button-primary-hover);border-color:var(--button-primary-hover)}
.blankslate{
  border:1px dashed var(--line);border-radius:var(--border-radius-medium);
  padding:var(--spacing-06);background:var(--layer-01);
}
.blankslate h2{margin:0 0 8px;border:0;padding:0;font-size:16px}
/* runs list */
.run-list{list-style:none;margin:0;padding:0}
.run-row{
  display:grid;grid-template-columns:1fr auto;gap:4px 14px;
  padding:12px 0;border-top:1px solid var(--line);font-size:13px;
}
.run-goal{grid-column:1;font-weight:600;color:var(--accent-ink);text-decoration:none;font-size:15px}
.run-goal:hover{text-decoration:underline}
.run-state{grid-column:2;grid-row:1;font-size:11px;text-transform:uppercase;letter-spacing:0.04em;color:var(--muted)}
.run-row[data-state="running"] .run-state{color:var(--text-primary);background:var(--layer-accent-01);border-radius:3px;padding:1px 6px}
.run-row[data-state="failed"] .run-state{color:var(--text-primary);background:var(--warn-bg);border:1px dashed var(--border-strong-01);border-radius:3px;padding:1px 6px}
.run-folder{grid-column:1;font-family:var(--font-mono);font-size:12px;color:var(--ink-2);word-break:break-all}
.run-when{grid-column:2;grid-row:2;font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums;text-align:right}
.run-facts{grid-column:1 / -1;font-size:12px;color:var(--muted)}
/* new-run form */
.run-form{max-width:720px;display:flex;flex-direction:column;gap:var(--spacing-05)}
.field{display:flex;flex-direction:column;gap:4px}
.field-k{font-size:13px;font-weight:600;color:var(--ink-2)}
.field-opt{font-weight:400;text-transform:uppercase;font-size:10px;letter-spacing:0.05em;color:var(--faint)}
.field-h{font-size:12px;color:var(--muted);max-width:64ch}
.field-narrow{max-width:200px}
.field input[type="text"],.field input[type="number"]{
  font:inherit;font-size:14px;padding:7px 10px;border:1px solid var(--border-strong-01);
  border-radius:var(--border-radius-medium);background:var(--field-02);color:var(--text-primary);
}
/* A field reacts to the pointer the way the system's fields do — the fill
   changes rather than the border, because the border is the field's edge and
   moving it reads as a resize. */
.field input[type="text"]:hover,.field input[type="number"]:hover,
.run-picker select:hover{background:var(--field-hover-01)}
.field-check{flex-direction:row;flex-wrap:wrap;align-items:baseline;gap:8px}
.field-check .field-k{margin-left:2px}
.field-check .field-h{flex-basis:100%;margin-left:24px}
.form-actions{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-top:var(--spacing-03)}
/* setup */
.setup-kv{margin-top:var(--spacing-03)}
.ok-line{font-size:13px;color:var(--ink-2);margin:0 0 var(--spacing-03)}
.cmd{
  font:var(--text-code-01);font-size:12.5px;background:var(--layer-01);
  border:1px solid var(--line);border-radius:var(--border-radius-medium);
  padding:12px 14px;overflow:auto;color:var(--ink-2);max-width:100%;
}
/* Banner variants used by the workspace pages */
.notice-warning{border-left-color:var(--support-warning)}
/* G. motion, following the design system's `motion.md`.
   Short distances, productive curves, one region per action, and nothing that
   loops — `motion.md` allows a loop only for a spinner or a progress bar, so
   the live dot stays still rather than pulsing. Every rule here is undone
   under `prefers-reduced-motion`, which the system requires of every one of
   its components; a hand-written rule has to do it by hand.

   One thing this deliberately does not copy is CountUp, which `motion.md`
   sanctions for headline numbers. The numbers on these pages are measurements:
   a figure caught mid-count is a wrong figure, and a screenshot of one is a
   citation. So nothing here animates a value. */
@keyframes ct-enter{from{opacity:0;transform:translateY(12px)}to{opacity:1;transform:none}}
@keyframes ct-fade{from{opacity:0}to{opacity:1}}
/* The entrance, reversed. `motion.md`: enter decelerates, exit accelerates, and
   the distance stays in the same short range so the two read as one movement
   rather than two. Exit was defined in the tokens and used by nothing until
   the enlarged view needed to leave. */
@keyframes ct-exit{from{opacity:1;transform:none}to{opacity:0;transform:translateY(8px)}}
/* PageTransition, the product variant: fade-up over moderate-02. */
.ct-enter{animation:ct-enter var(--motion-transition-enter) both}
/* Small moves fast: hover and focus, over fast-01. */
a,.brand,.nav-link,.btn,.btn-primary,.scenario-link,.run-goal,.trace-step,
.crumbs a,.live-report a,summary,input,select,textarea,.tl-marker,.ep-bar{
  transition:color var(--motion-transition-hover),
             background-color var(--motion-transition-hover),
             border-color var(--motion-transition-hover),
             opacity var(--motion-transition-hover);
}
/* Pressable: a 0.97 press-in over fast-02. A click registers straight away —
   nothing here delays input. */
.btn,.btn-primary,.nav-link{
  transition:color var(--motion-transition-hover),
             background-color var(--motion-transition-hover),
             border-color var(--motion-transition-hover),
             transform var(--motion-transition-press),
             filter var(--motion-transition-hover);
}
.btn:active,.btn-primary:active,.nav-link:active{transform:scale(0.97)}
.btn-primary:active{background:var(--button-primary-active);border-color:var(--button-primary-active)}
/* Focus, from the system's control states: a solid 2px ring drawn *inside* the
   control's own box rather than outside it, so focusing a button in a row does
   not move the row. `--focus-inset` is the second, inner ring a filled control
   needs to stay visible against its own colour. */
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,
textarea:focus-visible,summary:focus-visible,[tabindex]:focus-visible{
  outline:2px solid var(--focus);outline-offset:-2px;
}
.btn-primary:focus-visible{box-shadow:inset 0 0 0 3px var(--focus-inset)}
/* Disabled, which this stylesheet had nowhere. A control that cannot be used
   has to look like one, or the only way to find out is to press it. */
.btn:disabled,.btn[aria-disabled="true"],button:disabled,input:disabled,select:disabled{
  background:var(--layer-01);border-color:var(--border-disabled);
  color:var(--text-disabled);cursor:not-allowed;
}
.btn-primary:disabled,.btn-primary[aria-disabled="true"]{
  background:var(--button-disabled);color:var(--text-on-color-disabled);
  border-color:transparent;
}
/* HoverLift, on the one card that opens something: a run row. 4px and the
   overlay shadow, on hover and on keyboard focus alike. */
.run-row{
  transition:transform var(--motion-transition-hover),
             box-shadow var(--motion-transition-hover),
             background-color var(--motion-transition-hover);
}
.run-row:hover,.run-row:focus-within{
  transform:translateY(-4px);
  box-shadow:0 2px 6px var(--shadow);
}
/* Collapse: a panel's content eases in when it is opened, rather than jumping
   the content below it. */
.suppressed[open] .sup-list{animation:ct-enter var(--motion-transition-enter) both}
/* The live screen arrives rather than snapping in; the poll restarts this on
   each new step. */
#live-shot,#live-screen-text{animation:ct-fade var(--motion-transition-enter) both}
/* H. projects and previews.
   A project is an application; a preview is the newest screen it was shown.
   The thumbnail and the enlarged view are the same /artifact URL at two sizes,
   so enlarging costs no request. */
.project-grid{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:var(--space-5)}
.project-card{display:grid;grid-template-columns:132px 1fr;gap:var(--space-5);align-items:start;border:1px solid var(--line);border-radius:var(--border-radius-medium);padding:var(--space-5);background:var(--layer-01)}
.project-card[data-state="running"]{border-left:4px solid var(--support-success)}
.project-name{margin:0 0 4px;border:0;padding:0;font-size:16px}
.project-name a{color:var(--accent-ink);text-decoration:none}
.project-name a:hover{text-decoration:underline}
.project-where{margin:0 0 6px;font-size:12px;color:var(--muted);word-break:break-all}
.project-facts,.project-when{margin:0;font-size:12px;color:var(--muted)}
.preview{display:block;width:132px;height:88px;padding:0;border:1px solid var(--line);border-radius:var(--border-radius-small);background:var(--layer-accent-01);overflow:hidden;position:relative}
.preview-open{cursor:zoom-in}
.preview-open:hover,.preview-open:focus-visible{border-color:var(--accent);outline:1px solid var(--accent);outline-offset:1px}
/* Always visible, not on hover. A thumbnail that only admits to being a button
   once the pointer is over it is a picture until the moment it is not, and the
   pointer has to arrive somewhere for that to happen. */
.preview-hint{
  position:absolute;left:0;right:0;bottom:0;
  font-size:11px;letter-spacing:0.02em;text-align:center;
  padding:2px 0;color:var(--text-on-color);background:var(--overlay);
}
.preview-open:hover .preview-hint,.preview-open:focus-visible .preview-hint{background:var(--accent)}
.preview-shot{display:block;width:100%;height:100%;object-fit:cover;object-position:top left;animation:ct-fade var(--motion-transition-enter) both}
/* The run list gains a thumbnail column; every child declares its own place
   already, so the three of them move together. */
.run-row{grid-template-columns:112px 1fr auto}
.run-row .preview{grid-column:1;grid-row:1 / span 3;align-self:start;width:112px;height:74px}
.run-row .run-goal,.run-row .run-folder{grid-column:2}
.run-row .run-state,.run-row .run-when{grid-column:3}
.run-row .run-facts{grid-column:2 / -1}
/* Ticking a run to bundle it adds a leading cell. The whole row is re-placed
   rather than nudged, because every child already declares its own column and
   an offset would move some of them twice. */
.run-list.is-selectable .run-row{grid-template-columns:auto 112px 1fr auto}
.run-list.is-selectable .run-row .run-pick{grid-column:1;grid-row:1 / span 3;align-self:start;padding-top:6px}
.run-list.is-selectable .run-row .preview{grid-column:2}
.run-list.is-selectable .run-row .run-goal,
.run-list.is-selectable .run-row .run-folder{grid-column:3}
.run-list.is-selectable .run-row .run-state,
.run-list.is-selectable .run-row .run-when{grid-column:4}
.run-list.is-selectable .run-row .run-facts{grid-column:3 / -1}
.run-pick{display:block;cursor:pointer}
.run-pick input{width:16px;height:16px;cursor:pointer;accent-color:var(--accent)}
.bundle-form{margin:0}
.bundle-form .form-actions{margin-top:var(--spacing-05)}
.bundle-list{list-style:none;margin:0;padding:0}
.bundle-row{display:flex;flex-wrap:wrap;align-items:baseline;gap:12px;padding:8px 0;border-bottom:1px solid var(--line)}
.bundle-name{font-weight:600;color:var(--accent-ink);text-decoration:none;font-size:14px}
.bundle-facts{font-size:12px;color:var(--muted)}
/* The enlarged view. <dialog> so it leaves the row's containing block. */
.overlay{width:auto;border:1px solid var(--line);border-radius:var(--border-radius-medium);background:var(--background);color:var(--text-primary);padding:0;max-width:min(1240px,94vw);max-height:92vh}
.overlay::backdrop{background:var(--overlay)}
.overlay[open]{animation:ct-fade var(--motion-transition-enter) both}
.overlay.is-closing{animation:ct-exit var(--motion-transition-exit) both}
.overlay-bar{display:flex;align-items:center;gap:var(--space-5);padding:10px var(--space-5);border-bottom:1px solid var(--line)}
.overlay-title{flex:1;min-width:0;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.overlay-body{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(320px,1fr);gap:var(--space-6);padding:var(--space-5);overflow:auto;max-height:calc(92vh - 58px)}
@media(max-width:900px){.overlay-body{grid-template-columns:1fr}}
.overlay-screen{min-width:0}
.overlay-shot{display:block;width:100%;border:1px solid var(--line);border-radius:var(--border-radius-small);background:var(--panel)}
.overlay-film{display:block;width:100%;max-height:70vh;border:1px solid var(--line);border-radius:var(--border-radius-small);background:#000}
.overlay-stats{margin-top:var(--space-5)}
.overlay-account{min-width:0}
.overlay-desc{margin:0 0 var(--space-5);font-size:13px;color:var(--muted)}
.overlay-h{margin:0 0 var(--space-3);border:0;padding:0;font-size:14px;letter-spacing:0;text-transform:none;color:var(--ink-2)}
.overlay-chat{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:var(--space-3)}
.chat-step{border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:var(--border-radius-small);padding:10px 12px;background:var(--layer-01);cursor:pointer;transition:background-color var(--motion-transition-hover)}
.chat-step:hover{background:var(--panel)}
/* A step that seeks the recording says so, so that clicking one is not a
   surprise and not the only way to find out. */
.chat-seek::after{content:"Play the recording from this step.";display:block;margin-top:6px;font-size:11px;color:var(--accent-ink)}
.chat-head{margin:0 0 5px;display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;font-size:12px}
.chat-n{color:var(--faint);font-variant-numeric:tabular-nums}
.chat-act{font-weight:600;color:var(--ink-2)}
.chat-screen{color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chat-said{margin:0;font-size:13px;color:var(--ink-2)}
.chat-said.chat-none{font-style:italic;color:var(--faint)}
@media(max-width:700px){.project-card{grid-template-columns:1fr}.run-row{grid-template-columns:1fr}}
/* Reduced motion. The design system handles this in the tokens themselves —
   `tokens/motion.css` zeroes every duration under this query, so every rule
   that reads one through `var()` stops moving without a declaration here. The
   two things the tokens cannot reach are the *keyframe* durations, which are
   set from those same variables and so are already zero, and the movements
   written directly into a rule. Those are the ones named below. */
@media (prefers-reduced-motion:reduce){
  .run-row:hover,.run-row:focus-within{transform:none}
  .ct-enter{animation:none}
}
"""


_JS = """
(function () {
  "use strict";

  var dataEl = document.getElementById("report-data");
  if (!dataEl) { return; }
  var blob;
  try { blob = JSON.parse(dataEl.textContent); } catch (err) { return; }

  var runs = blob.runs || [];
  var appRuns = runs.filter(function (r) { return !r.excluded; });
  var stepCaches = {};
  var screenCache = {};

  var state = {
    runId: appRuns.length ? appRuns[0].id : null,
    step: null,
    episode: 0
  };

  var selectEl = document.getElementById("run-select");
  var viewEl = document.getElementById("run-view");
  if (!viewEl) { return; }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text !== undefined && text !== null) { n.textContent = String(text); }
    return n;
  }
  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } }
  function numText(v) {
    if (typeof v !== "number" || !isFinite(v)) { return v === undefined || v === null ? "not available" : String(v); }
    if (Math.abs(v - Math.round(v)) < 1e-9) { return String(Math.round(v)); }
    return String(Math.round(v * 10000) / 10000);
  }

  function getRun(id) {
    for (var i = 0; i < runs.length; i++) { if (runs[i].id === id) { return runs[i]; } }
    return null;
  }
  function stepAt(run, index) {
    var trace = run.trace || [];
    for (var i = 0; i < trace.length; i++) { if (trace[i].index === index) { return trace[i]; } }
    return null;
  }
  function markerKind(step) {
    var hasJ = (step.judgments || []).length > 0;
    var hasF = (step.facts || []).length > 0;
    var weak = hasF && (step.facts || []).every(function (f) { return f.weak; }) && !hasJ;
    return { cls: hasJ ? "judgment" : (hasF ? "fact" : "plain"), weak: weak };
  }

  function render() {
    var run = getRun(state.runId);
    clear(viewEl);
    // Switching runs is a view switch, so it fades up like one (motion.md,
    // PageTransition). Restarted rather than re-classed: the class is already
    // on from the last switch, and a class that never leaves animates once.
    viewEl.style.animation = "none";
    void viewEl.offsetWidth;
    viewEl.style.animation = "";
    if (!run) {
      viewEl.appendChild(el("p", "empty", "No run selected."));
      return;
    }
    state.step = null;
    state.episode = 0;

    var head = el("div", "run-head");
    head.appendChild(el("span", "rid", run.id));
    head.appendChild(el("span", null, run.agent_model || "model not recorded"));
    head.appendChild(el("span", null, "outcome: " + (run.outcome || "not available")));
    head.appendChild(el("span", null, (run.steps || 0) + " steps"));
    head.appendChild(el("span", null, "wall clock " + numText(run.wall_clock) + "s"));
    if (run.final_screen) { head.appendChild(el("span", null, "ended on " + run.final_screen)); }
    viewEl.appendChild(head);

    viewEl.appendChild(buildPlayer(run));
    viewEl.appendChild(buildTimeline(run));
    viewEl.appendChild(buildEpisodePanel(run));
    var stepPanel = el("div", "step-panel");
    stepPanel.id = "step-panel";
    viewEl.appendChild(stepPanel);
    viewEl.appendChild(buildTrace(run));

    if ((run.trace || []).length) { selectStep(run.trace[0].index); }
  }

  function buildPlayer(run) {
    var wrap = el("div", "player-wrap");
    if (run.video_ref) {
      var video = el("video", "player");
      video.controls = true;
      video.preload = "metadata";
      video.src = "/artifact?ref=" + encodeURIComponent(run.video_ref);
      wrap.appendChild(video);
      wrap._video = video;
    } else {
      var box = el("div", "no-video");
      box.appendChild(el("p", "mode", "The screen's rendered text, because no video was captured."));
      box.appendChild(el("p", "empty", "This substrate produced no video for this run. What is shown below is the screen text the model was given, fetched from the trace store — it is not a video, and it is labelled as what it is."));
      var pre = el("pre", "screen-text", "Select a step to load the text of the screen it was given.");
      box.appendChild(pre);
      wrap.appendChild(box);
      wrap._pre = pre;
    }
    // Pixels, when a real browser produced them. Kept separate from the video
    // and the screen text so the three are never confused for one another: the
    // video shows what the model did, the image shows what it was shown, and
    // the text is the substrate that has neither (§8.3).
    var shot = el("img", "step-shot");
    shot.alt = "The screen the model was shown at the selected step.";
    shot.hidden = true;
    wrap.appendChild(shot);
    wrap._shot = shot;
    return wrap;
  }

  function buildTimeline(run) {
    var wrap = el("div", "timeline");
    var trace = run.trace || [];
    var maxStep = 1;
    trace.forEach(function (s) { if (s.index + 1 > maxStep) { maxStep = s.index + 1; } });

    var track = el("div", "tl-track");
    track.id = "tl-track";
    trace.forEach(function (step) {
      var kind = markerKind(step);
      var cls = "tl-marker " + kind.cls + (kind.weak ? " weak" : "");
      var b = el("button", cls);
      b.type = "button";
      b.setAttribute("data-step", String(step.index));
      var label = "Step " + step.index + ", " + (step.action || "action") + ", " + kind.cls + " marker";
      b.setAttribute("aria-label", label);
      b.title = label;
      b.style.left = ((step.index + 0.5) / maxStep * 100) + "%";
      b.addEventListener("click", function () { selectStep(step.index); });
      track.appendChild(b);
    });
    wrap.appendChild(track);

    var eps = el("div", "tl-episodes");
    eps.id = "tl-episodes";
    (run.episodes || []).forEach(function (ep, i) {
      if (ep.first_step === null || ep.last_step === null) { return; }
      var bar = el("button", "ep-bar structural");
      bar.type = "button";
      bar.setAttribute("data-episode", String(i));
      var left = ep.first_step / maxStep * 100;
      var width = Math.max(1.5, (ep.last_step - ep.first_step + 1) / maxStep * 100);
      bar.style.left = left + "%";
      bar.style.width = width + "%";
      var title = "Episode " + (i + 1) + ": " + (ep.summary || "friction episode");
      bar.title = title;
      bar.setAttribute("aria-label", title);
      bar.addEventListener("click", function () { selectEpisode(i); });
      eps.appendChild(bar);
    });
    wrap.appendChild(eps);

    var axis = el("div", "tl-axis");
    axis.appendChild(el("span", null, "step 0"));
    axis.appendChild(el("span", null, "step " + (maxStep - 1)));
    wrap.appendChild(axis);
    return wrap;
  }

  function buildEpisodePanel(run) {
    var panel = el("div", "episode-panel");
    panel.id = "episode-panel";
    fillEpisodePanel(run, panel);
    return panel;
  }

  function fillEpisodePanel(run, panel) {
    clear(panel);
    var episodes = run.episodes || [];
    if (!episodes.length) {
      panel.appendChild(el("p", "empty", "No friction episodes segmented for this run."));
      return;
    }
    var i = state.episode;
    if (i < 0 || i >= episodes.length) { i = 0; state.episode = 0; }
    var ep = episodes[i];
    var h = el("h4", null, "Episode " + (i + 1) + " of " + episodes.length);
    panel.appendChild(h);
    panel.appendChild(el("p", "finding-summary", ep.summary || "not available"));
    var dl = el("dl", "kv");
    [["steps", ep.first_step + "–" + ep.last_step],
     ["severity", numText(ep.severity)],
     ["fact kinds", (ep.fact_kinds || []).join(", ") || "none"],
     ["judgment kinds", (ep.judgment_kinds || []).join(", ") || "none"]
    ].forEach(function (pair) {
      dl.appendChild(el("dt", null, pair[0]));
      dl.appendChild(el("dd", null, pair[1]));
    });
    panel.appendChild(dl);
    panel.appendChild(el("p", "hint", "Press [ and ] to move between episodes."));
  }

  function buildTrace(run) {
    var wrap = el("div", "trace-panel");
    wrap.appendChild(el("h4", null, "Trace"));
    var list = el("ul", "trace-list");
    (run.trace || []).forEach(function (step) {
      var li = el("li", "trace-step");
      li.setAttribute("data-step", String(step.index));
      li.appendChild(el("span", "idx", step.index));
      li.appendChild(el("span", "act", step.action || ""));
      var target = step.believed_label || step.target || step.text || "";
      li.appendChild(el("span", "tgt", target));
      var dots = el("span", "dots");
      var kind = markerKind(step);
      if ((step.facts || []).length) {
        dots.appendChild(el("span", "dot fact" + (kind.weak ? " weak" : "")));
      }
      if ((step.judgments || []).length) { dots.appendChild(el("span", "dot judgment")); }
      li.appendChild(dots);
      li.addEventListener("click", function () { selectStep(step.index); });
      list.appendChild(li);
    });
    wrap.appendChild(list);
    return wrap;
  }

  function selectStep(index) {
    var run = getRun(state.runId);
    if (!run) { return; }
    var step = stepAt(run, index);
    if (!step) { return; }
    state.step = index;

    var markers = document.querySelectorAll(".tl-marker");
    for (var i = 0; i < markers.length; i++) {
      markers[i].setAttribute("aria-current", String(markers[i].getAttribute("data-step") === String(index)));
    }
    var rows = document.querySelectorAll(".trace-step");
    for (var j = 0; j < rows.length; j++) {
      rows[j].setAttribute("aria-current", String(rows[j].getAttribute("data-step") === String(index)));
    }

    var panel = document.getElementById("step-panel");
    if (panel) { fillStepPanel(step, panel); }

    var wrap = viewEl.querySelector(".player-wrap");
    if (wrap && wrap._video && step.video_offset !== null && step.video_offset !== undefined) {
      try { wrap._video.currentTime = step.video_offset; } catch (err) { /* seeking may not be ready yet */ }
    }
    if (wrap && wrap._pre) {
      loadScreenText(step, wrap._pre);
    }
    if (wrap && wrap._shot) {
      if (step.screenshot_png) {
        wrap._shot.hidden = false;
        wrap._shot.src = "/artifact?ref=" + encodeURIComponent(step.screenshot_png);
      } else {
        wrap._shot.hidden = true;
        wrap._shot.removeAttribute("src");
      }
    }
  }

  function fillStepPanel(step, panel) {
    clear(panel);
    panel.appendChild(el("h4", null, "Step " + step.index));
    var delta = step.dom_delta || {};
    var deltaText = "added " + numText(delta.added) + ", removed " + numText(delta.removed) +
      ", changed " + numText(delta.changed) + (delta.url_changed ? ", url changed" : "");
    var dl = el("dl", "kv");
    [["action", step.action || "not available"],
     ["target", step.target || "not available"],
     ["believed label", step.believed_label || "not available"],
     ["typed text", step.text || "not available"],
     ["screen", step.screen_title || step.screen_ref || "not available"],
     ["dom delta", deltaText],
     ["error", step.error || "none"],
     ["hit target missed", step.hit_target_missed ? "yes" : "no"]
    ].forEach(function (pair) {
      dl.appendChild(el("dt", null, pair[0]));
      dl.appendChild(el("dd", null, pair[1]));
    });
    panel.appendChild(dl);
    panel.appendChild(notesBlock("Observed", "facts", step.facts || []));
    panel.appendChild(notesBlock("Inferred", "judgments", step.judgments || []));
  }

  function notesBlock(title, kind, items) {
    var block = el("div", "kind-block " + kind);
    block.appendChild(el("h4", null, title + (kind === "facts"
      ? " — deterministic, no confidence"
      : " — model output, confidence shown")));
    if (!items.length) {
      block.appendChild(el("p", "empty", "none on this step"));
      return block;
    }
    var ul = el("ul", "notes");
    items.forEach(function (item) {
      var weak = !!item.weak;
      var cls = "marker-note " + (kind === "facts" ? "observed" : "inferred") + (weak ? " weak" : "");
      var li = el("li", cls);
      li.appendChild(el("span", "swatch"));
      li.appendChild(el("span", "k", item.kind || ""));
      if (item.value !== undefined && item.value !== null) {
        li.appendChild(el("span", "v", " " + item.value));
      }
      if (typeof item.confidence === "number") {
        li.appendChild(el("span", "conf", "confidence " + item.confidence.toFixed(2)));
      }
      li.appendChild(el("span", "sub",
        item.detail || item.model_identity || (weak ? "weak signal — demoted" : "")));
      ul.appendChild(li);
    });
    block.appendChild(ul);
    return block;
  }

  function loadScreenText(step, pre) {
    var ref = step.screen_text || "";
    if (!ref) {
      pre.textContent = "No rendered screen text was recorded for this step.";
      return;
    }
    if (screenCache[ref] !== undefined) { pre.textContent = screenCache[ref]; return; }
    pre.textContent = "Loading " + ref + " …";
    fetch("/artifact?ref=" + encodeURIComponent(ref))
      .then(function (res) {
        if (!res.ok) { throw new Error("HTTP " + res.status); }
        return res.text();
      })
      .then(function (text) {
        screenCache[ref] = text;
        pre.textContent = text;
      })
      .catch(function (err) {
        pre.textContent = "Could not load " + ref + " (" + err.message + ").";
      });
  }

  function selectEpisode(i) {
    var run = getRun(state.runId);
    if (!run) { return; }
    var episodes = run.episodes || [];
    if (!episodes.length) { return; }
    state.episode = Math.max(0, Math.min(i, episodes.length - 1));
    var ep = episodes[state.episode];

    var bars = viewEl.querySelectorAll(".ep-bar");
    for (var k = 0; k < bars.length; k++) {
      bars[k].setAttribute("aria-current", String(bars[k].getAttribute("data-episode") === String(state.episode)));
    }
    var panel = document.getElementById("episode-panel");
    if (panel) { fillEpisodePanel(run, panel); }
    if (ep.first_step !== null && ep.first_step !== undefined) { selectStep(ep.first_step); }
  }

  if (selectEl) {
    selectEl.addEventListener("change", function () {
      state.runId = selectEl.value;
      render();
    });
  }

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest ? ev.target.closest(".btn[data-verdict]") : null;
    if (!btn) { return; }
    var findingId = btn.getAttribute("data-finding-id");
    var verdict = btn.getAttribute("data-verdict");
    var card = document.getElementById("finding-" + findingId);
    var status = document.querySelector('[data-status-for="' + findingId + '"]');
    btn.disabled = true;
    fetch("/label", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ finding_id: findingId, verdict: verdict })
    }).then(function (res) {
      return res.json().then(function (body) { return { ok: res.ok, body: body }; });
    }).then(function (result) {
      btn.disabled = false;
      if (!result.ok) {
        if (status) { status.textContent = "could not save: " + (result.body.error || "unknown error"); }
        return;
      }
      if (status) { status.textContent = "status: " + result.body.verdict + " (saved)"; }
      if (card) {
        card.setAttribute("data-status", result.body.verdict);
        var others = card.querySelectorAll(".btn[data-verdict]");
        for (var i = 0; i < others.length; i++) {
          others[i].setAttribute("aria-pressed", String(others[i] === btn));
        }
      }
    }).catch(function (err) {
      btn.disabled = false;
      if (status) { status.textContent = "could not save: " + err.message; }
    });
  });

  document.addEventListener("keydown", function (ev) {
    if (!viewEl || !getRun(state.runId)) { return; }
    var tag = (ev.target && ev.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") { return; }
    if (ev.key === "]" ) { ev.preventDefault(); selectEpisode(state.episode + 1); }
    else if (ev.key === "[") { ev.preventDefault(); selectEpisode(state.episode - 1); }
    else if (ev.key === "ArrowRight" && ev.altKey) { ev.preventDefault(); selectEpisode(state.episode + 1); }
    else if (ev.key === "ArrowLeft" && ev.altKey) { ev.preventDefault(); selectEpisode(state.episode - 1); }
  });

  render();
})();
"""
