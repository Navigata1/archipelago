#!/usr/bin/env python3
"""ARCHIPELAGO P3 — kickoff.

Consumes idea.lock.json + plan.lock.json and writes a mission-control-compatible
ops/mission/state.json with the additive `archipelago` block. A copy, not a translation:
plan.lock phases[] map 1:1 onto mission-control's phases[] shape (state-schema.md v1).

Usage:
  python3 scripts/kickoff.py --idea ops/mission/idea.lock.json --plan ops/mission/plan.lock.json \
      --repo Navigata1/archipelago --repo-path . --out ops/mission/state.json
Refuses to overwrite an existing state.json (missions are durable; use loop.py to advance).
"""
import argparse, hashlib, json, re, subprocess, sys, time
from datetime import datetime
from pathlib import Path

from validate_contracts import check, parse_json, schema_for

def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def project_path(root, name):
    if root is None:  # Legacy flags are relative to the caller's working directory.
        return Path(name)
    path = root / name
    if not path.is_relative_to(root) or path.resolve() != path:
        raise ValueError("verified kickoff requires project-local paths without symlinks or traversal")
    return path

def snapshot(root, name):
    path = project_path(root, name)
    if not path.is_file():
        raise ValueError(f"missing or non-regular input: {name}")
    return path.read_bytes()

def destinations(root, name):
    out = project_path(root, name)
    journal = out.parent / "journal.md"
    if out.exists() or out.is_symlink():
        sys.exit(f"refusing to overwrite existing mission state: {out} (the repo is the memory)")
    if journal.exists() or journal.is_symlink() or out == journal:
        sys.exit("refusing to overwrite a mission journal")
    return out, journal

def parse_preview(data):
    report = parse_json(data)
    if (not isinstance(report, dict) or set(report) != {"schemaVersion", "policyRevision", "verdict"}
            or type(report["schemaVersion"]) is not int or report["schemaVersion"] != 1
            or report["verdict"] not in ("ready", "warning")
            or not isinstance(report["policyRevision"], str)
            or not re.fullmatch("[0-9a-f]{64}", report["policyRevision"])):
        raise ValueError("invalid or blocked NBCLI preview")
    return report

def verify_preview(root, args, verdict, inputs):
    tool = Path(args.verify_preview)
    if not tool.is_absolute() or not tool.is_file():
        raise ValueError("--verify-preview requires an absolute path to a trusted nsb executable")
    if "policyRevision" not in verdict:
        raise ValueError("verified kickoff requires plan.verdict.policyRevision")
    report = verdict["nbcliReport"]
    for name in (report, args.handoff):
        if name is not None:
            if Path(name).is_absolute():
                raise ValueError("report and handoff must be project-relative")
            if any(root / name == root / seen for seen in inputs):
                raise ValueError("expected distinct locks, preview report and handoff")
            inputs[name] = snapshot(root, name)
    if args.handoff is not None and not inputs[args.handoff].strip():
        raise ValueError("empty handoff")
    saved = parse_preview(inputs[report])
    if saved["verdict"] != verdict["nbcli"] or saved["policyRevision"] != verdict["policyRevision"]:
        raise ValueError("saved preview disagrees with plan")
    result = subprocess.run([str(tool), "preview", "--json"], cwd=root, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=60, check=True)
    if parse_preview(result.stdout) != saved:
        raise ValueError("fresh preview disagrees with saved preview")
    evidence = {"verdict": saved["verdict"], "policyRevision": saved["policyRevision"],
                "report": report, "previewSha256": hashlib.sha256(result.stdout).hexdigest()}
    for label, name in (("idea", args.idea), ("plan", args.plan), ("report", report)):
        evidence[label + "Sha256"] = hashlib.sha256(inputs[name]).hexdigest()
    if args.handoff is not None:
        evidence.update(handoff=args.handoff, handoffSha256=hashlib.sha256(inputs[args.handoff]).hexdigest())
    return evidence

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--idea", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--repo-path", default=".")
    ap.add_argument("--out", default="ops/mission/state.json")
    ap.add_argument("--verify-preview", metavar="ABSOLUTE_NSB", help="rerun nsb preview --json at --repo-path")
    ap.add_argument("--handoff", help="project-relative evidence file for verified kickoff")
    args = ap.parse_args()

    verified = args.verify_preview is not None
    if args.handoff is not None and not verified:
        ap.error("--handoff requires --verify-preview")
    root = Path(args.repo_path).resolve(strict=True) if verified else None
    destinations(root, args.out)
    inputs = {name: snapshot(root, name) for name in (args.idea, args.plan)}
    idea, plan = (parse_json(inputs[name]) for name in (args.idea, args.plan))
    # Select by role, even if the caller supplied custom filenames.
    valid = check(schema_for(Path("idea.lock.json")), idea, "idea.lock")
    valid &= check(schema_for(Path("plan.lock.json")), plan, "plan.lock")
    if not valid:
        sys.exit("invalid kickoff contracts")
    if plan["ideaLock"] != idea["id"]:
        sys.exit(f"plan.lock governs '{plan['ideaLock']}' but idea.lock is '{idea['id']}' — G1 refuses")
    verdict = plan["verdict"]
    if not verdict["adversarialFindingsResolved"]:
        sys.exit("unresolved plan findings")
    # Do not rely on optional date-time format checkers in the installed validator.
    for stamp in (idea["frozenAt"], plan["frozenAt"], plan["hitl"]["approvedAt"]):
        if not re.fullmatch(r"\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(?:\.\d+)?(?:[Zz]|[+-]\d\d:\d\d)", stamp):
            sys.exit("lock and approval timestamps require a date, time and timezone")
        datetime.fromisoformat(stamp.upper().replace("Z", "+00:00"))
    if "policyRevision" in verdict and not verified:
        sys.exit("pinned plan requires --verify-preview")
    evidence = verify_preview(root, args, verdict, inputs) if verified else None

    phases = []
    for p in plan["phases"]:
        phases.append({
            "id": p["id"], "title": p["title"], "goal": p["goal"],
            "status": "pending", "sessionsEstimate": p.get("sessionsEstimate", ""),
            "gates": [{"id": g["id"], "title": g["title"], "command": g["command"],
                       "status": "pending", "evidence": None, "lastRun": None, "notes": ""}
                      for g in p["gates"]],
            "tasks": [],
        })
    state = {
        "version": 1,
        "mission": {
            "name": idea["id"], "tagline": idea["problem"]["statement"][:120],
            "repo": args.repo, "repoPath": args.repo_path, "defaultBranch": "main",
            "planDoc": plan.get("planDoc", ""), "northStar": "; ".join(idea["problem"]["successCriteria"]),
            "status": "active", "started": now()[:10], "updated": now(), "sessionCount": 1,
        },
        "policies": {"merge": "review", "branchPrefix": "mission/", "maxPrLines": 400,
                     "notes": "review until dogfood band 5 is routine; then auto."},
        "phases": phases,
        "metrics": [{"label": "Definition-of-done claims verified",
                     "baseline": "0", "current": "0",
                     "target": str(len(idea["definitionOfDone"])), "direction": "up"}],
        "risks": [{"title": idea["confidence"]["biggestRisk"], "severity": "medium",
                   "note": f"from idea.lock (confidence {idea['confidence']['score']}/10)"}],
        "prLog": [],
        "resume": {"activePhase": phases[0]["id"] if phases else None,
                   "nextActions": [idea["confidence"]["nextAction"]],
                   "blockers": [], "conventions": [
                       "One task = one branch = one PR",
                       "Update state.json + render + commit after every merge",
                       "Gate commands are shell-agnostic (no &&)"]},
        "archipelago": {
            "protocolVersion": "1.0",
            "ideaLock": args.idea, "planLock": args.plan,
            "loop": {"cycle": 1, "stage": "S2", "loopbacks": []},
            "governance": {"ledgerRunId": "", "budgetSpentUsd": 0.0, "branchSweeps": []},
            "compound": {"notes": [], "memorySync": "pending", "experiments": []},
            "fableShim": {"rewriterVersion": "1.0.0", "refusals": []},
        },
    }
    if evidence:
        state["archipelago"]["governance"]["kickoffEvidence"] = evidence
    note = "Named approval recorded, identity unverified. " + (
        "Fresh preview matched the plan and report." if verified else "Recorded verdict only. Preview not run.")
    if any(snapshot(root, name) != data for name, data in inputs.items()):
        sys.exit("kickoff inputs changed during validation")
    out, journal = destinations(root, args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as target:
        json.dump(state, target, indent=2)
    with journal.open("x", encoding="utf-8") as target:
        target.write(f"# Mission journal — {idea['id']}\n\n- {now()}: kickoff. {note} "
                     f"{len(phases)} phase(s); stage S2.\n")
    print(note)
    print(f"[PASS] mission kicked off -> {out} ({len(phases)} phases, stage S2, cycle 1)")

if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"kickoff refused: {exc}")
