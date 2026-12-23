#!/usr/bin/env python3
"""Expand data/skills.json into flat tables (stdlib only).

    python3 scripts/export.py

  data/skills.csv    one row per skill, in the index's default order
  data/skills.jsonl  the same rows as JSON Lines
  data/repos.csv     one row per repository, with the number of its skills in the index
  data/method.json   how the rows were collected: searches, lists, counts of what was dropped, star flags

URLs and install commands are derived by gen_skills.py (skill_url, install_line), the same way the website does.
"""
import csv, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from gen_skills import expand  # noqa: E402

doc = json.load(open(os.path.join(ROOT, "data", "skills.json"), encoding="utf-8"))
COLS = ["rank", "name", "description", "repo", "path", "url", "stars", "repo_license", "skill_license",
        "repo_updated", "install", "collected_at"]
collected = doc["generated_at"]
rows = []
for r in expand(doc):
    rows.append({"rank": r["i"] + 1, "name": r["name"], "description": r["description"], "repo": r["repo"],
                 "path": r["path"], "url": r["url"], "stars": r["stars"], "repo_license": r["license"],
                 "skill_license": r["skill_license"], "repo_updated": r["updated"], "install": r["install"],
                 "collected_at": collected})

with open(os.path.join(ROOT, "data", "skills.csv"), "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=COLS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if v is None else v) for k, v in r.items()})
with open(os.path.join(ROOT, "data", "skills.jsonl"), "w", encoding="utf-8") as f:
    for r in rows:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")

counts = {}
for r in rows:
    counts[r["repo"]] = counts.get(r["repo"], 0) + 1
with open(os.path.join(ROOT, "data", "repos.csv"), "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["repo", "stars", "license", "updated", "default_branch", "plugin_marketplace", "skills_in_index",
                "collected_at"])
    for full, stars, lic, upd, branch, mkt in doc["repos"]:
        w.writerow([full, stars, lic or "", upd, branch, mkt or "", counts.get(full, 0), collected])

meta = {k: v for k, v in doc.items() if k not in ("repos", "rows")}
with open(os.path.join(ROOT, "data", "method.json"), "w", encoding="utf-8") as f:
    json.dump(meta, f, ensure_ascii=False, indent=1)
    f.write("\n")
print(f"{len(rows)} skills from {len(doc['repos'])} repositories, collected {collected}")
