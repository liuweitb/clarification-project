# /// script
# requires-python = ">=3.12"
# dependencies = ["matplotlib>=3.8", "numpy>=1.26", "pandas>=2.2", "scipy>=1.12"]
# ///
"""Analyse every session in study_data/ and test H1-H3. See analysis/README.md.

    uv run --script analysis/analyze_study.py [--include-pilot]

Nothing about the current participants is hard-coded: re-run after adding sessions.
"""

import argparse
import itertools
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parent.parent
CONDITIONS = ["none", "pointing", "verbal", "combined"]
CLARIFYING = CONDITIONS[1:]
LABELS = {"none": "None", "pointing": "Pointing", "verbal": "Verbal", "combined": "Combined"}
COLORS = {"none": "#7a7a7a", "pointing": "#257de0", "verbal": "#f47230", "combined": "#00b894"}
MARKERS = {"none": "o", "pointing": "s", "verbal": "^", "combined": "D"}
RATINGS = ["trust", "satisfaction", "effort", "frustration", "likeability"]
NAMES = {
    "success": "Final success rate", "first_try": "First-attempt success rate",
    "attempts": "Attempts per instruction", "clarifications": "Clarifications per instruction",
    **{r: r.capitalize() for r in RATINGS},
}
COVARIATES = ["difficulty", "position"]
ALPHA = 0.05
REDUCED_WEIGHT = 0.5  # weight of a rating flagged by the notes rules below
RNG_SEED = 340

# --- Text rules. Every match is written to a CSV so it can be checked by hand. ---

# Difficulty uses only the instruction's words, never its outcome: otherwise
# "difficult" would just mean "the robot failed" and adjusting for it would hide real effects.
OBJECT_WORDS = r"\b(?:blocks?|cubes?|stack)\b"
SPATIAL_WORDS = (
    r"\b(?:align\w*|vertical\w*|horizontal\w*|diagonal|angle|between|beside|next to|adjacent|against|"
    r"closest|farthest|near|left|right|under|bottom|line|row|shape|triangle|square|rectangle|plus sign|"
    r"overhang|orientation|face[sd]?|facing|side|center|gaps?|[TLCH])\b"
)
INSTRUCTION_FLAGS = {  # from the researcher's note on each instruction
    "unique_target": r"\bonl\w* (?:want )?\d",
    "right_first_guess": r"guess\w*.*(?:correct|first try)|correct\w* guess|first try(?! not)|1 try correct|immediately identified",
    "pointing_not_understood": r"underst\w*.*point|point\w*.*(?:underst|unmderst)|clarification attempts for participant to underst",
    "participant_error": r"user error|incorrect specification",
}
# The participant's reason is about the task, not about how the robot clarified.
TASK_REASON = r"simple (?:tasks?|instructions?)|tasks? (?:is|are|was|were)? ?simple|tasks? giving were more challenging|edge cases|multistep|throw"
SCALE_CONFUSION = r"misunderst\w*[^.\n]*(?:rating|scale)"
FAILURE = (
    r"(?<!no )mistakes?\b|\bfail\w*|incorrect\w*|multiple tries|couple tries|struggled|different block|"
    r"blocks? f[ae]ll|not able to complete|not completed|not done well|often repeated|not doing things"
)
NEGATED = r"without having too many failures?|did not have to (?:fix mistakes|further explain)"
THEMES = {
    "Completed the task": r"complet\w*|accomplish\w*|finis\w*|fulfill?s?|correctly solved|did everything",
    "Mistakes or retries": FAILURE,
    "Did not listen / no feedback": r"not listen|no feedback|not receptive|not verify|did not take verbal feedback|did not follow",
    "Extra prompting needed": (
        r"(?:had|have|need(?:ed)?) to (?:\w+ )?(?:specify|explain|clarify|prompt|give|think more|describe|confirm)|"
        r"prompt a bit more|took some prompting|more confirmation|constantly|took a while|wanted to say more|wanted more than"
    ),
    "Questions / confirmation helped": (
        r"asked (?:questions|beforehand)|questions are clear|questioning process|able to confirm|get feedback|"
        r"answer uncertainties|easy followups?|followup (?:easy|made sense)|easier to follow|(?<!not )receptive to feedback|"
        r"once block confirmed|way interacts|because asked|trust for most part due to pointing|"
        r"interact more"
    ),
    "About the task, not clarification": TASK_REASON,
}


def matches(pattern, text):
    return bool(re.search(pattern, text or "", re.IGNORECASE))


def themes_in(text):
    cleaned = re.sub(NEGATED, "", text, flags=re.IGNORECASE)
    found = {name: matches(p, cleaned) for name, p in THEMES.items()}
    # "failed to complete" / "not able to complete" is a failure, not a completion.
    without_failures = re.sub(
        r"(?:fail\w*|struggled|not able|harder|not) (?:to )?complet\w*|often not completed|cannot directly accomplish",
        "", cleaned, flags=re.IGNORECASE)
    found["Completed the task"] = matches(THEMES["Completed the task"], without_failures)
    return found


def reasons_by_position(note):
    """Split '1. ... 2. ...' (numbered in the order trials were run) into {position: text}."""
    parts = re.split(r"(?m)^\s*(\d)\.\s*", note or "")
    return {int(n): body.strip() for n, body in zip(parts[1::2], parts[2::2])}


# --- Loading ---

def number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else np.nan


def load(data_dir, include_pilot):
    """Return (instructions, cells, reasons, log). A cell is one participant x condition."""
    instructions, cells, reasons, log = [], [], [], []
    manual_path = data_dir / "analysis_weights.csv"
    manual = {}
    if manual_path.exists():
        table = pd.read_csv(manual_path, dtype={"participant": str})
        manual = dict(zip(table["participant"].str.strip(), table["weight"].astype(float)))
        if any(not np.isfinite(w) or w <= 0 for w in manual.values()):
            raise SystemExit(f"{manual_path}: every weight must be a number above 0.")
    sessions = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(data_dir.glob("*.json"))]
    seen = set()
    for s in sorted(sessions, key=lambda s: s.get("created_at", "")):
        pid = str(s.get("participant_id", "")).strip()
        group = "pilot" if pid.lower().startswith("pilot") else "study"
        survey = s.get("survey") or {}
        ratings, notes = survey.get("ratings") or {}, survey.get("notes") or {}
        trials = s.get("trials") if isinstance(s.get("trials"), dict) else {}
        has_rating = any(np.isfinite(number(v)) for r in ratings.values() if isinstance(r, dict) for v in r.values())
        reason = None
        if s.get("status") == "withdrawn":
            reason = "withdrawn"
        elif not any(trials.get(c) for c in CONDITIONS) and not has_rating:
            reason = "no trial or rating data"
        elif group == "pilot" and not include_pilot:
            reason = "pilot (use --include-pilot to add)"
        if reason:
            log.append((pid, group, "excluded", reason))
            continue
        if pid in seen:
            raise SystemExit(f"Two sessions use participant code {pid!r}. Rename or remove one first.")
        seen.add(pid)
        remarks = []
        if s.get("status") != "completed":
            remarks.append(f"status is still {s.get('status')}; kept because it has data")
        if not s.get("written_consent_confirmed"):
            remarks.append("CONSENT NOT RECORDED")
        order = s["condition_order"]
        general = f"{survey.get('overall') or ''}\n{survey.get('comments') or ''}"
        person_weight = REDUCED_WEIGHT if matches(SCALE_CONFUSION, general) else 1.0
        if person_weight < 1:
            remarks.append(f"may have misunderstood the rating scale; ratings weighted {person_weight}")
        if pid in manual:
            person_weight = manual[pid]
            remarks.append(f"manual weight {person_weight}")
        split = {r: reasons_by_position(notes.get(r)) for r in RATINGS}

        for position, condition in enumerate(order, start=1):
            base = {"participant": pid, "group": group, "condition": condition, "position": position}
            for t in trials.get(condition, []):
                words = t.get("instruction") or ""
                outcome = t.get("outcome")
                attempts = number(t.get("attempts"))
                success = {"correct": 1.0, "incorrect": 0.0}.get(outcome, np.nan)
                first_try = np.nan
                if success == 0:
                    first_try = 0.0
                elif success == 1 and np.isfinite(attempts):
                    first_try = float(attempts == 1)
                instructions.append({
                    **base, "instruction": words, "attempts": attempts,
                    "clarifications": number(t.get("clarifications")) if condition != "none" else np.nan,
                    "success": success, "first_try": first_try,
                    "n_words": len(words.split()),
                    "n_objects": len(re.findall(OBJECT_WORDS, words, re.IGNORECASE)),
                    "n_spatial": len(re.findall(SPATIAL_WORDS, words, re.IGNORECASE)),
                    "researcher_note": t.get("notes") or "",
                    **{k: matches(p, t.get("notes")) for k, p in INSTRUCTION_FLAGS.items()},
                })
            cell = dict(base)
            for r in RATINGS:
                cell[r] = number((ratings.get(r) or {}).get(condition))
                why = split[r].get(position, "")
                weight = person_weight * (REDUCED_WEIGHT if matches(TASK_REASON, why) else 1.0)
                cell[f"w_{r}"] = weight
                if why:
                    reasons.append({**base, "question": r, "rating": cell[r], "weight": weight,
                                    "reason": why, **themes_in(why)})
            cells.append(cell)
        missing = sum(not np.isfinite(c[r]) for c in cells[-len(order):] for r in RATINGS)
        if missing:
            remarks.append(f"{missing} ratings blank")
        log.append((pid, group, "included", "; ".join(remarks)))

    log = pd.DataFrame(log, columns=["participant", "group", "use", "remark"])
    if not cells or not instructions:
        raise SystemExit(f"No usable sessions in {data_dir}")
    ins, cells = pd.DataFrame(instructions), pd.DataFrame(cells)
    # Difficulty = average z-score of length, objects and spatial requirements.
    parts = pd.DataFrame({"words": np.log1p(ins.n_words), "objects": ins.n_objects, "spatial": ins.n_spatial})
    ins["difficulty"] = ((parts - parts.mean()) / parts.std(ddof=0).replace(0, 1)).mean(axis=1)
    keys = ["participant", "condition"]
    summary = ins.groupby(keys)[["success", "first_try", "attempts", "clarifications", "difficulty", "n_words"]].mean()
    counts = ins.groupby(keys).size().rename("n_instructions")
    cells = cells.merge(summary.reset_index(), on=keys, how="left").merge(counts.reset_index(), on=keys, how="left")
    return ins, cells, pd.DataFrame(reasons), log


# --- Statistics ---

def holm(p):
    """Holm correction; untestable (NaN) entries are ignored."""
    p = np.asarray(p, float)
    out = np.full(len(p), np.nan)
    order = [i for i in np.argsort(p) if np.isfinite(p[i])]
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, p[i] * (len(order) - rank)))
        out[i] = running
    return out


def paired_permutation(diff):
    """Two-sided sign-flip test of mean paired difference (exact up to 15 pairs)."""
    diff = np.asarray(diff, float)
    diff = diff[np.isfinite(diff)]
    n = len(diff)
    if n < 3 or np.allclose(diff, 0):
        return (diff.mean() if n else np.nan), np.nan, n
    observed = abs(diff.mean())
    if n <= 15:
        signs = np.array(list(itertools.product([1, -1], repeat=n)))
        return diff.mean(), float(np.mean(np.abs(signs @ diff) / n >= observed - 1e-12)), n
    signs = np.random.default_rng(RNG_SEED).choice([1, -1], size=(20000, n))
    hits = np.sum(np.abs(signs @ diff) / n >= observed - 1e-12)
    return diff.mean(), float((hits + 1) / 20001), n


def within_model(df, y, x, covariates=(), weights=None, condition_reference=None):
    """Weighted least squares with one intercept per participant.

    The participant intercepts remove each person's general tendency to rate high
    or low. Returns the coefficient of x with a 95% CI and two-sided t-test p.
    If condition_reference is given, conditions enter as dummies against it.
    """
    empty = {"estimate": np.nan, "low": np.nan, "high": np.nan, "p": np.nan, "n": 0}
    numeric = [c for c in [y, x, *covariates] if c in df]
    d = df.dropna(subset=list(dict.fromkeys(numeric)))
    if d.empty or d[y].nunique() < 2:
        return {**empty, "n": len(d)}
    columns = {}
    if condition_reference:
        for c in CONDITIONS:
            if c != condition_reference and (d.condition == c).any():
                columns[c] = (d.condition == c).astype(float)
    if x not in columns:
        if x not in d:
            return {**empty, "n": len(d)}
        columns[x] = d[x]
    columns.update({c: d[c] for c in covariates})
    people = pd.get_dummies(d.participant, dtype=float)
    X = np.column_stack([*columns.values(), people.to_numpy()])
    j = list(columns).index(x)
    root_w = np.sqrt(d[weights].to_numpy(float)) if weights else np.ones(len(d))
    Xw, yw = X * root_w[:, None], d[y].to_numpy(float) * root_w
    rank = np.linalg.matrix_rank(Xw)
    dof = len(d) - rank
    if dof < 1 or np.linalg.matrix_rank(np.delete(Xw, j, axis=1)) == rank:
        return {**empty, "n": len(d)}  # x cannot be separated from the other terms
    beta = np.linalg.pinv(Xw) @ yw
    variance = np.sum((yw - Xw @ beta) ** 2) / dof
    se = np.sqrt(variance * np.linalg.pinv(Xw.T @ Xw)[j, j])
    if se < 1e-10:
        return {**empty, "n": len(d)}
    half = stats.t.ppf(0.975, dof) * se
    return {"estimate": beta[j], "low": beta[j] - half, "high": beta[j] + half,
            "p": 2 * stats.t.sf(abs(beta[j] / se), dof), "n": len(d)}


def compare(cells, y, a, b):
    """Condition a minus condition b, three ways (main result: adjusted + weighted)."""
    wide = cells.pivot(index="participant", columns="condition", values=y).reindex(columns=CONDITIONS)
    raw, raw_p, pairs = paired_permutation(wide[a] - wide[b])
    weights = f"w_{y}" if y in RATINGS else None
    plain = within_model(cells, y, a, COVARIATES, None, b)
    main = within_model(cells, y, a, COVARIATES, weights, b)
    if wide[[a, b]].stack().nunique() < 2:
        # Both at the same value for everyone (e.g. 100% success): any adjusted difference
        # would come only from the covariates, so report it as untestable.
        untestable = dict.fromkeys(("estimate", "low", "high", "p"), np.nan)
        main, plain = {**main, **untestable}, {**plain, **untestable}
    return {"outcome": y, "effect": f"{LABELS[a]} - {LABELS[b]}", **main, "n": pairs,
            "unweighted": plain["estimate"], "unweighted_p": plain["p"], "raw": raw, "raw_p": raw_p}


def slope(cells, y, x, control_condition=False):
    """Change in y per unit of x within the same participant, three ways."""
    ref = "none" if (cells.condition == "none").any() else CLARIFYING[0]
    ref = ref if control_condition else None
    weights = f"w_{y}" if y in RATINGS else None
    raw = within_model(cells, y, x)
    plain = within_model(cells, y, x, COVARIATES, None, ref)
    main = within_model(cells, y, x, COVARIATES, weights, ref)
    return {"outcome": y, "effect": f"per unit: {NAMES[x]}", **main, "unweighted": plain["estimate"],
            "unweighted_p": plain["p"], "raw": raw["estimate"], "raw_p": raw["p"]}


def family(rows):
    table = pd.DataFrame(rows)
    table["p_holm"] = holm(table["p"])
    return table


def verdict(table):
    """All hypotheses predict positive effects."""
    significant = table.p_holm < ALPHA
    support, against = int((significant & (table.estimate > 0)).sum()), int((significant & (table.estimate < 0)).sum())
    if support and against:
        return "MIXED"
    if against:
        return "CONTRADICTED"
    if support == len(table):
        return "SUPPORTED"
    return "PARTIALLY SUPPORTED" if support else "NOT SUPPORTED"


def smallest_detectable(n):
    """Paired effect size (dz) a two-sided alpha=.05 t-test finds with 80% power."""
    if n < 3:
        return np.nan
    critical = stats.t.ppf(0.975, n - 1)
    for d in np.arange(0.05, 10, 0.01):
        if stats.nct.sf(critical, n - 1, d * np.sqrt(n)) >= 0.8:
            return d
    return np.nan


def analyse(cells):
    out = {}
    out["H1"] = family([compare(cells, y, "combined", other)
                        for y in ("trust", "satisfaction") for other in ("verbal", "pointing", "none")])
    out["H2"] = family([compare(cells, y, "pointing", "verbal")
                        for y in ("success", "first_try", "trust", "satisfaction")])
    pairs = [(y, x) for x in ("success", "first_try") for y in ("trust", "satisfaction")]
    out["H3"] = family([slope(cells, y, x) for y, x in pairs])
    out["H3_control"] = family([slope(cells, y, x, True) for y, x in pairs])
    clarifying = cells[cells.condition.isin(CLARIFYING)]
    out["RQ2_clarifications"] = family([slope(clarifying, y, "clarifications", True) for y in [*RATINGS, "first_try"]])
    out["RQ2_attempts"] = family([slope(cells, y, "attempts", True) for y in RATINGS])
    omnibus = []
    for y in RATINGS:
        wide = cells.pivot(index="participant", columns="condition", values=y).reindex(columns=CONDITIONS).dropna()
        chi, p = (stats.friedmanchisquare(*wide.to_numpy().T)
                  if len(wide) >= 3 and (wide.nunique(axis=1) > 1).any() else (np.nan, np.nan))
        omnibus.append({"outcome": y, "n": len(wide), "chi2": chi, "p": p})
    out["RQ1_omnibus"] = family(omnibus)
    return out


# --- Figures ---

def mean_ci(values):
    v = values.dropna().to_numpy(float)
    half = stats.t.ppf(0.975, len(v) - 1) * v.std(ddof=1) / np.sqrt(len(v)) if len(v) > 1 else 0
    return (v.mean() if len(v) else np.nan), half


def save(fig, path):
    fig.savefig(path, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def condition_panel(ax, cells, y, conditions=CONDITIONS, scale=1.0):
    """One dot per participant, plus the mean and its 95% CI."""
    for i, c in enumerate(conditions):
        values = cells.loc[cells.condition == c, y].dropna() * scale
        for value, group in values.groupby(values.round(6)):  # spread ties side by side
            offsets = (np.arange(len(group)) - (len(group) - 1) / 2) * min(0.07, 0.55 / len(group))
            ax.scatter(i - 0.15 + offsets, group, s=20, color=COLORS[c], alpha=0.45, linewidths=0)
        mean, half = mean_ci(values)
        ax.errorbar(i + 0.22, mean, yerr=half, fmt="o", color="#191919", markersize=7, capsize=4, zorder=3)
        ax.annotate(f"{mean:.0f}" if scale == 100 else f"{mean:.1f}", (i + 0.22, mean), xytext=(7, 0),
                    textcoords="offset points", va="center", fontsize=9, fontweight="bold")
    ax.set_xticks(range(len(conditions)), [LABELS[c] for c in conditions])
    ax.set_xlim(-0.6, len(conditions) - 0.3)
    ax.grid(axis="y", alpha=0.25)


def plot_ratings(cells, n, path):
    fig, axes = plt.subplots(2, 3, figsize=(12, 7.2), layout="constrained")
    direction = {"effort": "lower is better", "frustration": "lower is better"}
    for ax, y in zip(axes.flat, RATINGS):
        condition_panel(ax, cells, y)
        ax.set(title=f"{NAMES[y]} ({direction.get(y, 'higher is better')})", ylabel="Rating (1-7)",
               ylim=(0.5, 7.5), yticks=range(1, 8))
    axes.flat[-1].axis("off")
    axes.flat[-1].text(0, 0.7, "Coloured dot: one participant\nBlack dot: mean\nBar: 95% CI of the mean\n\n"
                       "Unadjusted ratings.", va="top", fontsize=11)
    fig.suptitle(f"Ratings by clarification condition (n = {n})")
    save(fig, path)


def plot_performance(cells, n, path):
    fig, axes = plt.subplots(2, 2, figsize=(10, 7.2), layout="constrained")
    for ax, y in zip(axes[0], ("success", "first_try")):
        condition_panel(ax, cells, y, scale=100)
        ax.set(title=NAMES[y], ylabel="% of instructions", ylim=(-5, 115), yticks=range(0, 101, 25))
    condition_panel(axes[1, 0], cells, "clarifications", CLARIFYING)
    axes[1, 0].set(title=NAMES["clarifications"], ylabel="Mean count")
    axes[1, 0].set_ylim(bottom=0)
    condition_panel(axes[1, 1], cells, "difficulty")
    axes[1, 1].set(title="Instruction difficulty (from wording)", ylabel="Difficulty (0 = average)")
    fig.suptitle(f"Task performance and instruction difficulty (n = {n})\n"
                 "Small dots: participants. Black: mean and 95% CI.")
    save(fig, path)


def plot_effects(results, n, path):
    """Forest plot of the H1 and H2 rating comparisons."""
    rows = pd.concat([results["H1"].assign(h="H1"), results["H2"].assign(h="H2")])
    rows = rows[rows.outcome.isin(RATINGS)]
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.8), sharex=True, sharey=True, layout="constrained")
    for ax, y in zip(axes, ("trust", "satisfaction")):
        d = rows[rows.outcome == y].reset_index(drop=True)
        ax.axvline(0, color="#7a7a7a", linewidth=1)
        pos = np.arange(len(d))
        ax.errorbar(d.estimate, pos, xerr=[d.estimate - d.low, d.high - d.estimate], fmt="o",
                    color="#257de0", capsize=4, markersize=7, label="Adjusted and weighted, 95% CI")
        ax.scatter(d.raw, pos + 0.22, marker="x", color="#191919", s=35, label="Raw mean difference")
        ax.set_yticks(pos, d.h + ": " + d.effect)
        ax.set(title=NAMES[y], xlabel="Difference in rating points\n(right of 0 = as hypothesised)")
        ax.grid(axis="x", alpha=0.25)
    axes[0].set_ylim(len(d) - 0.4, -0.6)
    fig.legend(*axes[0].get_legend_handles_labels(), loc="outside lower center", ncols=2, frameon=False)
    fig.suptitle(f"H1 and H2: differences between conditions (n = {n})")
    save(fig, path)


def scatter_panel(ax, d, x, y, conditions, result, unit, scale=1.0):
    rng = np.random.default_rng(RNG_SEED)  # small jitter so equal points stay visible
    for c in conditions:
        s = d[d.condition == c]
        width = 1.5 if scale == 100 else 0.05
        ax.scatter(s[x] * scale + rng.uniform(-width, width, len(s)), s[y] + rng.uniform(-0.12, 0.12, len(s)),
                   color=COLORS[c], marker=MARKERS[c], s=34, alpha=0.75, linewidths=0, label=LABELS[c])
    if np.isfinite(result["estimate"]):
        # Within-participant model slope, drawn through the overall mean.
        xs = np.array([d[x].min(), d[x].max()])
        ax.plot(xs * scale, d[y].mean() + result["estimate"] * (xs - d[x].mean()), color="#191919", linewidth=1.6)
        step = 0.1 if scale == 100 else 1
        subtitle = f"{result['estimate'] * step:+.2f} points per {unit}, Holm p = {result['p_holm']:.3f}"
    else:
        subtitle = "not testable (no variation)"
    ax.set_title(f"{NAMES[y]}\n{subtitle}", fontsize=10)
    ax.set(xlabel=NAMES[x] + (" (%)" if scale == 100 else ""), ylabel="Rating (1-7)", ylim=(0.5, 7.5), yticks=range(1, 8))
    ax.grid(alpha=0.25)


def plot_h3(cells, results, n, path):
    fig, axes = plt.subplots(2, 2, figsize=(10, 8), layout="constrained")
    for row, x in zip(axes, ("success", "first_try")):
        for ax, y in zip(row, ("trust", "satisfaction")):
            t = results["H3"]
            r = t[(t.outcome == y) & (t.effect == f"per unit: {NAMES[x]}")].iloc[0]
            scatter_panel(ax, cells, x, y, CONDITIONS, r, "10% more success", scale=100)
    fig.legend(*axes[0, 0].get_legend_handles_labels(), loc="outside lower center", ncols=4, frameon=False)
    fig.suptitle(f"H3: robot success and ratings (n = {n}; one point per participant and condition)\n"
                 "Line: within-participant trend, adjusted for difficulty and trial order")
    save(fig, path)


def plot_rq2(cells, results, n, path):
    d = cells[cells.condition.isin(CLARIFYING)].dropna(subset=["clarifications"])
    if d.empty:
        return
    fig, axes = plt.subplots(2, 2, figsize=(10, 8), layout="constrained")
    for ax, y in zip(axes.flat, ("trust", "satisfaction", "likeability", "frustration")):
        r = results["RQ2_clarifications"].set_index("outcome").loc[y]
        scatter_panel(ax, d, "clarifications", y, CLARIFYING, r, "extra clarification")
    fig.legend(*axes[0, 0].get_legend_handles_labels(), loc="outside lower center", ncols=3, frameon=False)
    fig.suptitle(f"RQ2: repeated clarification and ratings (n = {n})\n"
                 "Line: within-participant trend, adjusted for condition, difficulty and trial order")
    save(fig, path)


def theme_table(reasons):
    """Number of participants whose reasons mention each theme, per condition."""
    if reasons.empty:
        return pd.DataFrame()
    per_person = reasons.groupby(["participant", "condition"])[list(THEMES)].any()
    return per_person.groupby("condition").sum().reindex(CONDITIONS).fillna(0).astype(int).T


def plot_themes(themes, n, path):
    fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
    ax.imshow(themes, cmap="Blues", vmin=0, vmax=n, aspect="auto")
    for (i, j), v in np.ndenumerate(themes.to_numpy()):
        ax.text(j, i, v, ha="center", va="center", color="white" if v > 0.6 * n else "#191919")
    ax.set_xticks(range(len(CONDITIONS)), [LABELS[c] for c in themes.columns])
    ax.set_yticks(range(len(themes)), themes.index)
    ax.set_title(f"Reasons given for ratings: participants mentioning each theme (of {n})")
    save(fig, path)


# --- Report ---

def fmt(v, digits=2):
    return "n/a" if pd.isna(v) else f"{v:.{digits}f}"


def fmt_p(p):
    return "n/a" if pd.isna(p) else "<.001" if p < 0.001 else f"{p:.3f}"


def markdown(header, rows):
    return "\n".join(["| " + " | ".join(header) + " |", "|" + " --- |" * len(header),
                      *("| " + " | ".join(str(c) for c in r) + " |" for r in rows)])


def effects_markdown(table):
    rows = [[NAMES[r.outcome], r.effect, f"{fmt(r.estimate)} [{fmt(r.low)}, {fmt(r.high)}]", fmt_p(r.p), fmt_p(r.p_holm),
             f"{fmt(r.unweighted)} ({fmt_p(r.unweighted_p)})", f"{fmt(r.raw)} ({fmt_p(r.raw_p)})"]
            for r in table.itertuples()]
    return markdown(["Outcome", "Effect", "Adjusted + weighted [95% CI]", "p", "Holm p",
                     "Adjusted only (p)", "Raw (p)"], rows)


def verdict_lines(results, cells):
    lines = []
    for h in ("H1", "H2", "H3"):
        table, v = results[h], verdict(results[h])
        good = table[(table.p_holm < ALPHA) & (table.estimate > 0)]
        bad = table[(table.p_holm < ALPHA) & (table.estimate < 0)]
        leaning = int((table.estimate > 0).sum())
        detail = (f"{len(good)} of {len(table)} comparisons significantly in the predicted direction, "
                  f"{len(bad)} significantly opposite, {leaning} leaning as predicted.")
        if h == "H3" and len(good):
            control = results["H3_control"].loc[good.index]
            kept = int(((control.p_holm < ALPHA) & (control.estimate > 0)).sum())
            detail += f" {kept} of those {len(good)} remain after also controlling for condition."
            if not kept and v == "SUPPORTED":
                v = "PARTIALLY SUPPORTED"
        for word, part in (("Supporting", good), ("Opposite", bad)):
            if len(part):
                detail += f" {word}: " + "; ".join(f"{NAMES[r.outcome]} ({r.effect})" for r in part.itertuples()) + "."
        disagree = ((table.p < ALPHA) != (table.raw_p < ALPHA)) | (np.sign(table.estimate) != np.sign(table.raw))
        disagree &= table.estimate.notna()
        if disagree.any():
            detail += f" Adjusted and raw results differ in sign or in p < .05 for {int(disagree.sum())} comparison(s); see table."
        if h == "H3":
            failed = cells[cells.success < 1]
            detail += (f" Final success was below 100% in only {len(failed)} of {cells.success.notna().sum()} "
                       f"participant-condition cells ({failed.participant.nunique()} participants), "
                       "so those few cells drive its estimates.")
        if h == "H2":
            both = cells[cells.condition.isin(["pointing", "verbal"])].success.dropna()
            if len(both) and both.nunique() == 1:
                detail += (f" Final success was {both.iloc[0]:.0%} for every participant in both conditions, "
                           "so it cannot distinguish them.")
        lines.append((h, v, detail))
    return lines


def write_report(path, results, ins, cells, reasons, themes, log, verdicts):
    n = cells.participant.nunique()
    claims = {"H1": "Combined clarification gives higher trust and satisfaction",
              "H2": "Pointing beats verbal on success, trust and satisfaction",
              "H3": "Higher robot success goes with higher trust and satisfaction"}
    desc = []
    for c in CONDITIONS:
        d = cells[cells.condition == c]
        desc.append([LABELS[c], *(f"{fmt(d[r].mean())} ({fmt(d[r].std())})" for r in RATINGS),
                     *(("n/a" if d[k].isna().all() else f"{d[k].mean():.0%}") for k in ("success", "first_try")),
                     fmt(d.attempts.mean()), fmt(d.clarifications.mean()), fmt(d.n_words.mean(), 1), fmt(d.difficulty.mean())])
    flags = ins.groupby("condition")[list(INSTRUCTION_FLAGS)].sum().reindex(CONDITIONS).fillna(0).astype(int)
    people = ins[ins.pointing_not_understood].participant.nunique()
    reduced = int((reasons.weight < 1).sum()) if len(reasons) else 0
    text = f"""# Study results (n = {n}, {len(ins)} instructions)

Generated by `analysis/analyze_study.py`. Re-run it after adding sessions; do not edit this file.

## Do the data support the hypotheses?

{markdown(["Hypothesis", "Verdict", "Why"], [[f"**{h}**: {claims[h]}", f"**{v}**", d] for h, v, d in verdicts])}

In every table below, *Raw* ignores difficulty, trial order and weights. For H1 and H2 it is a paired permutation test;
for H3 and RQ2 it is a within-participant slope that also ignores condition. *n/a* means no variation to test.

"Not supported" means no reliable evidence for the hypothesis, **not** proof of no effect. With n = {n}, a simple
paired comparison has 80% power only for effects of about d = {fmt(smallest_detectable(n), 1)} or larger
(0.8 is usually called large), before correcting for multiple tests.

## Means by condition

Ratings are mean (SD). Each participant counts equally.

{markdown(["Condition", *(NAMES[r] for r in RATINGS), "Final success", "First-attempt success", "Attempts", "Clarifications", "Words", "Difficulty"], desc)}

## RQ1: does the clarification strategy matter?

Friedman test across all four conditions, raw ratings, participants with all four ratings:

{markdown(["Rating", "n", "chi2(3)", "p", "Holm p"], [[NAMES[r.outcome], r.n, fmt(r.chi2), fmt_p(r.p), fmt_p(r.p_holm)] for r in results["RQ1_omnibus"].itertuples()])}

### H1: combined against each other condition

{effects_markdown(results["H1"])}

### H2: pointing against verbal

Success rows are on a 0-1 scale (0.10 = 10 percentage points).

{effects_markdown(results["H2"])}

### H3: success rate and ratings

Effects are rating points for going from 0% to 100% success, comparing each participant with themselves.

{effects_markdown(results["H3"])}

The same, also controlling for condition. Success and condition overlap (the robot mostly failed when it did not
clarify), so this asks whether success matters beyond which condition it was:

{effects_markdown(results["H3_control"])}

## RQ2: repeated clarifications and attempts

**The survey did not ask about perceived competence or willingness to continue.** Trust is the closest stand-in for
competence and likeability for willingness to continue; treat both as proxies. The number of clarifications was not
randomly assigned either, so these are associations, not causes.

One more clarification per instruction (pointing, verbal and combined only; controls for condition):

{effects_markdown(results["RQ2_clarifications"])}

One more attempt per instruction (all conditions; controls for condition):

{effects_markdown(results["RQ2_attempts"])}

## Notes

Participants whose stated reasons mention each theme (keyword matching; check `coded_reasons.csv` before quoting):

{markdown(["Theme", *(LABELS[c] for c in CONDITIONS)], [[i, *r] for i, r in zip(themes.index, themes.to_numpy())]) if len(themes) else "No numbered reasons recorded."}

Instructions flagged from researcher notes (blank notes count as not flagged):

{markdown(["Condition", *(f.replace("_", " ") for f in INSTRUCTION_FLAGS)], [[LABELS[c], *flags.loc[c]] for c in CONDITIONS])}

{people} of {n} participants had a note about trouble understanding the pointing. Those ratings keep full weight, because
being hard to understand is a property of the pointing condition, not noise.

## How differences between participants were handled

- **Rating style:** every model compares participants with themselves (one intercept per participant).
- **Difficulty and length:** models adjust for wording-based difficulty (length, objects mentioned, spatial requirements)
  and for trial order.
- **Reasons:** a rating counts {REDUCED_WEIGHT} when its stated reason is about the task rather than the robot's clarification, and all of a
  participant's ratings count {REDUCED_WEIGHT} if notes say they may have misunderstood the scale. {reduced} of {len(reasons)} ratings with a
  reason were reduced (the two reductions multiply). The rules never look at the rating. {REDUCED_WEIGHT} is a judgement call, so each table also shows
  unweighted and raw results.
- **Verdicts** use the adjusted + weighted results with Holm correction within each hypothesis (two-sided, alpha = {ALPHA}).

## Sessions

{markdown(["Participant", "Group", "Use", "Remark"], log.to_numpy().tolist())}
"""
    path.write_text(text, encoding="utf-8")


def run(data_dir, out_dir, include_pilot=False):
    ins, cells, reasons, log = load(data_dir, include_pilot)
    results = analyse(cells)
    themes = theme_table(reasons)
    verdicts = verdict_lines(results, cells)
    n = cells.participant.nunique()
    out_dir.mkdir(parents=True, exist_ok=True)
    plot_ratings(cells, n, out_dir / "fig1_ratings.png")
    plot_performance(cells, n, out_dir / "fig2_performance.png")
    plot_effects(results, n, out_dir / "fig3_h1_h2_effects.png")
    plot_h3(cells, results, n, out_dir / "fig4_h3_success.png")
    plot_rq2(cells, results, n, out_dir / "fig5_rq2_clarifications.png")
    if len(themes):
        plot_themes(themes, n, out_dir / "fig6_reasons.png")
    ins.to_csv(out_dir / "coded_instructions.csv", index=False)
    reasons.to_csv(out_dir / "coded_reasons.csv", index=False)
    cells.to_csv(out_dir / "condition_summary.csv", index=False)
    pd.concat(results, names=["analysis"]).reset_index(level=0).to_csv(out_dir / "statistics.csv", index=False)
    write_report(out_dir / "report.md", results, ins, cells, reasons, themes, log, verdicts)
    return results, cells, log, verdicts


def main():
    parser = argparse.ArgumentParser(description="Analyse the clarification study.")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "study_data")
    parser.add_argument("--out-dir", type=Path, help="default: analysis_results/ (or analysis_results/with_pilot/)")
    parser.add_argument("--include-pilot", action="store_true", help="also use sessions whose code starts with 'pilot'")
    args = parser.parse_args()
    out = args.out_dir or ROOT / "analysis_results" / ("with_pilot" if args.include_pilot else "")
    _, cells, log, verdicts = run(args.data_dir, out, args.include_pilot)
    print(log.to_string(index=False))
    print(f"\nParticipants analysed: {cells.participant.nunique()}\n")
    for h, v, detail in verdicts:
        print(f"{h}: {v}\n    {detail}")
    print(f"\nReport and figures: {out}")


if __name__ == "__main__":
    main()
