# Moonstem

A self-organising memory network for AI. The AI stores small linked pieces of knowledge.
Cheap code-based search hands back only the context it needs, so it spends almost no tokens.

> Public copy of the core engine and Studio map. Built with AI coding agents (Claude Code): I designed it, directed the agents, and tested it (168 automated tests).

- Plan and status: [`docs/PLAN.md`](docs/PLAN.md)
- Concepts explained: [`docs/LEARN.md`](docs/LEARN.md)

## Connect it to Claude Code (and OpenCode)

```sh
pip install -e ".[mcp]" --config-settings editable_mode=compat   # Moonstem + the MCP library
python -m moonstem install                                      # hook + MCP server, all projects
# restart Claude Code
python -m moonstem uninstall                                    # undo (your memory is kept)
```

`install` also turns on **meaning search** (a 31 MB model, downloaded once): it finds notes
by meaning, not just matching words. `python -m moonstem semantic status|disable` to check or
turn it off.

It also starts a small **background service** (~40 MB RAM) so the per-message recall takes
~0.1–0.25 s instead of seconds: `python -m moonstem daemon status|stop`. It quits by itself after
30 idle minutes and restarts when needed.

If OpenCode is installed, `install` also connects it: same memory, same tools, plus a recall
plugin. Both AIs share one brain.

After that, every message you send gets a small auto-recalled memory block (when there's
something relevant). Claude can search deeper and save new notes with the `memory_*` tools.

## Moonstem Studio

```sh
pip install -e ".[studio]"          # pywebview (uses the Edge engine built into Windows)
python -m moonstem studio           # opens the window
python -m moonstem shortcut         # Start menu + desktop shortcut (--remove to delete)
```

A map of your memory: notes as points, sections as regions, bridges ringed, one map per
universe. Type a question in the top bar to see exactly what your AI would recall: the notes
light up in moonlight, with the links the search travelled and the memory block it would get.

## Quick start

Requires Python 3.10+. There are no dependencies to install. Data lives in `~/.moonstem/moonstem.db`.

```sh
python -m unittest -v                     # run the tests
python -m tests.eval                      # recall quality report

python -m moonstem add "Mitochondria" "Makes ATP for the cell." --space school --tags biology
python -m moonstem universe Varn            # a fictional world: its own universe
python -m moonstem add "King Aldric" "King of Varn." --universe varn --kind character
python -m moonstem search "cell energy"     # searches the 'real' universe only
python -m moonstem search king --universe all
python -m moonstem add "Cells" "Part of [[Biology]]. #bio" --space school   # link + stub + tag
python -m moonstem similar <id>             # most similar notes, with scores
python -m moonstem merge <keep_id> <drop_id>
python -m moonstem recall "what's on my biology test"          # ranked notes + why each was found
python -m moonstem context "biology test" --budget 800         # what the AI receives
python -m moonstem clusters                 # the self-organised sections (30+ notes)
python -m moonstem bridges                  # notes that sit between sections
python -m moonstem rename-cluster <id> "Biology"
python -m moonstem history
python -m moonstem undo
```

From Python:

```python
from moonstem import Vault

with Vault() as v:   # uses ~/.moonstem/moonstem.db
    n = v.remember("Mitochondria", "Makes ATP for the cell.", space="school", tags=["biology"])
    for hit in v.search("cell energy"):
        print(hit.score, hit.node.title)
```
