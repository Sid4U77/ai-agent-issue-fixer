"""AI Agent — FastAPI backend.

Exposes the agent loop in ``../agent.py`` over HTTP. A request supplies
the issue text; the backend writes it to a temporary file, runs the
real ``Agent`` (demo backend by default), and returns the diagnosis,
the proposed unified diff, and the reproduction result.

Dry-run by default: files are never modified unless the request sets
``apply: true``. The optional ``repo`` field points at the target code
(default: the project's ``sample_app/``); pass a copy of the repo if
you want to try applying a patch without touching the original.
"""

import io
import os
import re
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

HERE = Path(__file__).parent
PROJECT_DIR = HERE.parent
sys.path.insert(0, str(PROJECT_DIR))

from agent import Agent, DemoBackend, OpenAIBackend  # noqa: E402

DEFAULT_REPO = PROJECT_DIR / "sample_app"

app = FastAPI(
    title="AI Agent",
    description="Plan -> inspect -> propose a patch for an issue, over HTTP.",
)

_REPRO_RE = re.compile(r"expected \$30\.00, got \$([\d.]+)")
_AFTER_RE = re.compile(r"Reproduction after fix: expected \$30\.00, got \$([\d.]+)")


class RunRequest(BaseModel):
    issue: str = Field(..., min_length=1, description="Issue text.")
    apply: bool = Field(
        False,
        description="Apply the proposed patch to the repo (default: dry-run).",
    )
    backend: str = Field(
        "demo",
        description="'demo' (offline, rule-based) or 'openai' (needs OPENAI_API_KEY).",
    )
    model: str = Field("gpt-4o-mini", description="OpenAI model (openai backend only).")
    repo: str | None = Field(
        None,
        description="Target repo directory (default: the project's sample_app/).",
    )


class RunResponse(BaseModel):
    diagnosis: str
    patch: str | None
    reproduction_before: float | None
    reproduction_reproduced: bool | None
    applied: bool
    reproduction_after: float | None
    verified: bool | None
    backend: str
    log: str


@app.get("/health")
def health():
    return {"status": "ok", "default_repo": str(DEFAULT_REPO)}


@app.post("/run", response_model=RunResponse)
def run(req: RunRequest):
    if req.backend not in ("demo", "openai"):
        raise HTTPException(
            status_code=400, detail="backend must be 'demo' or 'openai'."
        )
    repo_path = Path(req.repo) if req.repo else DEFAULT_REPO
    if not repo_path.is_dir():
        raise HTTPException(
            status_code=400, detail=f"repo directory not found: {repo_path}"
        )

    if req.backend == "openai":
        if not os.environ.get("OPENAI_API_KEY"):
            raise HTTPException(
                status_code=400,
                detail="OPENAI_API_KEY is not set; use backend 'demo' or "
                "export the key first.",
            )
        backend = OpenAIBackend(model=req.model)
    else:
        backend = DemoBackend()

    with tempfile.TemporaryDirectory() as tmp:
        issue_file = Path(tmp) / "issue.md"
        issue_file.write_text(req.issue, encoding="utf-8")
        patch_file = Path(tmp) / "patch.diff"
        agent = Agent(
            issue_path=issue_file,
            repo_path=repo_path,
            backend=backend,
            apply=req.apply,
            patch_out=patch_file,
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            exit_code = agent.run()
        log = buf.getvalue()
        patch = (
            patch_file.read_text(encoding="utf-8")
            if patch_file.exists()
            else None
        )

    before_m = _REPRO_RE.search(log)
    before = float(before_m.group(1)) if before_m else None
    reproduced = (before != 30.0) if before is not None else None
    after_m = _AFTER_RE.search(log)
    after = float(after_m.group(1)) if after_m else None
    verified = None
    if req.apply:
        verified = exit_code == 0 and after == 30.0

    # Diagnosis = the backend's reply up to the PROPOSED PATCH fence.
    diagnosis = log
    m = re.search(
        r"\[3/4\] REASON \(backend\)\n(.*?)(?:\nPROPOSED PATCH:|\Z)",
        log,
        re.S,
    )
    if m:
        diagnosis = m.group(1).strip()

    return RunResponse(
        diagnosis=diagnosis,
        patch=patch,
        reproduction_before=before,
        reproduction_reproduced=reproduced,
        applied=req.apply and patch is not None,
        reproduction_after=after,
        verified=verified,
        backend=backend.name,
        log=log,
    )
