# Agent Skills index: 3,500 public SKILL.md skills on GitHub

An index of 3,500 public [Agent Skills](https://agentskills.io/specification) (folders with a `SKILL.md`
file) from 264 GitHub repositories, collected on 2026-12-23 at 16:42 UTC. Each row gives the skill's
name and the short description from its `SKILL.md` frontmatter, the repository, the path, a link to the file, the
repository's stars, license and last update, and an install command for Claude Code.

This is the data behind the [Claude skills directory](https://agentskillsguide.dev/claude-skills-directory/) on agentskillsguide.dev, published as files so it can be
searched, joined and cited. `scripts/gen_skills.py` is the generator that collected it.

## Files

| Path | What it holds |
|---|---|
| `data/skills.csv` | One row per skill (3,500 rows), in the index's default order |
| `data/skills.jsonl` | The same rows as JSON Lines |
| `data/repos.csv` | One row per repository (264 rows) with its number of skills in the index |
| `data/skills.json` | The compact file the website loads: a repos table plus one array per skill |
| `data/method.json` | How the rows were collected: every search query and list, counts of what was dropped and why, star flags, exclusions |
| `scripts/gen_skills.py` | The collector (Python standard library plus an authenticated `gh` CLI) |
| `scripts/export.py` | Expands `data/skills.json` into the CSV and JSONL files |

### Columns of `skills.csv`

| Column | Meaning |
|---|---|
| `rank` | Position in the default order: repositories by stars, three skills per repository at a time, so no single repository fills the top |
| `name` | The `name` field of the SKILL.md frontmatter |
| `description` | The `description` field of the SKILL.md frontmatter, whitespace collapsed, cut to 200 characters (cut text ends in "…") |
| `repo` | `owner/name` on GitHub |
| `path` | Path of the SKILL.md in the repository |
| `url` | Link to the SKILL.md on the repository's default branch |
| `stars` | The repository's GitHub stars at collection time (stars belong to the repository, not to the skill) |
| `repo_license` | The SPDX id GitHub reports for the repository; empty when it reports none |
| `skill_license` | The SKILL.md's own `license` field, when it has one |
| `repo_updated` | Date of the repository's last commit on its default branch |
| `install` | A command that installs the skill into `~/.claude/skills/` with `git clone`, or, when the repository is a Claude Code plugin marketplace, installs the plugin that contains it |
| `collected_at` | When the data was collected (UTC) |

## Largest repositories in the index

By stars on 2026-12-23. The last column is how many of the repository's skills are in the index (at most 30).

| Repository | Stars | License | Skills in the index |
|---|---|---|---|
| [mattpocock/skills](https://github.com/mattpocock/skills) | 356,000 | MIT | 30 |
| [obra/superpowers](https://github.com/obra/superpowers) | 342,759 | MIT | 15 |
| [affaan-m/ECC](https://github.com/affaan-m/ECC) | 327,317 | MIT | 30 |
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) | 275,678 | none reported | 30 |
| [multica-ai/andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills) | 242,827 | none reported | 1 |
| [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail) | 218,683 | MIT | 7 |
| [anthropics/skills](https://github.com/anthropics/skills) | 211,195 | none reported | 19 |
| [Significant-Gravitas/AutoGPT](https://github.com/Significant-Gravitas/AutoGPT) | 188,688 | none reported | 30 |
| [f/prompts.chat](https://github.com/f/prompts.chat) | 180,688 | none reported | 4 |
| [nextlevelbuilder/ui-ux-pro-max-skill](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) | 168,187 | MIT | 7 |

Skills by repository license:

| License reported by GitHub | Skills |
|---|---|
| MIT | 1,790 |
| Apache-2.0 | 777 |
| none reported | 713 |
| AGPL-3.0 | 150 |
| CC-BY-SA-4.0 | 60 |
| GPL-3.0 | 7 |
| EPL-2.0 | 2 |
| CC-BY-4.0 | 1 |

## Method

1. **Candidates.** 11,628 candidate repositories came from GitHub code search for `SKILL.md` files
   (by folder and by topic), repository search ("claude skills", "agent skills", the skills topics and others),
   `anthropics/skills`, and the GitHub links in 20 community lists of skills. Every query and list
   is in `data/method.json`.
2. **Filter.** GraphQL gave each repository's stars, forks, watchers, age, license, fork and archived flags and
   default branch. Forks, archived repositories and repositories in the exclusion list were dropped
   (11,437 kept). A repository was walked when code search found a SKILL.md in it, its
   name or description mentions skills, or one of the usual skill folders exists on its default branch.
3. **Walk.** Repositories were walked from the most stars down (360 walked). Each repository's git
   tree lists its SKILL.md files; test fixtures, templates and vendored copies were skipped. 6,601
   files were fetched and their YAML frontmatter parsed. Dropped: 94 that did not parse,
   32 without a name or description, 61 with a placeholder name or
   description.
4. **Dedupe.** One row per skill name in a repository (551 duplicates dropped), and a skill
   whose name and description match one kept from a repository with more stars is treated as a copy
   (107 dropped).
5. **Cap.** At most 30 skills per repository (1,210 dropped by the cap), repositories taken
   by stars until there were 3,500 rows. The smallest repository in the index has
   7,720 stars.
6. **Star check.** Repositories whose stars, forks, watchers and age look implausible together are flagged
   (`star_flags` in `data/method.json`); a person reviews each flag. One repository was excluded:

- `morluto/rea`: 508,642 stars and 121,140 forks eight months after it was created (2026-04-14), with 1,882 watchers. That would make it the third most-starred repository on GitHub and the most-forked of the 22 with more than 250,000 stars. GitHub no longer lists any repository's stargazers, so the count cannot be checked (2026-12-23).

To refresh the index:

```bash
gh auth login                                   # the collector calls the GitHub API through gh
python3 scripts/gen_skills.py --cache .cache    # about an hour; writes data/skills.json
python3 scripts/export.py                       # writes the CSV, JSONL and method files
```

## Descriptions, licenses and removal

The index quotes only each skill's name and the short description from its own `SKILL.md`, with the repository,
the path and a link to the source file: directory-style metadata, the same thing a search result or a package
index shows. No skill files are copied here. Each description is quoted from its repository and remains under that
repository's license; `repo_license` and `skill_license` show what each source declares, and every row links to it.

To have a skill removed or corrected, email support@kortix.com or open an issue in this repository.

## Known limitations

- **A snapshot.** Stars, licenses, last updates and descriptions are as of 2026-12-23. Repositories change, move and
  disappear; check the linked file before you rely on a row.
- **Large repositories only.** The 3,500-row cap filled before smaller repositories were reached, so no repository
  under 7,720 stars is in the index, and at most 30 skills come from any one repository.
- **Search limits.** GitHub search returns at most 1,000 results per query, so some repositories with skills were
  never candidates. The git trees of 2 very large repositories
  (sickn33/agentic-awesome-skills, Azure/azure-sdk-for-net) were truncated by GitHub, so some of their skills may be missing.
- **Stars are a repository signal.** A skill in a large repository is not more useful because of its repository's
  stars, and star counts can be inflated.
- **Not reviewed.** A listing is not a review or an endorsement. Skills can ship scripts that an agent runs on your
  machine; read a skill's files before you install it. The install commands were derived from each row and were not
  run as part of this collection.

## License

- The index (selection, order, metadata and derived fields in `data/`): [CC BY 4.0](LICENSE). Credit "Kortix, Agent
  Skills index (2026)" with a link to this repository or to https://agentskillsguide.dev/claude-skills-directory/.
- Each quoted name and description: its repository's license (see above).
- Scripts (`scripts/`): [MIT](scripts/LICENSE).

## Citation

```bibtex
@misc{kortix_agent_skills_index_2026,
  title  = {Agent Skills index: public SKILL.md skills on GitHub},
  author = {Kortix},
  year   = {2026},
  month  = dec,
  url    = {https://github.com/kortix-ai/agent-skills-index},
  note   = {Collected 2026-12-23}
}
```

Also on Hugging Face: [Kortix/agent-skills-index](https://huggingface.co/datasets/Kortix/agent-skills-index).
