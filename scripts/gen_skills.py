#!/usr/bin/env python3
"""Build the Agent Skills (SKILL.md) index from public GitHub data (stdlib plus an authenticated `gh` CLI).

    python3 scripts/gen_skills.py --cache DIR      # search GitHub, then write data/skills.json
    python3 scripts/export.py                      # data/skills.json -> data/skills.csv, skills.jsonl, repos.csv

This is the collection part of the generator behind https://agentskillsguide.dev/claude-skills-directory/; the
website's page rendering is left out. It writes data/skills.json: a repos table plus one compact array per skill.

A full run takes about an hour, almost all of it searches and GraphQL inside GitHub's limits (code search allows 10
requests a minute; GraphQL is kept to two requests at a time to stay under the secondary limits). The walk stops once
it has enough rows, or when the core limit falls to --core-floor (with --wait it sleeps until the hourly reset).
--cache DIR keeps every response (searches, metadata, trees, files), so a rerun is cheap; use a fresh directory for
a monthly refresh. The run also writes DIR/details.json (every duplicate, parse failure and star flag).

How a row gets in:
  1. Candidate repos come from code search (filename:SKILL.md, by folder and by topic), repository search ("claude
     skills", "agent skills", the skills topics), KNOWN_REPOS, and the GitHub links in the big community lists
     (KNOWN_LISTS, plus awesome-lists of 2,000+ stars found by repository search whose name matches LIST_TOPIC).
  2. GraphQL gives stars, forks, watchers, age, license, fork and archived flags and the default branch head.
     Forks, archived repos, repos under MIN_STARS and the repos in UNVERIFIED_STARS go. A repo is walked when code
     search found a SKILL.md in it or its name or description says "skill"; any other repo is walked when one of
     the PROBES folders exists on its default branch (a second, lighter GraphQL pass).
  3. Repos are walked by stars until there are enough rows. Each repo's git tree lists its SKILL.md files
     (fixtures, templates and vendored copies skipped); each file is fetched and its YAML frontmatter parsed. A
     file that fails to parse, lacks a name or description, or has a placeholder name or description is dropped.
  4. Dedupe: one row per skill name in a repo (the plugin-installable, published, shallowest copy), and a skill
     whose name and description (in full, or as shown) match one kept from a repo with more stars is a copy.
     At most PER_REPO per repo, repos taken by stars until MAX_ROWS.
  5. Default order: repos by stars, TIER skills per repo at a time, so no single repo fills the top of the list.
  6. star_flags() flags, and never drops, repos whose stars, forks, watchers and age look odd together. A person
     reads the flags and adds a repo to UNVERIFIED_STARS, with the reason, when its count cannot be trusted.
"""
import argparse, concurrent.futures as cf, datetime as dt, hashlib, html, json, os, re, shlex, shutil, subprocess
import sys, threading, time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), "data", "skills.json")
MAX_ROWS, PER_REPO, DESC_MAX, MIN_STARS = 3500, 30, 200, 10
TIER = 3

CODE_QUERIES = [("filename:SKILL.md", 10), ("filename:SKILL.md path:skills", 10),
                ("filename:SKILL.md path:.claude/skills", 10), ("filename:SKILL.md path:plugins", 10),
                ("filename:SKILL.md path:.agents/skills", 10), ("filename:SKILL.md path:.github/skills", 5),
                ("filename:SKILL.md path:.codex/skills", 5)]
CODE_TOPICS = ["postgres", "terraform", "kubernetes", "react", "pdf", "testing", "security", "aws", "docker",
               "database", "excel", "figma", "marketing", "finance", "rust", "swift", "android", "seo", "stripe",
               "supabase"]
REPO_QUERIES = ["claude skills", "agent skills", "claude code skills", "SKILL.md", "topic:claude-skills",
                "topic:agent-skills", "topic:claude-code-skills", "topic:claude-skill", "topic:agent-skill",
                "topic:skills", "claude code plugin", "topic:claude-code-plugin", "topic:claude-plugin",
                "codex skills"]
KNOWN_REPOS = ["anthropics/skills"]
KNOWN_LISTS = ["ComposioHQ/awesome-claude-skills", "travisvn/awesome-claude-skills", "BehiSecc/awesome-claude-skills",
               "VoltAgent/awesome-agent-skills", "hesreallyhim/awesome-claude-code"]
# Folders whose existence (checked in the metadata query) makes a repo worth walking.
PROBES = ["SKILL.md", "skills", ".claude/skills", ".agents/skills", "plugins", ".github/skills"]
# Auto-discovered awesome-lists must be about skills or coding agents: a general list adds thousands of unrelated repos.
LIST_TOPIC = re.compile(r"skill|claude|agent|codex|plugin", re.I)
SKIP_DIRS = {"node_modules", ".git", "fixtures", "__fixtures__", "fixture", "test-fixtures", "test_fixtures",
             "testdata", "test_data", "test", "tests", "__tests__", "snapshots", "__snapshots__", "mocks", "__mocks__",
             "template", "templates", "skill-template", "skill-templates", "vendor", "third_party", "third-party"}
PLACEHOLDER = re.compile(r"^\s*(replace with|todo\b|tbd\b|your description|a (brief|short|clear) description|"
                         r"description (of|for) (the|this|your) skill|description here|lorem ipsum|"
                         r"a description of what this skill does|describe what this skill does|\[|\{\{|<)", re.I)
PLACEHOLDER_NAMES = {"skill-name", "skill_name", "my-skill", "your-skill", "your-skill-name", "example-skill",
                     "example", "template", "template-skill", "skill-template", "test-skill", "test", "sample-skill",
                     "sample", "hello-world", "my-first-skill", "demo-skill", "foo", "bar", "new-skill", "skill"}
REPO_RE = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")

# Repos whose star count cannot be trusted are left out rather than ranked on it. Each entry is checked by hand
# (star_flags() only proposes candidates) and says what was measured and when. GitHub's stargazer list
# (REST /stargazers, GraphQL stargazers) returns 404 or 0 for every repository as of 2026-12-23, so no count can be
# checked against its stargazers; an entry here is a count that is implausible on its face.
UNVERIFIED_STARS = {
    "morluto/rea": "508,642 stars and 121,140 forks eight months after it was created (2026-04-14), with 1,882 "
                   "watchers. That would make it the third most-starred repository on GitHub and the most-forked of "
                   "the 22 with more than 250,000 stars. GitHub no longer lists any repository's stargazers, so "
                   "the count cannot be checked (2026-12-23).",
}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def gh(args, ok_fail=False):
    retried_5xx = False
    for attempt in range(8):
        p = subprocess.run(["gh"] + args, capture_output=True, text=True)
        if p.returncode == 0:
            return p.stdout
        why = _failure(p)
        if why == "limit":   # the token is shared: wait for the window instead of reading the 403 as no results
            wait = 65 * min(attempt + 1, 3)
            log(f"  gh rate limited, sleeping {wait}s: {p.stderr.strip()[:120]}")
            time.sleep(wait)
            continue
        if why == "5xx" and not retried_5xx:   # once; a request that keeps timing out is split by its caller
            retried_5xx = True
            time.sleep(10)
            continue
        if ok_fail:
            return p.stdout
        raise RuntimeError(f"gh {' '.join(args[:3])}: {p.stderr.strip()[:300]}")
    if ok_fail:
        return ""
    raise RuntimeError(f"gh {' '.join(args[:3])}: still rate limited")


def _failure(p):
    """'limit' for a primary or secondary rate limit, '5xx' for a gateway error, else None. Reads gh's stderr and
    the error fields of a JSON body (never the data, which can contain any text)."""
    text = p.stderr.lower()
    body = {}
    if p.stdout.lstrip().startswith("{"):
        try:
            body = json.loads(p.stdout)
        except ValueError:
            body = {}
    if isinstance(body, dict):
        text += " " + str(body.get("message", "")).lower()
        for e in body.get("errors") or []:
            if isinstance(e, dict):
                text += " " + str(e.get("type", "")).lower() + " " + str(e.get("message", "")).lower()
    if any(s in text for s in ("rate limit", "rate_limited", "secondary", "abuse")):
        return "limit"
    if any(s in p.stderr for s in ("HTTP 502", "HTTP 503", "HTTP 504")):
        return "5xx"
    return None


# ---------- cache ----------

CACHE = None


def _cpath(key):
    return os.path.join(CACHE, hashlib.sha1(key.encode()).hexdigest()[:24] + ".json")


def cache_get(key):
    if not CACHE:
        return None
    try:
        with open(_cpath(key), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def cache_put(key, value):
    if not CACHE:
        return
    p = _cpath(key)
    tmp = f"{p}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
    os.replace(tmp, p)


def core_left():
    try:
        r = json.loads(gh(["api", "rate_limit"]))["resources"]["core"]
        return r["remaining"], r["reset"]
    except Exception:
        return 0, time.time() + 60


# ---------- frontmatter ----------

class Bad(Exception):
    pass


def _plain_check(s):
    if re.search(r":(\s|$)", s):
        raise Bad("colon followed by a space in a plain scalar")


def _strip_comment(s):
    m = re.search(r"\s#", s)
    return s[:m.start()] if m else s


def _quoted(first, rest_lines, q):
    """first starts with the quote char. Returns the string and how many extra lines it consumed."""
    buf, used = first[1:], 0
    while True:
        i = 0
        while True:
            j = buf.find(q, i)
            if j < 0:
                break
            if q == "'" and buf[j + 1:j + 2] == "'":
                i = j + 2
                continue
            if q == '"':
                k, n = j - 1, 0
                while k >= 0 and buf[k] == "\\":
                    n, k = n + 1, k - 1
                if n % 2:
                    i = j + 1
                    continue
            tail = _strip_comment(buf[j + 1:]).strip()
            if tail:
                raise Bad("text after a closing quote")
            body = buf[:j]
            parts = [p.strip() for p in body.split("\n")]
            folded = " ".join(p for p in parts if p) if len(parts) > 1 else body
            if q == "'":
                return folded.replace("''", "'"), used
            try:
                return json.loads('"' + folded.replace("\t", "\\t") + '"'), used
            except ValueError:
                return re.sub(r"\\(.)", r"\1", folded), used
        if used >= len(rest_lines):
            raise Bad("unclosed quote")
        buf += "\n" + rest_lines[used]
        used += 1


def parse_frontmatter(text):
    """Top-level string fields of a SKILL.md's YAML frontmatter. Raises Bad on what strict YAML would reject."""
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != "---":
        raise Bad("no frontmatter")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].rstrip() in ("---", "..."))
    except StopIteration:
        raise Bad("frontmatter not closed")
    fm, out, i = lines[1:end], {}, 0
    while i < len(fm):
        ln = fm[i]
        if not ln.strip() or ln.lstrip().startswith("#") or ln[0] in " \t":
            i += 1
            continue
        m = re.match(r"([A-Za-z0-9_.-]+)\s*:(?:\s+(.*)|$)", ln)
        if not m:
            if ln.startswith("- "):
                raise Bad("frontmatter is a list")
            raise Bad(f"not a key: {ln[:40]}")
        key, rest = m.group(1), (m.group(2) or "").strip()
        j = i + 1
        while j < len(fm) and (not fm[j].strip() or fm[j][0] in " \t"):
            j += 1
        cont = fm[i + 1:j]
        if key in out:
            raise Bad(f"duplicate key {key}")
        bm = re.match(r"^([|>])([+-]?)(\d?)([+-]?)\s*(#.*)?$", rest)
        if bm:
            body = [c for c in cont]
            while body and not body[-1].strip():
                body.pop()
            ind = min((len(c) - len(c.lstrip(" ")) for c in body if c.strip()), default=0)
            body = [c[ind:] for c in body]
            if bm.group(1) == "|":
                val = "\n".join(body)
            else:
                val = re.sub(r"(?<!\n)\n(?!\n)", " ", "\n".join(body))
            out[key] = val
        elif rest.startswith(('"', "'")):
            val, used = _quoted(rest, cont, rest[0])
            if any(c.strip() for c in cont[used:]):
                raise Bad("indented text after a quoted value")
            out[key] = val
        elif rest == "" or rest.startswith("#"):
            body = [c.strip() for c in cont if c.strip() and not c.strip().startswith("#")]
            if body and (body[0][0] in "[{" or re.match(r"^(- |-$)", body[0])
                         or re.match(r"^(\"[^\"]*\"|'[^']*'|[^\s\"']+)\s*:(\s|$)", body[0])):
                if key in ("name", "description"):
                    raise Bad(f"{key} is not a string")
                out[key] = None  # a nested map, list or flow collection (metadata:, allowed-tools as a list)
            elif body:
                for b in body:
                    _plain_check(b)
                out[key] = " ".join(body)
            else:
                out[key] = None
        else:
            if rest[0] in "[{":
                if key in ("name", "description"):
                    raise Bad("flow collection")
                out[key] = None
            elif rest[0] in "@`*&!%":
                raise Bad(f"plain value starts with {rest[0]}")
            else:
                first = _strip_comment(rest).strip()
                _plain_check(first)
                more = [_strip_comment(c).strip() for c in cont if c.strip()]
                for b in more:
                    _plain_check(b)
                out[key] = " ".join([first] + more)
        i = j
    return out


def clean_text(s):
    return re.sub(r"\s+", " ", s or "").strip()


def truncate(s, n=DESC_MAX):
    if len(s) <= n:
        return s
    cut = s[:n - 1]
    sp = cut.rfind(" ")
    if sp > n * 0.7:
        cut = cut[:sp]
    return cut.rstrip(" ,.;:") + "…"



# ---------- sources ----------

def _search(kind, q, page, sort=None):
    key = f"search:{kind}:{q}:{page}:{sort}"
    hit = cache_get(key)
    if hit is not None:
        return hit, True
    args = ["api", "-X", "GET", f"search/{kind}", "-f", f"q={q}", "-f", "per_page=100", "-f", f"page={page}"]
    if sort:
        args += ["-f", f"sort={sort}", "-f", "order=desc"]
    out = gh(args, ok_fail=True)
    try:
        d = json.loads(out)
    except ValueError:
        d = {}
    if not isinstance(d.get("items"), list):   # failed: None, so it is not counted as an empty page
        log(f"  search failed: {kind} {q!r} page {page}: {str(d.get('message', out))[:120]}")
        return None, False
    items = d["items"]
    if kind == "code":
        items = [{"repo": it["repository"]["full_name"], "path": it.get("path")} for it in items]
    else:
        items = [{"repo": it["full_name"], "name": it["name"], "stars": it["stargazers_count"]} for it in items]
    cache_put(key, items)
    return items, False


def code_search_repos(failed):
    found, worked = {}, {}
    queries = CODE_QUERIES + [(f"{t} filename:SKILL.md", 3) for t in CODE_TOPICS]
    for q, pages in queries:
        n = 0
        for page in range(1, pages + 1):
            items, cached = _search("code", q, page)
            if not cached:
                time.sleep(6.5)   # 10 code searches a minute
            if items is None:
                failed.append(f"code {q} page {page}")
                break
            for it in items:
                found.setdefault(it["repo"], "code")
                n += 1
            if len(items) < 100:
                break
        worked[q] = n
        log(f"  code search {q!r}: {n} hits, {len(found)} repos so far")
    return found, worked


def repo_search_repos(failed):
    """Also returns the big awesome-lists it meets (2,000+ stars), whose links become candidates."""
    found, worked, lists = {}, {}, []
    for q in REPO_QUERIES:
        n = 0
        for page in range(1, 4):
            items, cached = _search("repositories", q, page, sort="stars")
            if not cached:
                time.sleep(2.2)   # 30 searches a minute
            if items is None:
                failed.append(f"repositories {q} page {page}")
                break
            for it in items:
                found.setdefault(it["repo"], "repo-search")
                n += 1
                if "awesome" in it["name"].lower() and it["stars"] >= 2000 and it["repo"] not in lists:
                    lists.append(it["repo"])
            if len(items) < 100:
                break
        worked[q] = n
        log(f"  repo search {q!r}: {n} repos")
    return found, worked, lists


def list_links(lists):
    found, worked = {}, {}
    bad_owner = {"sponsors", "orgs", "topics", "features", "apps", "marketplace", "settings", "user-attachments",
                 "login", "about", "pricing", "collections", "trending", "search", "notifications", "explore"}
    for full in lists:
        key = f"readme:{full}"
        out = cache_get(key)
        if out is None:
            out = gh(["api", f"repos/{full}/readme", "-H", "Accept: application/vnd.github.raw"], ok_fail=True) or ""
            if out and not out.lstrip().startswith('{"message"'):
                cache_put(key, out)
        n = 0
        for o, r in re.findall(r"github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)", out or ""):
            r = re.sub(r"\.git$", "", r).rstrip(".")
            if o.lower() in bad_owner or not r:
                continue
            name = f"{o}/{r}"
            if name.lower() != full.lower() and REPO_RE.match(name):
                found.setdefault(name, "list")
                n += 1
        worked[full] = n
        log(f"  list {full}: {n} links")
    return found, worked


META_F = ("fragment F on Repository { nameWithOwner stargazerCount forkCount createdAt watchers { totalCount } "
          "isFork isArchived isPrivate isMirror description licenseInfo { spdxId } "
          "defaultBranchRef { name target { oid ... on Commit { committedDate } } } }")
PROBE_F = ("fragment F on Repository { nameWithOwner "
           + " ".join(f'p{i}: object(expression: "HEAD:{p}") {{ __typename }}' for i, p in enumerate(PROBES)) + " }")
PROBE_KEY = "probe-" + hashlib.sha1("|".join(PROBES).encode()).hexdigest()[:8]


def _gql_query(chunk, frag):
    parts = []
    for j, full in enumerate(chunk):
        o, r = full.split("/")
        parts.append(f'r{j}: repository(owner: "{o}", name: "{r}") {{ ...F }}')
    out = gh(["api", "graphql", "-f", f"query={frag} query {{ {' '.join(parts)} }}"], ok_fail=True)
    try:
        doc = json.loads(out)
    except ValueError:
        return None
    data = doc.get("data")
    if not isinstance(data, dict):
        return None
    real_error = any(e.get("type") not in ("NOT_FOUND", "FORBIDDEN") for e in doc.get("errors") or [])
    if real_error and not any(data.values()):
        return None
    return {full: data.get(f"r{j}") for j, full in enumerate(chunk)}


def _gql_chunk(chunk, frag, prefix):
    """{requested name: repository or None (missing)}. Splits a chunk that times out."""
    got = _gql_query(chunk, frag)
    if got is None and len(chunk) > 1:
        half = len(chunk) // 2
        return {**_gql_chunk(chunk[:half], frag, prefix), **_gql_chunk(chunk[half:], frag, prefix)}
    if got is None:
        return {}
    for full, v in got.items():
        cache_put(f"{prefix}:{full.lower()}", v or {"missing": True})
    return got


def gql_repos(names, frag, prefix, size, label):
    """{requested name: GraphQL repository fields} for every name that resolves. Two requests at a time: heavier
    use trips GitHub's secondary limit on a shared token."""
    out, todo = {}, []
    for n in dict.fromkeys(names):
        c = cache_get(f"{prefix}:{n.lower()}")
        if c is None:
            todo.append(n)
        elif not c.get("missing"):
            out[n] = c
    log(f"  {label}: {len(names) - len(todo)} cached, {len(todo)} to fetch")
    chunks = [todo[i:i + size] for i in range(0, len(todo), size)]
    with cf.ThreadPoolExecutor(2) as ex:
        for k, got in enumerate(ex.map(lambda c: _gql_chunk(c, frag, prefix), chunks), 1):
            out.update({req: v for req, v in got.items() if v and v.get("nameWithOwner")})
            if k % 40 == 0:
                log(f"  {label} {k * size}/{len(todo)}")
    return out


def repo_meta(names):
    """{canonical name: metadata}, plus {requested name: canonical name}."""
    got = gql_repos([n for n in names if REPO_RE.match(n)], META_F, "meta", 50, "metadata")
    return {v["nameWithOwner"]: v for v in got.values()}, {req: v["nameWithOwner"] for req, v in got.items()}


def repo_probes(names):
    """{repo: [PROBES folders that exist on its default branch]}."""
    got = gql_repos(names, PROBE_F, PROBE_KEY, 25, "folder probes")
    return {req: [p for i, p in enumerate(PROBES) if v.get(f"p{i}")] for req, v in got.items()}


def star_flags(m, today=None):
    """Signals that a star count may be inflated: two or more of stars a day, forks per star and watchers per star
    beyond what the most-starred legitimate skill repos show (2026-12: at most ~1,100 stars a day for user repos and
    2,300 for org launches, forks under 0.23 of stars, watchers at least 0.001 of stars). Flags only."""
    s = m.get("stargazerCount") or 0
    if s < 10000 or not m.get("createdAt"):
        return []
    today = today or dt.datetime.now(dt.timezone.utc)
    age = max((today - dt.datetime.fromisoformat(m["createdAt"].replace("Z", "+00:00"))).days, 1)
    f, w = m.get("forkCount") or 0, (m.get("watchers") or {}).get("totalCount") or 0
    out = []
    if s / age >= 1500:
        out.append(f"{s / age:,.0f} stars a day for {age} days")
    if f / s >= 0.2:
        out.append(f"forks are {f / s:.2f} of stars")
    if w / s <= 0.002:
        out.append(f"watchers are {w / s:.4f} of stars")
    return out if len(out) >= 2 else []


# ---------- per-repo skills ----------

def norm(p):
    p = (p or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/") if p not in (".", "") else ""


def join(*ps):
    return "/".join(x for x in (norm(p) for p in ps) if x)


def parent(p):
    return p.rsplit("/", 1)[0] if "/" in p else ""


def plugin_for(skill_dir, mkt):
    """The marketplace plugin that ships this skill folder, or None (then the row gets a git clone line).
    Only relative-path plugins in this repo count. A plugin that lists `skills` ships those paths (or the skill
    folders directly inside them); one that lists none ships <plugin>/skills/<name>/."""
    if not isinstance(mkt, dict) or not isinstance(mkt.get("plugins"), list):
        return None
    base = norm(((mkt.get("metadata") or {}).get("pluginRoot")) or "")
    for p in mkt["plugins"]:
        if not isinstance(p, dict) or not isinstance(p.get("source"), str) or not isinstance(p.get("name"), str):
            continue
        src = p["source"]
        root = norm(src) if src.startswith(".") or not base else join(base, src)
        sk = p.get("skills")
        listed = [sk] if isinstance(sk, str) else [s for s in sk if isinstance(s, str)] if isinstance(sk, list) else []
        dirs = {join(root, s) for s in listed} if listed else {join(root, "skills")}
        if (listed and skill_dir in dirs) or parent(skill_dir) in dirs:
            return p["name"]
    return None


def spread(paths, k):
    if len(paths) <= k:
        return paths
    idx = sorted({round(i * (len(paths) - 1) / (k - 1)) for i in range(k)})
    first = [paths[i] for i in idx]
    chosen = set(first)
    return first + [p for p in paths if p not in chosen]


def install_line(full, skill_dir, name, plugin, mkt_name):
    """Mirrored by install() in SCRIPT; keep the two in step (the tests compare them on every row)."""
    if plugin and mkt_name:
        return (f"claude plugin marketplace add {full} && "
                f"claude plugin install {shlex.quote(plugin + '@' + mkt_name)}")
    repo = full.split("/")[1]
    url = f"https://github.com/{full}"
    if not skill_dir:
        dest = name if re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", name) else repo
        return f"git clone --depth 1 {url} ~/.claude/skills/{dest}"
    return (f"git clone --depth 1 {url} /tmp/{repo} && mkdir -p ~/.claude/skills && "
            f"cp -r {shlex.quote('/tmp/' + repo + '/' + skill_dir)} ~/.claude/skills/")


def skill_url(full, branch, path):
    """Mirrored by url() in SCRIPT."""
    return f"https://github.com/{full}/blob/{urllib.parse.quote(branch, safe='/')}/" + urllib.parse.quote(path)


def repo_tree(full, sha):
    """{"paths": every SKILL.md blob, "mkt": has .claude-plugin/marketplace.json, "truncated": bool}, or None."""
    key = f"tree:{full}:{sha}"
    hit = cache_get(key)
    if hit is not None:
        return hit
    out = gh(["api", f"repos/{full}/git/trees/{sha}?recursive=1"], ok_fail=True)
    try:
        tree = json.loads(out)
    except ValueError:
        return None
    if not isinstance(tree.get("tree"), list):
        if tree.get("message") in ("Not Found", "Git Repository is empty."):
            v = {"paths": [], "mkt": False, "truncated": False}
            cache_put(key, v)
            return v
        return None
    entries = tree["tree"]
    v = {"paths": sorted(e["path"] for e in entries if e.get("type") == "blob" and e.get("mode") != "120000"
                         and e["path"].split("/")[-1] == "SKILL.md"),
         "mkt": any(e["path"] == ".claude-plugin/marketplace.json" for e in entries),
         "truncated": bool(tree.get("truncated"))}
    cache_put(key, v)
    return v


def _blob_batch(full, sha, paths):
    o, n = full.split("/")
    fields = " ".join(f"f{j}: object(expression: {json.dumps(sha + ':' + p)}) {{ ... on Blob {{ text }} }}"
                      for j, p in enumerate(paths))
    out = gh(["api", "graphql", "-f", f"query=query {{ repository(owner: {json.dumps(o)}, name: {json.dumps(n)}) "
                                      f"{{ {fields} }} }}"], ok_fail=True)
    try:
        repo = json.loads(out)["data"]["repository"]
    except (ValueError, KeyError, TypeError):
        return None
    if repo is None:
        return None
    return {p: (repo.get(f"f{j}") or {}).get("text") for j, p in enumerate(paths)}


def fetch_files(full, sha, paths):
    """{path: text, or None when missing or binary}, via GraphQL (40 files a request, no raw-host limits)."""
    res, todo = {}, []
    for p in paths:
        hit = cache_get(f"blob:{full}:{sha}:{p}")
        if hit is None:
            todo.append(p)
        else:
            res[p] = hit.get("text")
    for i in range(0, len(todo), 40):
        batch = todo[i:i + 40]
        got = _blob_batch(full, sha, batch)
        if got is None:   # too big or timed out: try in small pieces
            got = {}
            for j in range(0, len(batch), 8):
                got.update(_blob_batch(full, sha, batch[j:j + 8]) or {})
        for p in batch:
            if p in got:
                res[p] = got[p]
                cache_put(f"blob:{full}:{sha}:{p}", {"text": got[p]})
            else:
                res[p] = None
    return res


def hidden(p):
    return any(c.startswith(".") for c in p.split("/")[:-1])


def repo_rows(full, m, stats, lock):
    """Every usable SKILL.md in the repo, in its preferred order, or None when the tree could not be read."""
    def bump(k, n=1):
        with lock:
            stats[k] = stats.get(k, 0) + n

    ref = m["defaultBranchRef"]
    sha = ref["target"]["oid"]
    t = repo_tree(full, sha)
    if t is None:
        bump("tree_failed")
        return None
    if t["truncated"]:
        with lock:
            stats["truncated_trees"].append(full)
    paths = [p for p in t["paths"] if not ({c.lower() for c in p.split("/")[:-1]} & SKIP_DIRS)]
    bump("skill_md_skipped_dirs", len(t["paths"]) - len(paths))
    if not paths:
        return []
    bump("repos_with_skill_md")
    # Published folders (skills/, plugins/) before a repo's own agent config (.claude/skills/, .agents/skills/),
    # shallow before deep, spread across the alphabet when there are more than we fetch.
    cap = PER_REPO + PER_REPO // 2 + 10
    key = lambda p: (p.count("/"), p)
    order = (spread(sorted((p for p in paths if not hidden(p)), key=key), cap)
             + spread(sorted((p for p in paths if hidden(p)), key=key), cap))[:cap]
    want = order + ([".claude-plugin/marketplace.json"] if t["mkt"] else [])
    texts = fetch_files(full, sha, want)
    mkt = None
    if t["mkt"] and texts.get(".claude-plugin/marketplace.json"):
        try:
            mkt = json.loads(texts[".claude-plugin/marketplace.json"])
        except ValueError:
            mkt = None
    mkt_name = mkt.get("name") if isinstance(mkt, dict) and isinstance(mkt.get("name"), str) else None
    if mkt_name and not re.match(r"^[A-Za-z0-9._-]+$", mkt_name):
        mkt_name = None
    rows = []
    for path in order:
        text = texts.get(path)
        bump("skill_md_fetched")
        if text is None:
            bump("drop_fetch")
            continue
        try:
            fm = parse_frontmatter(text)
        except Bad as err:
            bump("drop_parse")
            with lock:
                stats["parse_failures"].append(f"{full}/{path}: {err}")
            continue
        name, desc = fm.get("name"), fm.get("description")
        if not isinstance(name, str) or not isinstance(desc, str) or not name.strip() or not desc.strip():
            bump("drop_missing")
            continue
        name, desc = clean_text(name), clean_text(desc)
        if (len(name) > 100 or len(desc) < 10 or PLACEHOLDER.match(desc) or name.lower() in PLACEHOLDER_NAMES
                or re.search(r"[{}<>\[\]]", name)):
            bump("drop_placeholder_or_invalid")
            continue
        skill_dir = parent(path)
        rows.append({"name": name, "description": desc, "dir": skill_dir,
                     "plugin": plugin_for(skill_dir, mkt) if mkt_name else None,
                     "skill_license": truncate(clean_text(fm["license"]), 80)
                     if isinstance(fm.get("license"), str) and fm["license"].strip() else None,
                     "hidden": hidden(path), "depth": path.count("/")})
    return {"rows": rows, "mkt": mkt_name}


def words(s):
    return frozenset(w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2)


def same_skill(a, b):
    """Two descriptions of one skill: equal word sets, or a Jaccard overlap of 0.8 or more."""
    if not a or not b:
        return a == b
    return a == b or len(a & b) / len(a | b) >= 0.8


def finalize(walked, stats, details):
    """Dedupe and cap the walked rows, take repos by stars until MAX_ROWS, then put them in the default order.
    walked: {repo: (metadata, {"rows", "mkt"})}."""
    order = sorted(walked, key=lambda f: (-walked[f][0]["stargazerCount"], f.lower()))
    by_name, kept_by_repo, total = {}, [], 0
    pref = lambda r: (0 if r["plugin"] else 1, r["hidden"], r["depth"], r["dir"])
    for full in order:
        if total >= MAX_ROWS:
            break
        m, got = walked[full]
        chosen, names = {}, []
        for r in got["rows"]:
            k = r["name"].lower()
            if k not in chosen:
                chosen[k] = r
                names.append(k)
                continue
            stats["drop_duplicate_in_repo"] += 1
            loser = r
            if pref(r) < pref(chosen[k]):
                chosen[k], loser = r, chosen[k]
            details["duplicates"].append(f"{full}/{loser['dir']}: same name as another folder in the repo")
        kept = []
        for k in names:
            r = chosen[k]
            # A copy may extend the original's description, so the text shown on the page counts as well.
            w = (words(r["description"]), words(truncate(r["description"])))
            copy_of = next((o for ow, o in by_name.get(k, ())
                            if same_skill(ow[0], w[0]) or same_skill(ow[1], w[1])), None)
            if copy_of:
                stats["drop_copy"] += 1
                details["duplicates"].append(f"{full}/{r['dir']}: copy of {copy_of}")
                continue
            if len(kept) >= PER_REPO or total + len(kept) >= MAX_ROWS:
                stats["drop_per_repo_cap" if len(kept) >= PER_REPO else "drop_max_rows"] += 1
                continue
            by_name.setdefault(k, []).append((w, f"{full}/{r['dir']}"))
            kept.append(r)
        if kept:
            kept_by_repo.append((full, m, got["mkt"], kept))
            total += len(kept)
    stats["smallest_repo_stars"] = kept_by_repo[-1][1]["stargazerCount"] if kept_by_repo else None
    flat = sorted(((j // TIER, ri, j), ri, r) for ri, (_, _, _, kept) in enumerate(kept_by_repo)
                  for j, r in enumerate(kept))
    used = sorted({ri for _, ri, _ in flat})
    newi = {ri: i for i, ri in enumerate(used)}
    repos = []
    for ri in used:
        full, m, mkt, _ = kept_by_repo[ri]
        ref = m["defaultBranchRef"]
        lic = (m.get("licenseInfo") or {}).get("spdxId")
        repos.append([full, m["stargazerCount"], lic if lic not in (None, "NOASSERTION") else None,
                      (ref["target"].get("committedDate") or "")[:10] or None, ref["name"], mkt])
    rows = [[newi[ri], r["name"], truncate(r["description"]), r["dir"], r["plugin"], r["skill_license"]]
            for _, ri, r in flat]
    return repos, rows


def collect(args):
    stats = {k: 0 for k in ("repos_with_skill_md", "skill_md_fetched", "skill_md_skipped_dirs", "drop_fetch",
                            "drop_parse", "drop_missing", "drop_placeholder_or_invalid", "drop_duplicate_in_repo",
                            "drop_copy", "drop_per_repo_cap", "drop_max_rows", "tree_failed")}
    stats["truncated_trees"], stats["parse_failures"] = [], []
    details = {"duplicates": []}
    sources = {}
    log("repo search")
    failed = sources["failed_searches"] = []
    rs, sources["repo_search"], found_lists = repo_search_repos(failed)
    lists = list(dict.fromkeys(KNOWN_LISTS + [x for x in found_lists if LIST_TOPIC.search(x.split("/")[1])]))
    sources["lists_skipped"] = [x for x in found_lists if not LIST_TOPIC.search(x.split("/")[1])]
    log("community lists")
    ls, sources["lists"] = list_links(lists)
    log("code search (10 requests a minute)")
    cs, sources["code_search"] = code_search_repos(failed)
    cand = {}
    for d in (dict.fromkeys(KNOWN_REPOS, "known"), cs, rs, ls):
        for k, v in d.items():
            cand.setdefault(k, v)
    log(f"{len(cand)} candidate repos; fetching metadata")
    meta, alias = repo_meta(list(cand))
    src = {}
    for req, canon in alias.items():
        src.setdefault(canon, set()).add(cand.get(req, "renamed"))
    for k in KNOWN_REPOS:
        if k in alias:
            src.setdefault(alias[k], set()).add("known")
    for k in cs:
        if k in alias:
            src.setdefault(alias[k], set()).add("code")
    live = {k: v for k, v in meta.items() if not v["isFork"] and not v["isArchived"] and not v["isPrivate"]
            and not v["isMirror"] and v.get("defaultBranchRef") and v["defaultBranchRef"].get("target")}
    unverified = {k.lower() for k in UNVERIFIED_STARS}
    flags = []
    for k, v in live.items():
        f = star_flags(v)
        if f:
            flags.append({"repo": k, "stars": v["stargazerCount"], "forks": v["forkCount"],
                          "watchers": v["watchers"]["totalCount"], "created": v["createdAt"][:10], "signals": f,
                          "excluded": k.lower() in unverified})
            log(f"  star flag: {k} {v['stargazerCount']:,} stars: {'; '.join(f)}"
                + (" (in UNVERIFIED_STARS)" if k.lower() in unverified else " (review it)"))

    eligible, need_probe = [], []
    for k, v in live.items():
        if k.lower() in unverified or v["stargazerCount"] < MIN_STARS:
            continue
        if src.get(k, set()) & {"code", "known"}:
            eligible.append((k, v, "code"))
        elif "skill" in (k + " " + (v.get("description") or "")).lower():
            eligible.append((k, v, "named"))
        else:
            need_probe.append(k)
    log(f"{len(eligible)} repos to walk on code search or name; probing {len(need_probe)} more for skill folders")
    found = repo_probes(need_probe)
    eligible += [(k, live[k], "folder") for k in need_probe if found.get(k)]
    stats["probed_for_folders"] = len(need_probe)
    eligible.sort(key=lambda x: (-x[1]["stargazerCount"], x[0].lower()))
    if args.max_walk:
        eligible = eligible[:args.max_walk]
    stats.update(candidates=len(cand), resolved=len(meta), kept_after_fork_archive=len(live),
                 eligible_to_walk=len(eligible),
                 eligible_by_reason={r: sum(1 for x in eligible if x[2] == r) for r in ("code", "folder", "named")})
    log(f"{len(live)} live repos, {len(eligible)} to walk ({stats['eligible_by_reason']})")
    walked, lock, last_stars, done = {}, threading.Lock(), None, 0
    with cf.ThreadPoolExecutor(4) as ex:
        for i in range(0, len(eligible), 40):
            left, reset = core_left()
            while left < args.core_floor + 40:
                if not args.wait:
                    log(f"  core rate limit at {left}; stopping the walk at {i} of {len(eligible)} repos")
                    stats["walk_stopped_at_rate_floor"] = True
                    break
                pause = max(reset - time.time(), 0) + 15
                log(f"  core rate limit at {left}; sleeping {pause:.0f}s for the reset")
                time.sleep(pause)
                left, reset = core_left()
            if stats.get("walk_stopped_at_rate_floor"):
                break
            chunk = eligible[i:i + 40]
            for (full, m, _), got in zip(chunk, ex.map(lambda x: repo_rows(x[0], x[1], stats, lock), chunk)):
                last_stars = m["stargazerCount"]
                if got and got["rows"]:
                    walked[full] = (m, got)
            done += len(chunk)
            enough = sum(min(len(g["rows"]), PER_REPO) for _, g in walked.values())
            n = sum(len(g["rows"]) for _, g in walked.values())
            log(f"  walked {done}/{len(eligible)} (down to {last_stars:,} stars): "
                f"{len(walked)} repos with skills, {n} SKILL.md parsed, core left {left}")
            if enough >= MAX_ROWS * 1.25:
                log(f"  {enough} rows before dedupe: enough for {MAX_ROWS}; stopping the walk")
                break
    stats["repos_walked"] = done
    stats["walked_down_to_stars"] = last_stars
    repos, rows = finalize(walked, stats, details)
    by_src = {}
    for r in repos:
        s = src.get(r[0], {"renamed"})
        s = "code" if "code" in s else "known" if "known" in s else sorted(s)[0]
        by_src[s] = by_src.get(s, 0) + 1
    stats["row_repos_first_found_by"] = by_src
    details["parse_failures"] = stats.pop("parse_failures")
    details["star_flags"] = flags
    stats["parse_failures"] = len(details["parse_failures"])
    stats["duplicates_logged"] = len(details["duplicates"])
    return repos, rows, sources, stats, flags, details


# ---------- data file ----------

LAYOUT = {"repos": ["full_name", "stars", "license", "updated", "branch", "marketplace"],
          "rows": ["repo_index", "name", "description", "dir", "plugin", "skill_license"]}


def write_doc(doc):
    """Compact JSON, one repo or row per line so a refresh diffs line by line."""
    head = {k: v for k, v in doc.items() if k not in ("repos", "rows")}
    dump = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    text = (dump(head)[:-1] + ',\n"repos":[\n' + ",\n".join(dump(r) for r in doc["repos"])
            + '\n],\n"rows":[\n' + ",\n".join(dump(r) for r in doc["rows"]) + "\n]}\n")
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    tmp = DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, DATA)
    log(f"wrote {DATA}: {len(doc['rows'])} rows from {len(doc['repos'])} repos, {os.path.getsize(DATA):,} bytes")


def drop_unverified(doc):
    """Remove UNVERIFIED_STARS repos from a doc and record the reasons (after an entry is added or reworded).
    True when the doc changed."""
    bad = {k.lower() for k in UNVERIFIED_STARS}
    keep = [i for i, r in enumerate(doc["repos"]) if r[0].lower() not in bad]
    changed = len(keep) != len(doc["repos"]) or doc.get("excluded") != UNVERIFIED_STARS
    if len(keep) != len(doc["repos"]):
        newi = {old: new for new, old in enumerate(keep)}
        doc["repos"] = [doc["repos"][i] for i in keep]
        doc["rows"] = [[newi[r[0]]] + r[1:] for r in doc["rows"] if r[0] in newi]
    doc["excluded"] = dict(UNVERIFIED_STARS)
    doc["count"], doc["repo_count"] = len(doc["rows"]), len(doc["repos"])
    return changed


def expand(doc):
    """Row dicts, in the default order, with the URL and install line derived the same way as on the website."""
    out = []
    for i, (ri, name, desc, d, plugin, skl) in enumerate(doc["rows"]):
        full, stars, lic, upd, branch, mkt = doc["repos"][ri]
        path = join(d, "SKILL.md")
        out.append({"i": i, "name": name, "description": desc, "repo": full, "dir": d, "path": path,
                    "url": skill_url(full, branch, path), "stars": stars, "license": lic, "skill_license": skl,
                    "updated": upd, "install": install_line(full, d, name, plugin, mkt)})
    return out


def main():
    global MAX_ROWS, PER_REPO, MIN_STARS, CACHE
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cache", help="directory that keeps GitHub responses, so a rerun is cheap")
    ap.add_argument("--max", type=int, default=MAX_ROWS, help="most rows in all")
    ap.add_argument("--per-repo", type=int, default=PER_REPO, help="most rows from one repository")
    ap.add_argument("--min-stars", type=int, default=MIN_STARS, help="skip repositories with fewer stars")
    ap.add_argument("--max-walk", type=int, default=0, help="walk at most this many repositories (0: no limit)")
    ap.add_argument("--core-floor", type=int, default=1500, help="stop walking when the core rate limit falls here")
    ap.add_argument("--wait", action="store_true", help="at the core floor, sleep until the reset instead of stopping")
    a = ap.parse_args()
    MAX_ROWS, PER_REPO, MIN_STARS = a.max, a.per_repo, a.min_stars
    if a.cache:
        CACHE = os.path.abspath(a.cache)
        os.makedirs(CACHE, exist_ok=True)
    repos, rows, sources, stats, flags, details = collect(a)
    if len(rows) < 50:
        raise SystemExit(f"only {len(rows)} rows; not overwriting {DATA}")
    if CACHE:
        with open(os.path.join(CACHE, "details.json"), "w", encoding="utf-8") as f:
            json.dump({"stats": stats, **details}, f, ensure_ascii=False, indent=1)
    doc = {"generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "source": "Public GitHub repositories; see gen_skills.py on how rows are found, deduplicated and ordered",
           "layout": LAYOUT, "order": f"rows are in the default order: repos by stars, {TIER} skills per repo at a time",
           "per_repo": PER_REPO, "max_rows": MAX_ROWS, "min_stars": MIN_STARS, "count": len(rows), "repo_count": len(repos),
           "excluded": dict(UNVERIFIED_STARS),
           "method": {"sources": sources, "stats": stats,
                      "star_flags": [{k: v for k, v in f.items()} for f in flags]},
           "repos": repos, "rows": rows}
    write_doc(doc)


if __name__ == "__main__":
    main()
