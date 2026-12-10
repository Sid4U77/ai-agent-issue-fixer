# AI Agent — an agent that does real work on a GitHub issue

A small command-line agent that takes an **issue description** (a GitHub
issue pasted into a file, or a local `issue.md`), reads the relevant code,
reasons about the fix, and outputs a **proposed patch as a unified diff**.
With `--apply` it applies the patch and verifies the fix by re-running the
issue's example and the target repo's tests.

## What it does — the loop

```
plan → inspect files → reason about the fix → propose a patch → verify
```

1. **Plan** — reads the issue, works out which files it names.
2. **Inspect** — reads those Python files, then *reproduces* the bug
   using the issue's own example (expected vs. actual total).
3. **Reason** — hands the issue + the source files to a backend (below).
4. **Propose** — the backend returns a diagnosis and a unified diff.
5. **Verify** — with `--apply`, the agent applies the diff, re-runs the
   reproduction and the tests, and reports pass/fail.

## Tech stack

- **Python 3, standard library only** — no dependencies to install
  (`argparse`, `difflib`, `urllib`, `importlib`, `subprocess`).
- **Pluggable backend interface** — `Backend.complete(prompt) -> str`.
  Two backends ship in `agent.py`:
  - `DemoBackend` — **offline demo mode (the default)**. A deterministic,
    rule-based "brain": it reads the files from the prompt, runs small bug
    detectors over the code it actually read (e.g. a flat fee added
    inside a loop; a percent used without `/ 100`), and builds a real
    unified diff with `difflib`. It is **clearly labelled a demo, not a
    real LLM**, and it only handles the patterns its detectors know —
    but for those patterns the patch is genuinely derived from the code,
    not canned text.
  - `OpenAIBackend` — a **real LLM** backend (OpenAI Chat Completions
    API, stdlib `urllib` only). It sends the issue + inspected files to
    the model and parses the unified diff out of the reply.

## The sample bug

`sample_app/cart.py` is a tiny shopping-cart module with a real bug:
`calculate_total()` adds the flat `$5` shipping fee **inside** the loop
over the items, so it is charged once per item instead of once per order.
`issue.md` describes it: three items ($10 + $10 + $5 = $25 of goods)
should total **$30.00**, but the buggy code returns **$40.00**.
`sample_app/test_cart.py` has three tests that fail before the fix and
pass after it.

## Run it

No API key needed, nothing to install:

```bash
cd ai-agent

# 1. Demo mode — propose a patch, change nothing:
python agent.py --issue issue.md --repo sample_app

# 2. Demo mode — apply the patch and verify it:
python agent.py --issue issue.md --repo sample_app --apply

# 3. Save the proposed patch to a file instead of / in addition to applying:
python agent.py --issue issue.md --repo sample_app --patch-out patch.diff
```

Expected output of the demo run: the agent reproduces the bug
(`expected $30.00, got $40.00`), diagnoses the shipping-in-a-loop bug,
and proposes this patch:

```diff
--- a/sample_app/cart.py
+++ b/sample_app/cart.py
@@ -14,5 +14,5 @@
     total = 0.0
     for item in items:
         total += item["price"] * item["qty"]
-        total += shipping
+    total += shipping
     return total
```

With `--apply` it then reports `✅ VERIFIED` — the reproduction returns
`$30.00` and all three cart tests pass. (The shipped `sample_app/cart.py`
is the *buggy* version, so the demo works straight out of the box; after
an `--apply` run, re-running the demo will report the code is already
correct and propose no patch.)

### Try it on your own issue

```bash
# Point it at any issue file and any folder of Python files:
python agent.py --issue path/to/your-issue.md --repo path/to/your-code --apply
```

The demo brain only auto-fixes the patterns its detectors know. For
anything else, plug in a real LLM (below) — the agent loop, the diff
parsing/applying, and the verification are the same either way.

## Plug in a real LLM

```bash
export OPENAI_API_KEY=sk-...        # your OpenAI API key
python agent.py --issue issue.md --repo sample_app --backend openai --apply

# Use a different model:
python agent.py --issue issue.md --repo sample_app --backend openai --model gpt-4o
```

No key is ever written to a file by this project — the key is read from
the `OPENAI_API_KEY` environment variable only, at run time. To add
another provider, implement the tiny `Backend` interface in `agent.py`
(one method, `complete(prompt) -> str`) and add it to the `--backend`
choices in `main()`.

## Files

| File | What it is |
| --- | --- |
| `agent.py` | The agent loop + both backends + diff apply/verify |
| `issue.md` | The sample issue (cart total too high) |
| `sample_app/cart.py` | Sample target repo — the buggy cart code |
| `sample_app/test_cart.py` | Tests: fail before the fix, pass after it |
| `sample_app/__init__.py` | Package marker |
| `patch.diff` | The patch the demo run proposed (regenerated on each run) |
| `requirements.txt` | Empty — stdlib only, nothing to install |
| `README.md` | This file |

## HTTP backend

`backend/` serves the agent loop over HTTP with FastAPI + uvicorn. A
request supplies the issue text; the backend runs the real `Agent`
from `agent.py` (demo backend by default) and returns the diagnosis,
the proposed unified diff, and the reproduction result. **Dry-run by
default** — files are never modified unless the request sets
`"apply": true`.

```bash
cd ai-agent
# The agent itself is stdlib-only; the backend adds FastAPI + uvicorn:
pip install -r backend/requirements.txt

# Start the server
uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

Endpoints:

| Endpoint | What it does |
|---|---|
| `GET /health` | Status and the default target repo (`sample_app/`) |
| `POST /run` | Run the agent on an issue; returns diagnosis, patch, reproduction, and (if applied) verification |

```bash
# Dry-run on the sample issue (files unchanged):
curl -X POST http://127.0.0.1:8000/run \
  -H 'Content-Type: application/json' \
  -d '{"issue": "Shipping is charged once per item instead of once per order. Three items ($10 + $10 + $5) should total $30.00 but total $40.00. The code is probably in sample_app/cart.py, in calculate_total()."}'
# -> {"diagnosis": "DIAGNOSIS (demo rule-based brain): `shipping` is a flat ...",
#     "patch": "--- a/.../cart.py\n+++ b/...", "reproduction_before": 40.0,
#     "reproduction_reproduced": true, "applied": false, ...}

# Apply the patch and verify it (against the project's sample_app):
curl -X POST http://127.0.0.1:8000/run \
  -H 'Content-Type: application/json' \
  -d '{"issue": "<same issue text>", "apply": true}'
# -> {"applied": true, "reproduction_after": 30.0, "verified": true}

# Point at a different repo, or use the real LLM backend:
#   {"issue": "...", "repo": "/path/to/your-code"}
#   {"issue": "...", "backend": "openai"}   # needs OPENAI_API_KEY set
```

Notes:

- The `log` field in the response carries the agent's full console
  output (plan → inspect → reason → propose/verify).
- The `repo` field is optional and defaults to `sample_app/`. If you
  apply a patch to a copy of a repo placed outside this project, the
  project's own test runner may fail to import the copy (its
  `test_cart.py` imports `sample_app.cart` from the project root) —
  the patch still applies and the reproduction result is still
  reported, but `verified` will be `false` in that case.

## Limitations (honest ones)

- The demo brain is rule-based, not an LLM: it fixes the bug patterns
  it knows (flat fee in a loop, percent without `/ 100`) and says so
  when it can't match one.
- The built-in diff applier handles the unified diffs this agent
  produces (single-file `---`/`+++` hunks); it is not a general `patch`.
- Verification re-runs the issue's example and the repo's tests — it
  proves the reported case is fixed, not that every edge case is.
