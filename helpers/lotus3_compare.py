"""
Compare two LotuS3 runs of the same project.

A "run" is any subfolder of seq_processed/<folder>/lotus2_report/ that holds
an OTU.txt and a hiera_BLAST.txt (it does not need to exist in the
database, e.g. a manual run with a different reference database).

OTUs are matched between runs by their exact sequence in OTU.fna, so the
comparison still works when the runs clustered differently. When only the
reference database changed, every OTU matches and the counts are
identical, so all differences are taxonomy assignments.

Results are saved under
seq_processed/<folder>/lotus3_comparisons/<YYYY-mm-dd-HH-MM-SS>-Compare-<A>-<B>/
"""

import csv
import datetime
import json
import logging
import os
from collections import Counter

logger = logging.getLogger("my_app_logger")

SEQ_PROCESSED_DIR = "seq_processed"
RUNS_SUBDIR = "lotus2_report"
COMPARISONS_SUBDIR = "lotus3_comparisons"

# Values LotuS writes into hiera_BLAST.txt when a rank is not assigned
UNASSIGNED_VALUES = {"", "?", "NA", "na", "unassigned"}

# Levels used for community-composition comparisons
COMPOSITION_LEVELS = ["Phylum", "Family", "Genus", "Species"]
TOP_SHIFTS = 20
TOP_CHANGED_OTUS_ON_PAGE = 100

# LotuS command-line flags worth showing side by side
SHOWN_FLAGS = [
    "-refDB",
    "-tax4refDB",
    "-amplicon_type",
    "-LCA_idthresh",
    "-tax_group",
    "-taxAligner",
    "-clustering",
    "-id",
    "-derepMin",
    "-sdmopt",
]


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------


def _is_run_dir(path):
    return os.path.isfile(os.path.join(path, "OTU.txt")) and os.path.isfile(
        os.path.join(path, "hiera_BLAST.txt")
    )


def list_runs(folder, base_dir=SEQ_PROCESSED_DIR):
    """Names of the run subfolders of <folder>/lotus2_report, sorted."""
    runs_root = os.path.join(base_dir, folder, RUNS_SUBDIR)
    if not os.path.isdir(runs_root):
        return []
    return sorted(
        name
        for name in os.listdir(runs_root)
        if _is_run_dir(os.path.join(runs_root, name))
    )


def list_project_folders(base_dir=SEQ_PROCESSED_DIR):
    """
    seq_processed subfolders that have at least two runs (so they can be
    compared), as {folder: [run names]}.
    """
    found = {}
    if not os.path.isdir(base_dir):
        return found
    for folder in sorted(os.listdir(base_dir), reverse=True):
        if not os.path.isdir(os.path.join(base_dir, folder)):
            continue
        runs = list_runs(folder, base_dir)
        if len(runs) >= 2:
            found[folder] = runs
    return found


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------


def _read_tsv(path):
    with open(path, newline="") as fh:
        return list(csv.reader(fh, delimiter="\t"))


def _read_fasta(path):
    seqs = {}
    if not os.path.isfile(path):
        return seqs
    name, parts = None, []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            if line.startswith(">"):
                if name is not None:
                    seqs[name] = "".join(parts).upper()
                name = line[1:].split()[0].split(";")[0]
                parts = []
            else:
                parts.append(line)
    if name is not None:
        seqs[name] = "".join(parts).upper()
    return seqs


def _read_run_info(run_dir):
    """LotuS version and selected command-line flags from the run log."""
    info = {"version": None, "flags": {}}
    schema = os.path.join(run_dir, "LotuS_output_schema_version.txt")
    if os.path.isfile(schema):
        with open(schema) as fh:
            for line in fh:
                if line.startswith("LotuS_version"):
                    info["version"] = line.split(None, 1)[1].strip()
                elif line.startswith("Generated"):
                    info["generated"] = line.split(None, 1)[1].strip()

    log = os.path.join(run_dir, "LotuSLogS", "LotuS_run.log")
    if not os.path.isfile(log):
        return info
    tokens = []
    in_command = False
    with open(log, errors="replace") as fh:
        for i, line in enumerate(fh):
            stripped = line.strip()
            if info["version"] is None and " LotuS 3" in line:
                info["version"] = stripped.split(None, 1)[-1]
            if stripped == "COMMAND":
                in_command = True
                continue
            if in_command:
                if stripped.startswith("----"):
                    break
                tokens.extend(stripped.split())
            if i > 200:
                break
    for idx, tok in enumerate(tokens):
        if tok in SHOWN_FLAGS and idx + 1 < len(tokens):
            value = tokens[idx + 1]
            if tok in ("-refDB", "-tax4refDB", "-sdmopt"):
                value = os.path.basename(value)
            info["flags"][tok] = value
    return info


def load_run(run_dir):
    otu_rows = _read_tsv(os.path.join(run_dir, "OTU.txt"))
    samples = otu_rows[0][1:]
    counts = {}
    for row in otu_rows[1:]:
        if not row:
            continue
        counts[row[0]] = [float(x) if x else 0.0 for x in row[1:]]

    tax_rows = _read_tsv(os.path.join(run_dir, "hiera_BLAST.txt"))
    ranks = tax_rows[0][1:]
    taxonomy = {}
    for row in tax_rows[1:]:
        if not row:
            continue
        values = row[1:] + [""] * (len(ranks) - len(row[1:]))
        taxonomy[row[0]] = [
            "" if v.strip() in UNASSIGNED_VALUES else v.strip()
            for v in values[: len(ranks)]
        ]

    return {
        "samples": samples,
        "counts": counts,
        "ranks": ranks,
        "taxonomy": taxonomy,
        "sequences": _read_fasta(os.path.join(run_dir, "OTU.fna")),
        "info": _read_run_info(run_dir),
    }


# --------------------------------------------------------------------------
# Comparison
# --------------------------------------------------------------------------


def _pct(part, whole):
    return round(100.0 * part / whole, 2) if whole else 0.0


def _lineage(run, otu):
    return run["taxonomy"].get(otu, [""] * len(run["ranks"]))


def _match_otus(a, b):
    """
    Pairs (otu_a, otu_b) of the same OTU in both runs. Matched by exact
    sequence when both runs have OTU.fna, otherwise by OTU id.
    """
    if a["sequences"] and b["sequences"]:
        by_seq_b = {}
        for otu, seq in b["sequences"].items():
            by_seq_b.setdefault(seq, otu)
        pairs = []
        for otu, seq in a["sequences"].items():
            if otu in a["counts"] and seq in by_seq_b:
                if by_seq_b[seq] in b["counts"]:
                    pairs.append((otu, by_seq_b[seq]))
        return pairs, "sequence"
    shared = [o for o in a["counts"] if o in b["counts"]]
    return [(o, o) for o in shared], "OTU id"


def _composition(run, rank_idx):
    """{sample: {taxon: relative abundance}} at one rank (all OTUs)."""
    samples = run["samples"]
    per_sample = [Counter() for _ in samples]
    for otu, values in run["counts"].items():
        taxon = _lineage(run, otu)[rank_idx] or "unassigned"
        for i, x in enumerate(values):
            if x:
                per_sample[i][taxon] += x
    result = {}
    for s, c in zip(samples, per_sample):
        total = sum(c.values())
        result[s] = {k: v / total for k, v in c.items()} if total else {}
    return result


def _pooled(run, rank_idx):
    totals = Counter()
    for otu, values in run["counts"].items():
        taxon = _lineage(run, otu)[rank_idx] or "unassigned"
        totals[taxon] += sum(values)
    grand = sum(totals.values())
    return {k: v / grand for k, v in totals.items()} if grand else {}


def _bray_curtis(x, y):
    keys = set(x) | set(y)
    return sum(abs(x.get(k, 0.0) - y.get(k, 0.0)) for k in keys) / 2.0


def compare_runs(dir_a, dir_b, name_a, name_b):
    a = load_run(dir_a)
    b = load_run(dir_b)

    ranks = [r for r in a["ranks"] if r in b["ranks"]]
    idx_a = {r: a["ranks"].index(r) for r in ranks}
    idx_b = {r: b["ranks"].index(r) for r in ranks}

    def lin_a(otu):
        full = _lineage(a, otu)
        return [full[idx_a[r]] for r in ranks]

    def lin_b(otu):
        full = _lineage(b, otu)
        return [full[idx_b[r]] for r in ranks]

    reads_a = {o: sum(v) for o, v in a["counts"].items()}
    reads_b = {o: sum(v) for o, v in b["counts"].items()}
    total_a = sum(reads_a.values())
    total_b = sum(reads_b.values())

    # ---- overview of each run --------------------------------------------
    runs = []
    for name, run, reads, total in (
        (name_a, a, reads_a, total_a),
        (name_b, b, reads_b, total_b),
    ):
        runs.append(
            {
                "name": name,
                "version": run["info"].get("version"),
                "generated": run["info"].get("generated"),
                "flags": run["info"]["flags"],
                "otus": len(run["counts"]),
                "samples": len(run["samples"]),
                "reads": int(total),
            }
        )
    flag_names = [
        f
        for f in SHOWN_FLAGS
        if f in runs[0]["flags"] or f in runs[1]["flags"]
    ]

    # ---- OTU matching -----------------------------------------------------
    pairs, matched_by = _match_otus(a, b)
    matched_a = {p[0] for p in pairs}
    matched_b = {p[1] for p in pairs}
    shared_samples = [s for s in a["samples"] if s in b["samples"]]

    identical_counts = (
        len(pairs) == len(a["counts"]) == len(b["counts"])
        and a["samples"] == b["samples"]
        and all(a["counts"][x] == b["counts"][y] for x, y in pairs)
    )

    matching = {
        "matched_by": matched_by,
        "matched_otus": len(pairs),
        "only_a_otus": len(a["counts"]) - len(matched_a),
        "only_b_otus": len(b["counts"]) - len(matched_b),
        "matched_reads_pct_a": _pct(
            sum(reads_a[o] for o in matched_a), total_a
        ),
        "matched_reads_pct_b": _pct(
            sum(reads_b[o] for o in matched_b), total_b
        ),
        "identical_counts": identical_counts,
        "shared_samples": len(shared_samples),
        "only_a_samples": [s for s in a["samples"] if s not in b["samples"]],
        "only_b_samples": [s for s in b["samples"] if s not in a["samples"]],
    }

    # ---- assignment rate per rank (all OTUs of each run) -------------------
    assignment = []
    for r in ranks:
        row = {"rank": r}
        for key, run, reads, total, idx in (
            ("a", a, reads_a, total_a, idx_a[r]),
            ("b", b, reads_b, total_b, idx_b[r]),
        ):
            assigned = [o for o in run["counts"] if _lineage(run, o)[idx]]
            row[f"otus_{key}"] = len(assigned)
            row[f"otus_pct_{key}"] = _pct(len(assigned), len(run["counts"]))
            row[f"reads_pct_{key}"] = _pct(
                sum(reads[o] for o in assigned), total
            )
        row["reads_pct_diff"] = round(
            row["reads_pct_b"] - row["reads_pct_a"], 2
        )
        assignment.append(row)

    # ---- per-rank changes on matched OTUs ---------------------------------
    categories = ["same", "changed", "gained", "lost", "both_unassigned"]
    matched_reads = sum(reads_a[x] for x, _ in pairs)
    changes = []
    for i, r in enumerate(ranks):
        otus = Counter()
        reads = Counter()
        for x, y in pairs:
            va, vb = lin_a(x)[i], lin_b(y)[i]
            if va and vb:
                cat = "same" if va == vb else "changed"
            elif vb:
                cat = "gained"
            elif va:
                cat = "lost"
            else:
                cat = "both_unassigned"
            otus[cat] += 1
            reads[cat] += reads_a[x]
        row = {"rank": r}
        for cat in categories:
            row[f"{cat}_otus"] = otus[cat]
            row[f"{cat}_reads_pct"] = _pct(reads[cat], matched_reads)
        changes.append(row)

    # ---- matched OTUs whose lineage differs -------------------------------
    changed_otus = []
    for x, y in pairs:
        la, lb = lin_a(x), lin_b(y)
        if la == lb:
            continue
        first = next(i for i in range(len(ranks)) if la[i] != lb[i])
        changed_otus.append(
            {
                "otu_a": x,
                "otu_b": y,
                "reads": int(reads_a[x]),
                "reads_pct": _pct(reads_a[x], total_a),
                "first_changed_rank": ranks[first],
                "lineage_a": la,
                "lineage_b": lb,
                "first_changed_index": first,
            }
        )
    changed_otus.sort(key=lambda d: -d["reads"])

    # ---- community composition --------------------------------------------
    composition = []
    for level in COMPOSITION_LEVELS:
        if level not in ranks:
            continue
        comp_a = _composition(a, idx_a[level])
        comp_b = _composition(b, idx_b[level])
        dists = sorted(
            (
                (_bray_curtis(comp_a[s], comp_b[s]), s)
                for s in shared_samples
                if comp_a.get(s) and comp_b.get(s)
            ),
            reverse=True,
        )
        values = [d for d, _ in dists]
        pooled_a = _pooled(a, idx_a[level])
        pooled_b = _pooled(b, idx_b[level])
        shifts = sorted(
            (
                {
                    "taxon": t,
                    "pct_a": round(100 * pooled_a.get(t, 0.0), 3),
                    "pct_b": round(100 * pooled_b.get(t, 0.0), 3),
                    "diff": round(
                        100 * (pooled_b.get(t, 0.0) - pooled_a.get(t, 0.0)),
                        3,
                    ),
                }
                for t in set(pooled_a) | set(pooled_b)
            ),
            key=lambda d: -abs(d["diff"]),
        )
        composition.append(
            {
                "level": level,
                "taxa_a": len([t for t in pooled_a if t != "unassigned"]),
                "taxa_b": len([t for t in pooled_b if t != "unassigned"]),
                "bc_mean": (
                    round(sum(values) / len(values), 4) if values else None
                ),
                "bc_median": (
                    round(sorted(values)[len(values) // 2], 4)
                    if values
                    else None
                ),
                "bc_max": round(values[0], 4) if values else None,
                "most_different_samples": [
                    {"sample": s, "bray_curtis": round(d, 4)}
                    for d, s in dists[:5]
                ],
                "top_shifts": [s for s in shifts if s["diff"] != 0][
                    :TOP_SHIFTS
                ],
            }
        )

    return {
        "run_a": name_a,
        "run_b": name_b,
        "runs": runs,
        "flag_names": flag_names,
        "ranks": ranks,
        "matching": matching,
        "assignment": assignment,
        "changes": changes,
        "changed_otus_total": len(changed_otus),
        "changed_otus_reads_pct": _pct(
            sum(c["reads"] for c in changed_otus), total_a
        ),
        "changed_otus": changed_otus,
        "composition": composition,
    }


# --------------------------------------------------------------------------
# Saving
# --------------------------------------------------------------------------


def comparison_dir_name(name_a, name_b, now=None):
    now = now or datetime.datetime.now()
    return f"{now.strftime('%Y-%m-%d-%H-%M-%S')}-Compare-{name_a}-{name_b}"


def save_comparison(folder, result, report_html, base_dir=SEQ_PROCESSED_DIR):
    """
    Write report.html, summary.json and changed_otus.tsv into a new
    lotus3_comparisons/<timestamp>-Compare-A-B folder. Returns its path.
    """
    out_dir = os.path.join(
        base_dir,
        folder,
        COMPARISONS_SUBDIR,
        comparison_dir_name(result["run_a"], result["run_b"]),
    )
    os.makedirs(out_dir, exist_ok=True)

    with open(os.path.join(out_dir, "report.html"), "w") as fh:
        fh.write(report_html)

    summary = {k: v for k, v in result.items() if k != "changed_otus"}
    with open(os.path.join(out_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=2)

    ranks = result["ranks"]
    with open(
        os.path.join(out_dir, "changed_otus.tsv"), "w", newline=""
    ) as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(
            ["OTU_A", "OTU_B", "reads", "reads_pct", "first_changed_rank"]
            + [f"A_{r}" for r in ranks]
            + [f"B_{r}" for r in ranks]
        )
        for c in result["changed_otus"]:
            w.writerow(
                [
                    c["otu_a"],
                    c["otu_b"],
                    c["reads"],
                    c["reads_pct"],
                    c["first_changed_rank"],
                ]
                + [v or "?" for v in c["lineage_a"]]
                + [v or "?" for v in c["lineage_b"]]
            )

    logger.info("Saved LotuS3 comparison to %s", out_dir)
    return out_dir


# --------------------------------------------------------------------------
# Previously saved comparisons
# --------------------------------------------------------------------------

# Files of a saved comparison that may be served
SAVED_FILES = ("report.html", "summary.json", "changed_otus.tsv")


def list_comparisons(folder, base_dir=SEQ_PROCESSED_DIR):
    """
    Saved comparisons of a project, newest first, as dicts with name,
    run_a, run_b and created (from the folder name's timestamp).
    """
    root = os.path.join(base_dir, folder, COMPARISONS_SUBDIR)
    if not os.path.isdir(root):
        return []
    found = []
    for name in sorted(os.listdir(root), reverse=True):
        path = os.path.join(root, name)
        if not os.path.isfile(os.path.join(path, "report.html")):
            continue
        entry = {"name": name, "run_a": None, "run_b": None}
        entry["created"] = name[:19] if len(name) >= 19 else None
        try:
            with open(os.path.join(path, "summary.json")) as fh:
                summary = json.load(fh)
            entry["run_a"] = summary.get("run_a")
            entry["run_b"] = summary.get("run_b")
        except (OSError, ValueError):
            pass
        found.append(entry)
    return found


def saved_file_path(folder, comparison, filename, base_dir=SEQ_PROCESSED_DIR):
    """
    Path of one file of a saved comparison, or None. Only names that
    exist on disk are accepted, so request values cannot escape the folder.
    """
    if filename not in SAVED_FILES:
        return None
    if folder not in os.listdir(base_dir):
        return None
    if comparison not in {
        c["name"] for c in list_comparisons(folder, base_dir)
    }:
        return None
    path = os.path.join(
        base_dir, folder, COMPARISONS_SUBDIR, comparison, filename
    )
    return path if os.path.isfile(path) else None
