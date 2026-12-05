from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from spotfm import sqlite
from spotfm.spotify import plays as plays_module
from spotfm.web.jobs import JobStatus, create_job, get_latest_job, get_running_job, spawn_job

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter()

_FORM_CONTEXT = "form"


def _form_int(value):
    text = value.strip() if isinstance(value, str) else ""
    return int(text) if text.isdigit() else None


def _plays_context(request: Request, config: dict, **extra):
    # Newest play by played_at_ms, not MAX(played_at): text sort breaks when import
    # (second-precision "...00Z") and polled (ms-precision "...00.500Z") timestamps mix
    row = sqlite.select_db(
        sqlite.DATABASE,
        "SELECT COUNT(*), (SELECT played_at FROM plays ORDER BY played_at_ms DESC LIMIT 1) FROM plays",
    ).fetchone()
    total_plays, newest_play = row if row else (0, None)
    context = {
        "state": _FORM_CONTEXT,
        "error": None,
        "state_info": {"total_plays": total_plays, "newest_play": newest_play},
        "cfg": config.get("plays", {}),
        "sync_job": get_latest_job("sync-plays"),
        "JobStatus": JobStatus,
        "defaults": plays_module.resolve_filters(config),
    }
    context.update(extra)
    return context


@router.get("/plays", response_class=HTMLResponse)
async def plays_page(request: Request):
    config = request.app.state.config
    return templates.TemplateResponse(request, "plays.html", context=_plays_context(request, config))


@router.post("/plays", response_class=HTMLResponse)
async def plays_query(request: Request):
    config = request.app.state.config
    form = await request.form()
    filters = plays_module.resolve_filters(
        config,
        period=_form_int(form.get("period")),
        plays_minimum=_form_int(form.get("plays_minimum")),
        period_minimum=_form_int(form.get("period_minimum")),
    )

    tracks = plays_module.recent_plays(**filters)
    # Default order: descending by period plays
    tracks.sort(key=lambda r: r["period_plays"], reverse=True)

    return templates.TemplateResponse(
        request,
        "plays.html",
        context=_plays_context(
            request,
            config,
            state="results",
            tracks=tracks,
            period=filters["period"],
        ),
    )


@router.post("/jobs/sync-plays")
async def start_sync_plays(request: Request):
    existing = get_running_job("sync-plays")
    if existing:
        return RedirectResponse(url=f"/jobs/{existing.id}", status_code=302)

    sp_client = request.app.state.spotify_client
    job = create_job("sync-plays")
    spawn_job(job, plays_module.sync_plays, sp_client.client)
    return RedirectResponse(url=f"/jobs/{job.id}", status_code=302)
