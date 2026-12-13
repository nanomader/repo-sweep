"""One response contract for both agents and one offline report for both schedules."""

import base64
import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
from string import Template

SEVERITY = ("critical", "high", "medium")
FIELDS = ("title", "impact", "trigger", "expected", "actual", "evidence", "reason", "fix", "test")
TEXT = {"type": "string"}


def array(item):
    return {"type": "array", "items": item}


def record(**fields):
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


SCHEMA = record(
    reviews=array(record(repo=TEXT, summary=TEXT, gaps=array(TEXT), skills=array(TEXT), requires=array(TEXT))),
    findings=array(record(severity=dict(TEXT, enum=list(SEVERITY)), confidence=dict(TEXT, enum=["high", "medium"]),
                          locations=array(TEXT), **dict.fromkeys(FIELDS, TEXT))),
)


def safe_path(name):
    return all(part not in ("", ".", "..", ".git") for part in name.split("/"))


def check(value, schema):
    if schema["type"] == "object":
        if not isinstance(value, dict) or set(value) != set(schema["required"]):
            raise ValueError("Missing or unexpected review fields")
        for key, spec in schema["properties"].items():
            check(value[key], spec)
    elif schema["type"] == "array":
        if not isinstance(value, list):
            raise ValueError("Expected a list in the review")
        for item in value:
            check(item, schema["items"])
    elif not isinstance(value, str) or not value.strip() or value not in schema.get("enum", [value]):
        raise ValueError("Missing or invalid review text")


def location(ref, inventory, workspace):
    match = re.fullmatch(r"(r[0-9]+)/(current|before)/(.+):([1-9][0-9]*)", ref)
    if not match:
        raise ValueError("Invalid source citation")
    rid, side, name, line = match.groups()
    if rid not in inventory or not safe_path(name):
        raise ValueError("Unknown source citation")
    path = workspace / rid / side / name
    row = inventory[rid]
    commit = row.get("head" if side == "current" else "base")
    if not path.is_file() or not commit:
        raise ValueError("Cited file missing from the reviewed revision")
    with path.open("rb") as source:
        number = int(line)
        if not any(i == number for i, _ in enumerate(source, 1)):
            raise ValueError("Cited line missing from the reviewed revision")
    return f"{row['name']}@{commit} {name}:{line}"


def validate(data, inventory, skills, workspace):
    check(data, SCHEMA)
    reviews = {}
    for review in data["reviews"]:
        rid = review["repo"]
        if rid not in inventory or rid in reviews:
            raise ValueError("Unknown or duplicate checkout in review")
        if set(review["skills"]) - skills.keys() or set(review["requires"]) - inventory.keys():
            raise ValueError("Unknown skill or repository dependency")
        reviews[rid] = review
    for rid, row in inventory.items():
        review = reviews.setdefault(rid, dict(summary="No review returned", gaps=["Missing review"], skills=[], requires=[]))
        if row.get("error"):
            review["gaps"].append(row["error"])
        for name in review["skills"]:
            if not skills[name]:
                review["gaps"].append(f"Required guidance unavailable from {name}")
    findings = []
    for finding in data["findings"]:
        refs = finding["locations"]
        affected = {ref.split("/", 1)[0] for ref in refs}
        if not refs or affected - inventory.keys():
            raise ValueError("Cannot identify the checkout for a finding. Review needs a retry.")
        try:
            finding["locations"] = [location(ref, inventory, workspace) for ref in refs]
        except ValueError as error:
            for rid in affected:
                reviews[rid]["gaps"].append(f"Discarded a finding. {error}.")
            continue
        findings.append(finding)
    # Propagate only dependencies the reviewer marked as necessary, including chains.
    blocked = {rid for rid, review in reviews.items() if review["gaps"]}
    while True:
        pending = {rid for rid, review in reviews.items() if blocked.intersection(review["requires"])} - blocked
        if not pending:
            break
        for rid in pending:
            missing = sorted(blocked.intersection(reviews[rid]["requires"]))
            reviews[rid]["gaps"].append("Required review incomplete for " + ", ".join(missing))
        blocked.update(pending)
    return reviews, sorted(findings, key=lambda f: SEVERITY.index(f["severity"]))


def brief(finding):
    lines = [finding["title"], f"Severity: {finding['severity']}", *finding["locations"]]
    for key in ("trigger", "expected", "actual", "evidence", "impact", "confidence", "reason", "fix", "test"):
        lines.append(f"{key.title()}: {finding[key]}")
    return "\n".join(lines)


def card(i, finding):
    f = {k: escape(v) for k, v in finding.items() if isinstance(v, str)}
    return f"""<article>
    <div class="row"><label><input type="checkbox" aria-label="Select finding {i}"> {i:02}</label>
    <span class="{f['severity']}">{f['severity']}</span>
    <span>{f['confidence']} confidence</span><button>Copy brief</button></div>
    <h2>{f['title']}</h2><p>{f['impact']}</p><code>{escape(finding['locations'][0])}</code>
    <p class="reason">{f['reason']}</p>
    <details><summary>Evidence and proposed fix</summary><pre>{escape(brief(finding))}</pre></details>
    </article>"""


def save(run, inventory, skills, reviews, findings, gaps, schedule):
    complete = {rid for rid, row in reviews.items() if not row["gaps"]}
    partial = bool(gaps) or len(complete) != len(inventory)
    notes = []
    for rid, info in inventory.items():
        review = reviews.get(rid, {})
        lines = [f"{rid} · {info['name']} ({info['branch']})", "HEAD " + info["head"]]
        if "start" in info:
            lines.append("Starting revision " + info["start"])
        if info.get("fallback"):
            lines.append(info["fallback"])
        if info.get("omitted"):
            lines.append(f"{info['omitted']} entries excluded from text snapshots")
        lines.append(review.get("summary", "Review unavailable"))
        if review.get("skills"):
            lines.append("Applicable guidance from " + ", ".join(review["skills"]))
        if rid not in complete:
            lines.append("Retry needed" if schedule == "daily" else "Incomplete")
            lines.extend(review.get("gaps", [info.get("error", "See coverage gaps")]))
        note = "\n".join(lines)
        (run / (rid + ".md")).write_text(note + "\n", encoding="utf-8")
        notes.append(f"<pre>{escape(note)}</pre>")
    for name, revision in skills.items():
        used = any(name in review["skills"] for review in reviews.values())
        status = (revision or "unavailable") if used else "skipped"
        notes.append(f"<div>{escape(name)} · {escape(status)}</div>")
    cards = "".join(card(i, f) for i, f in enumerate(findings, 1))
    if not cards:
        cards = "<p>No verified findings in the work completed.</p>"
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    script = template.split("<script>")[1].split("</script>")[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    html = Template(template).substitute(
        schedule=schedule.capitalize(), count=len(findings), noun="finding" if len(findings) == 1 else "findings",
        checkout="checkout" if len(inventory) == 1 else "checkouts", status="Partial" if partial else "Complete",
        done=len(complete), total=len(inventory), expanded="open" if partial else "",
        gaps="".join(f"<p>{escape(reason)}</p>" for reason in gaps),
        notes="".join(notes), cards=cards, digest=digest,
    )
    results = dict(reviews=reviews, findings=findings, gaps=gaps, skills=skills)
    (run / "review.json").write_text(json.dumps(results, indent=2))
    temp = run / "report.tmp"
    with temp.open("w", encoding="utf-8") as out:
        out.write(html)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(run / "report.html")
    return complete
