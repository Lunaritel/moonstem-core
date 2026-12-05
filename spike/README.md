# Phase 13a renderer spike

> Phase 13b removed Cytoscape from the app. The `cy` side of this spike needs the old vendor file back:
> `git show 12699e0:moonstem/studio/web/vendor/cytoscape.min.js > moonstem/studio/web/vendor/cytoscape.min.js`.

Question: is a small custom canvas-2D renderer clearly lighter and faster than the Cytoscape map?
This folder is a throwaway benchmark. It is not part of the package.

## Run it

```
# 1. make the data (point MOONSTEM_DB at a COPY of your database, never the real one)
set MOONSTEM_DB=C:\path\to\copy.db        (PowerShell: $env:MOONSTEM_DB="C:\path\to\copy.db")
python spike/make_data.py                 # writes spike/data-real.js and spike/data-5000.js (git-ignored)

# 2. serve the repo root (the page loads Cytoscape from moonstem/studio/web/vendor)
python -m http.server 8765

# 3. open one of these in Chrome/Edge, wait ~10 s for "done"
http://localhost:8765/spike/index.html?r=canvas&d=real&bench=1
http://localhost:8765/spike/index.html?r=cy&d=real&bench=1
http://localhost:8765/spike/index.html?r=canvas&d=5000&bench=1
http://localhost:8765/spike/index.html?r=cy&d=5000&bench=1
```

Leave off `&bench=1` to just play: drag to pan, wheel to zoom, hover a dot for its title.
For fair numbers use one fresh tab per run, keep it in front (hidden tabs stop animating), and close other heavy tabs.
Results are shown in the overlay and in the console as `window.BENCH`.

## What is measured

Layout is computed once in JS (seeded, ~300 steps) and both renderers use the same positions, so only drawing differs.

| field | meaning |
|---|---|
| layoutMs | time of the JS force layout (same for both renderers) |
| firstDrawMs | build the renderer + first picture painted |
| frames, fpsAvg | animation frames during the scripted 6 s camera move, and average frames per second |
| p95FrameMs, maxFrameMs | time between frames: 95th percentile and worst (bigger = stutter) |
| idleFrames | animation-frame callbacks that still ran in 3 s of doing nothing (0 = fully idle, ideal) |
| heapMB | JS heap in use at the end (Chromium only; does not count Cytoscape's or canvas's native memory) |

The camera script: 1 s at the fit view, 2.5 s dive to 6x toward the biggest cluster while panning, 0.5 s hold, 2 s back out.
Frame timing uses the browser's own frame timestamps, so a slow draw in either renderer shows up as longer frames.

Notes
- `idleFrames` counts every `requestAnimationFrame` callback (a small wrapper is installed before Cytoscape loads).
- The canvas hub does not breathe, so the page can go truly idle. A breathing hub would need a slow timer.
- Cytoscape uses `haystack` edges (its cheapest line style) to keep the comparison fair.
