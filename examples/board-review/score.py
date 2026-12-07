"""Unblind sealed runs, verify artifacts and score each version against the same twelve cases."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path

DOMAINS = ("bom", "pins", "erc", "drc", "simulation")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def ratio(k, n):
    return k/n if n else None


def classify(expected, observed):
    if observed is None:
        return "unknown_positive" if expected else "unknown_negative"
    if type(observed) is not bool:
        raise ValueError("A prediction must be true, false or null")
    return ("TP" if observed else "FN") if expected else ("FP" if observed else "TN")


def totals(counts):
    row = {name: counts[name] for name in ("TP","FP","FN","TN","unknown_positive","unknown_negative")}
    positive = row["TP"] + row["FN"] + row["unknown_positive"]
    negative = row["TN"] + row["FP"] + row["unknown_negative"]
    return {**row, "positive":positive, "negative":negative, "n":positive+negative,
            "FPR_classified":ratio(row["FP"], negative-row["unknown_negative"]),
            "FNR_classified":ratio(row["FN"], positive-row["unknown_positive"]),
            "FPR_worst_case":ratio(row["FP"]+row["unknown_negative"], negative),
            "FNR_worst_case":ratio(row["FN"]+row["unknown_positive"], positive)}


def score_run(directory, sealed, labels):
    path = directory/"predictions.json"
    sha = digest(path)
    if sha != (directory/"predictions.sha256").read_text().strip():
        raise ValueError("Predictions changed after sealing")
    run = load(path)
    if (run["tickets_sha256"] != sealed["tickets_sha256"]
            or run["environment_sha256"] != digest(directory/"environment.json")
            or set(run["jobs"]) != set(labels)):
        raise ValueError("Different ticket set or review environment")
    detail = []
    domains = {key:Counter() for key in DOMAINS}
    tickets = Counter()
    for job, label in sorted(labels.items()):
        result = run["jobs"][job]
        truth = set(label["positive"])
        if truth-set(DOMAINS) or set(result["calls"]) != set(DOMAINS):
            raise ValueError("Unexpected domain")
        calls = result["calls"]
        observed = any(v is True for v in calls.values()) or (None if None in calls.values() else False)
        disposition = classify(bool(truth), observed)
        tickets[disposition] += 1
        raw = None
        if "report" in result:
            report = (directory/result["report"]).resolve()
            if not report.is_relative_to(directory.resolve()) or digest(report) != result["report_sha256"]:
                raise ValueError(f"Revision report changed for {job}")
            raw = load(report)
        summary = {}
        if raw:
            review = raw["review"]
            for domain in ("erc","drc"):
                d = review[domain]
                if d["status"] == "compared":
                    summary[domain] = {k:d[k] for k in ("baseline","candidate","retained")}
                    summary[domain]["new_rules"] = sorted({f["rule"] for f in d["added"]})
                    summary[domain]["resolved_rules"] = sorted({f["rule"] for f in d["resolved"]})
            if review["simulation"]["status"] == "compared":
                summary["volts"] = [review["simulation"][key]["voltage_v"] for key in ("baseline","candidate")]
            summary["parts"] = raw["delta"]["component_changes"]
            summary["pads"] = raw["delta"]["pin_changes"]
        classes = {key:classify(key in truth, calls[key]) for key in DOMAINS}
        for key, verdict in classes.items():
            domains[key][verdict] += 1
        detail.append({"id":job, "source":label["source"], "intervention":label["intervention"],
                       "expected":sorted(truth), "observed":[k for k in DOMAINS if calls[k] is True],
                       "ticket":disposition,"domains":classes,"evidence":summary,"error":result.get("error"),
                       "report":result.get("report")})
    return {"version":run["version"],"predictions_sha256":sha,"tickets":totals(tickets),
            "fields":totals(sum(domains.values(), Counter())),
            "by_domain":{k:totals(c) for k,c in domains.items()},"work_orders":detail}


def score(round_dir, run_dirs, output):
    sealed = load(round_dir/"commitment.json")
    key = round_dir/"sealed/labels.json"
    manifest = round_dir/"inbox/tickets.json"
    if digest(key) != sealed["labels_sha256"] or digest(manifest) != sealed["tickets_sha256"]:
        raise ValueError("Broken ground-truth or input commitment")
    labels = load(key)
    sources = {t["id"]: t["source"] for t in load(manifest)}
    if {k:v["source"] for k,v in labels.items()} != sources or len(labels) != sealed["jobs"]:
        raise ValueError("Labels do not match the anonymized inputs")
    runs = [score_run(r, sealed, labels) for r in run_dirs]
    if len({r["version"] for r in runs}) != len(runs):
        raise ValueError("Each version must have a distinct score")
    output.mkdir(parents=True, exist_ok=False)
    (output/"score.json").write_text(json.dumps({"commitment":sealed,"runs":runs},indent=2,ensure_ascii=False)+"\n",
                                     encoding="utf-8")
    with (output/"tickets.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["version","ticket","board","intervention","expected","observed","ticket_result",*DOMAINS,
                         "baseline_V","candidate_V","revision_report"])
        for run, directory in zip(runs, run_dirs):
            for case in run["work_orders"]:
                evidence = str(directory/case["report"]) if case["report"] else ""
                writer.writerow([run["version"],case["id"],case["source"],case["intervention"],
                                 " ".join(case["expected"])," ".join(case["observed"]),case["ticket"],
                                 *(case["domains"][k] for k in DOMAINS),*case["evidence"].get("volts",["",""]),evidence])
            print(json.dumps({k:run[k] for k in ("version","tickets","fields","by_domain")},ensure_ascii=True))


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round",type=Path)
    parser.add_argument("runs",nargs="+",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    score(args.round,args.runs,args.output)
