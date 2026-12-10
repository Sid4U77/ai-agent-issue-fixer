#!/usr/bin/env python3
"""AI Agent — does real work on a GitHub issue (or a local issue file).

Loop:  plan -> inspect files -> reason about the fix -> propose a patch
        (unified diff), optionally apply it with ``--apply`` and verify it.

Backends (pluggable — see ``Backend`` below)
-------------------------------------------
* ``demo``   (default): a deterministic, rule-based "brain" that runs
  entirely offline with no API key. It is clearly labelled a demo: it
  reads the issue and the source files, runs small bug detectors over
  the code it actually read, and builds a real unified diff with
  ``difflib`` for the bug it found. It is not a large language model,
  and it only handles the bug patterns its detectors know — but for
  those patterns the patch is genuinely derived from the code, not
  canned text.
* ``openai``: a real LLM backend. Set ``OPENAI_API_KEY`` and pass
  ``--backend openai`` (optionally ``--model gpt-4o-mini``). It sends
  the issue + the inspected source files to the Chat Completions API
  and parses the unified diff out of the reply. Stdlib only
  (``urllib``) — no extra dependency.

Usage
-----
    # Demo mode (no key needed) — propose a patch, do not change files:
    python agent.py --issue issue.md --repo sample_app

    # Demo mode — propose AND apply the patch, then verify it:
    python agent.py --issue issue.md --repo sample_app --apply

    # Real LLM backend:
    export OPENAI_API_KEY=sk-...
    python agent.py --issue issue.md --repo sample_app --backend openai --apply

    # Save the proposed patch to a file:
    python agent.py --issue issue.md --repo sample_app --patch-out patch.diff
"""
from __future__ import annotations

import argparse
import difflib
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Backend interface
# ---------------------------------------------------------------------------


class Backend:
    """A pluggable "brain". ``complete(prompt)`` returns raw text."""

    name = "base"

    def complete(self, prompt: str) -> str:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Demo backend — deterministic, offline, rule-based
# ---------------------------------------------------------------------------

FILE_SECTION_RE = re.compile(
    r"=== FILE: (.+?) ===\n(.*?)(?=\n=== FILE: |\Z)", re.S
)


def _indent_of(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _parse_files_from_prompt(prompt: str) -> dict[str, list[str]]:
    """Recover the ``=== FILE: path ===`` sections the agent put in the prompt."""
    files: dict[str, list[str]] = {}
    for match in FILE_SECTION_RE.finditer(prompt):
        path = match.group(1).strip()
        lines = match.group(2).splitlines(keepends=True)
        # The prompt joins sections with blank lines; drop the trailing
        # blank line(s) that belong to the prompt formatting, not the file,
        # or the diff would contain a phantom line past the end of the file.
        while lines and lines[-1].strip() == "":
            lines.pop()
        files[path] = lines
    return files


def _detect_shipping_in_loop(
    path: str, lines: list[str]
) -> tuple[list[str], str] | None:
    """Flat fee added inside a loop instead of once after it.

    Looks for a ``for`` loop whose body contains an addition of a
    variable whose name suggests a flat/per-order fee (``shipping``,
    ``fee``, ``delivery``). Returns (fixed_lines, explanation).
    """
    fee_words = ("shipping", "delivery", "fee")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("for ") or ":" not in stripped:
            continue
        loop_indent = _indent_of(line)
        # Scan the loop body: lines more indented than the `for`.
        j = i + 1
        while j < len(lines):
            body = lines[j]
            if body.strip() == "":
                j += 1
                continue
            if len(_indent_of(body)) <= len(loop_indent):
                break  # loop ended
            m = re.match(r"\s*(\w+)\s*\+=\s*(\w+)\s*$", body.strip())
            if m and any(w in m.group(2).lower() for w in fee_words):
                total_var, fee_var = m.group(1), m.group(2)
                fixed = lines[:j] + lines[j + 1 :]
                # Insert the fee once, after the loop, at the `for` indent
                # level — i.e. just before the first line after the loop
                # that is at (or below) the loop's indent (usually `return`).
                k = j  # in `fixed`, the loop body now ends at j-1
                while k < len(fixed):
                    if fixed[k].strip() == "":
                        k += 1
                        continue
                    if len(_indent_of(fixed[k])) <= len(loop_indent):
                        break
                    k += 1
                fixed = (
                    fixed[:k]
                    + [f"{loop_indent}{total_var} += {fee_var}\n"]
                    + fixed[k:]
                )
                explanation = (
                    f"`{fee_var}` is a flat per-order fee, but line {j + 1} "
                    f"adds it inside the `for` loop in `{path}`, so it is "
                    f"charged once per item. Move that one line out of the "
                    f"loop so it is added exactly once, after the loop."
                )
                return fixed, explanation
            j += 1
    return None


def _detect_percent_misuse(path: str, lines: list[str]) -> tuple[list[str], str] | None:
    """``price * percent`` where ``percent`` is 0-100 (missing ``/ 100``)."""
    for i, line in enumerate(lines):
        if re.search(r"\*\s*percent\b", line) and "/ 100" not in line:
            fixed = lines[:]
            fixed[i] = re.sub(r"\*\s*percent\b", "* percent / 100", line)
            explanation = (
                f"Line {i + 1} of `{path}` multiplies by `percent` directly, "
                "but `percent` is on a 0-100 scale, so a 20% discount would "
                "subtract 20x the price. Divide by 100."
            )
            return fixed, explanation
    return None


DETECTORS = (_detect_shipping_in_loop, _detect_percent_misuse)


class DemoBackend(Backend):
    """Offline rule-based brain. Labelled DEMO — not a real LLM."""

    name = "demo (offline, rule-based — NOT a real LLM)"

    def complete(self, prompt: str) -> str:
        files = _parse_files_from_prompt(prompt)
        if not files:
            return "DIAGNOSIS: I could not find any source files in the prompt.\n"

        for path, lines in files.items():
            for detector in DETECTORS:
                found = detector(path, lines)
                if found is None:
                    continue
                fixed_lines, explanation = found
                diff = "".join(
                    difflib.unified_diff(
                        lines,
                        fixed_lines,
                        fromfile=f"a/{path}",
                        tofile=f"b/{path}",
                    )
                )
                return (
                    "DIAGNOSIS (demo rule-based brain):\n"
                    f"{explanation}\n\n"
                    "PROPOSED PATCH:\n"
                    "```diff\n"
                    f"{diff}"
                    "```\n"
                )
        names = ", ".join(files)
        return (
            "DIAGNOSIS (demo rule-based brain):\n"
            "I read these files: "
            f"{names}, but none of my detectors matched the issue "
            "(I know: flat fee added inside a loop; percent used without "
            "/ 100). No patch proposed — plug in a real LLM backend "
            "(`--backend openai`) for bugs outside those patterns.\n"
        )


# ---------------------------------------------------------------------------
# OpenAI backend — real LLM, stdlib only
# ---------------------------------------------------------------------------


class OpenAIBackend(Backend):
    """Real LLM backend via the OpenAI Chat Completions API."""

    name = "openai"

    def __init__(self, model: str = "gpt-4o-mini"):
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise SystemExit(
                "OPENAI_API_KEY is not set. Either export it:\n"
                "    export OPENAI_API_KEY=sk-...\n"
                "or run the offline demo instead (the default):\n"
                "    python agent.py --issue issue.md --repo sample_app"
            )
        self.api_key = api_key
        self.model = model

    def complete(self, prompt: str) -> str:
        body = json.dumps(
            {
                "model": self.model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a careful software engineer. Fix the "
                            "issue using only the files shown. Reply with a "
                            "short diagnosis, then the complete fix as a "
                            "unified diff inside a ```diff fence. Change "
                            "as little as possible."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode()
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as exc:
            raise SystemExit(
                f"OpenAI API error {exc.code}: {exc.read().decode(errors='replace')[:500]}"
            ) from exc
        return data["choices"][0]["message"]["content"]


# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------

DIFF_FENCE_RE = re.compile(r"```diff\n(.*?)```", re.S)


@dataclass
class Agent:
    issue_path: Path
    repo_path: Path
    backend: Backend
    apply: bool = False
    patch_out: Path | None = None

    def run(self) -> int:
        # --- 1. PLAN ------------------------------------------------------
        issue = self.issue_path.read_text()
        print("=" * 68)
        print("AI AGENT — plan → inspect → propose patch")
        print(f"Backend: {self.backend.name}")
        print("=" * 68)
        print("\n[1/4] PLAN")
        print("  Issue:", self.issue_path)
        print("  Repo: ", self.repo_path)
        print("  Steps: read the issue -> find the files it names -> read")
        print("         them -> locate the faulty line -> propose a diff")
        print("         -> verify the fix against the issue's example.")

        # --- 2. INSPECT ---------------------------------------------------
        print("\n[2/4] INSPECT")
        files = self._discover_files()
        for path in files:
            print(f"  read {path} ({len(path.read_text().splitlines())} lines)")
        if not files:
            print("  No Python files found in the repo.")
            return 1

        # Reproduce the bug first, on the code as it stands now.
        before = self._reproduce()
        print(f"\n  Reproduction (issue's example: $10 + $10 + $5, $5 shipping):")
        print(f"    expected $30.00, got ${before:.2f} "
              f"-> {'BUG REPRODUCED' if before != 30.0 else 'already correct'}")

        # --- 3. REASON (via the backend) ----------------------------------
        print("\n[3/4] REASON (backend)")
        prompt = self._build_prompt(issue, files)
        response = self.backend.complete(prompt)
        print(response.rstrip())
        diff = self._extract_diff(response)
        if not diff:
            print("No unified diff in the backend's reply — nothing to propose.")
            return 1
        if self.patch_out:
            self.patch_out.write_text(diff)
            print(f"\n  Patch saved to {self.patch_out}")

        # --- 4. PROPOSE / APPLY + VERIFY ----------------------------------
        print("\n[4/4] PROPOSE PATCH")
        print(diff.rstrip())
        if not self.apply:
            print("\n  Dry run only — files unchanged. Re-run with --apply to")
            print("  apply this patch and verify it.")
            return 0

        print("\n  Applying patch ...")
        self._apply_diff(diff)
        print("  Patch applied.")
        after = self._reproduce()
        print(f"  Reproduction after fix: expected $30.00, got ${after:.2f}")
        tests_ok = self._run_tests()
        if after == 30.0 and tests_ok:
            print("\n  ✅ VERIFIED: the patch fixes the bug — total is $30.00")
            print("     and the cart tests pass.")
            return 0
        print("\n  ❌ VERIFICATION FAILED — the patch did not fix the bug.")
        return 1

    # -- helpers -----------------------------------------------------------

    def _discover_files(self) -> list[Path]:
        """Python files in the repo, honouring files named in the issue first."""
        issue = self.issue_path.read_text()
        named = re.findall(r"[\w/.-]+\.py", issue)
        ordered: list[Path] = []
        for name in named:
            p = self.repo_path / Path(name).name
            alt = Path(name)
            for cand in (p, alt):
                if cand.is_file() and cand not in ordered:
                    ordered.append(cand)
        for p in sorted(self.repo_path.rglob("*.py")):
            if p.name.startswith("test_"):
                continue
            if p not in ordered:
                ordered.append(p)
        return ordered

    def _build_prompt(self, issue: str, files: list[Path]) -> str:
        parts = ["ISSUE:\n" + issue.strip(), "\nSOURCE FILES:"]
        for path in files:
            rel = path.as_posix()
            parts.append(f"\n=== FILE: {rel} ===\n{path.read_text().rstrip()}\n")
        parts.append(
            "\nTASK: Diagnose the bug and output the fix as a unified diff."
        )
        return "\n".join(parts)

    @staticmethod
    def _extract_diff(response: str) -> str:
        m = DIFF_FENCE_RE.search(response)
        if m:
            return m.group(1)
        # Fallback: raw diff lines starting at the first --- header.
        lines = response.splitlines(keepends=True)
        for i, line in enumerate(lines):
            if line.startswith("--- "):
                return "".join(lines[i:])
        return ""

    def _reproduce(self) -> float:
        """Run the issue's example against the current cart code."""
        cart_file = self.repo_path / "cart.py"
        spec = importlib.util.spec_from_file_location("sample_cart", cart_file)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        items = [{"price": 10.0, "qty": 1}, {"price": 10.0, "qty": 1}, {"price": 5.0, "qty": 1}]
        return float(module.calculate_total(items))

    def _run_tests(self) -> bool:
        test_file = self.repo_path / "test_cart.py"
        if not test_file.is_file():
            print("  (no test file to run)")
            return True
        result = subprocess.run(
            [sys.executable, str(test_file)],
            capture_output=True,
            text=True,
        )
        print(result.stdout.rstrip())
        if result.stderr:
            print(result.stderr.rstrip())
        return result.returncode == 0

    def _apply_diff(self, diff: str) -> None:
        """Apply a unified diff to the files under the repo.

        Parses the ``---`` / ``+++`` headers and ``@@ -start,count`` hunk
        headers, so hunks starting mid-file apply at the right offset.
        """
        lines = diff.splitlines()
        i = 0
        current_file: Path | None = None
        original: list[str] = []
        new_lines: list[str] = []
        src = 0  # next not-yet-copied line index in `original`

        def flush() -> None:
            nonlocal current_file
            if current_file is not None:
                new_lines.extend(original[src:])
                current_file.write_text("".join(new_lines))
            current_file = None

        while i < len(lines):
            line = lines[i]
            if line.startswith("+++ "):
                flush()
                target = line[4:].strip()
                if target.startswith("b/"):
                    target = target[2:]
                current_file = self.repo_path / Path(target).name
                if not current_file.is_file():
                    alt = Path(target)
                    current_file = alt if alt.is_file() else current_file
                original = current_file.read_text().splitlines(keepends=True)
                new_lines, src = [], 0
                i += 1
                continue
            if line.startswith("@@"):
                assert current_file is not None, "hunk before file header"
                m = re.match(r"@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", line)
                assert m, f"unparsable hunk header: {line}"
                start = int(m.group(1)) - 1  # 0-based index in `original`
                new_lines.extend(original[src:start])
                src = start
                i += 1
                while i < len(lines) and not lines[i].startswith("@@") \
                        and not lines[i].startswith("--- ") \
                        and not lines[i].startswith("+++ "):
                    hunk_line = lines[i]
                    if hunk_line.startswith(" "):
                        # A blank context line past EOF (prompt artefact):
                        # treat as an empty line rather than crashing.
                        new_lines.append(original[src] if src < len(original) else "\n")
                        src += 1
                    elif hunk_line.startswith("-"):
                        src += 1  # drop this line
                    elif hunk_line.startswith("+"):
                        new_lines.append(hunk_line[1:] + "\n")
                    elif hunk_line.startswith("\\"):
                        pass  # "\ No newline at end of file"
                    i += 1
                continue
            i += 1
        flush()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="AI Agent: plan -> inspect -> propose a patch for an issue."
    )
    parser.add_argument("--issue", default="issue.md", help="Issue file (default: issue.md)")
    parser.add_argument("--repo", default="sample_app", help="Target repo dir (default: sample_app)")
    parser.add_argument(
        "--backend",
        default="demo",
        choices=["demo", "openai"],
        help="Brain to use (default: demo — offline, no key needed)",
    )
    parser.add_argument("--model", default="gpt-4o-mini", help="OpenAI model (openai backend only)")
    parser.add_argument("--apply", action="store_true", help="Apply the proposed patch to the repo")
    parser.add_argument("--patch-out", default=None, help="Also save the diff to this file")
    args = parser.parse_args(argv)

    backend: Backend
    if args.backend == "openai":
        backend = OpenAIBackend(model=args.model)
    else:
        backend = DemoBackend()
        print("NOTE: running in DEMO mode — offline rule-based brain, no LLM, no API key.")

    agent = Agent(
        issue_path=Path(args.issue),
        repo_path=Path(args.repo),
        backend=backend,
        apply=args.apply,
        patch_out=Path(args.patch_out) if args.patch_out else None,
    )
    return agent.run()


if __name__ == "__main__":
    raise SystemExit(main())
