from pathlib import Path

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from spotfm import sqlite
from spotfm.spotify import misc as spotify_misc
from spotfm.spotify import plays as plays_module
from spotfm.web.jobs import JobStatus, create_job, get_latest_job, get_running_job, spawn_job
from spotfm.web.pagination import PAGE_SIZE, page_window, pagination_base_url

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter()

_FORM_CONTEXT = "form"


def _form_int(value):
    text = value.strip() if isinstance(value, str) else ""
    return int(text) if text.isdigit() else None


def _form_str(value):
    text = value.strip() if isinstance(value, str) else ""
    return text or None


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
    }
    context.update(extra)
    return context


@router.get("/plays", response_class=HTMLResponse)
async def plays_log_page(request: Request, window: str = "7", page: int = Query(default=1, ge=1)):
    config = request.app.state.config
    if window not in plays_module.FEED_WINDOWS:
        window = plays_module.DEFAULT_FEED_WINDOW
    feed = plays_module.play_feed(window=window, page=page, page_size=PAGE_SIZE)
    pagination = {
        "page": feed["page"],
        "total_pages": feed["total_pages"],
        "total": feed["total"],
        "pages": page_window(feed["page"], feed["total_pages"]),
    }
    return templates.TemplateResponse(
        request,
        "plays.html",
        context=_plays_context(
            request,
            config,
            plays=feed["plays"],
            pagination=pagination,
            base_url=pagination_base_url(request),
            window=window,
            feed_windows=plays_module.FEED_WINDOWS,
        ),
    )


@router.get("/plays/frequent", response_class=HTMLResponse)
async def plays_frequent_page(request: Request):
    config = request.app.state.config
    return templates.TemplateResponse(
        request,
        "plays_frequent.html",
        context=_plays_context(
            request,
            config,
            form_values={**plays_module.resolve_filters(config), "playlist_id": None},
            playlists=spotify_misc.list_playlists(),
        ),
    )


@router.post("/plays/frequent", response_class=HTMLResponse)
async def plays_frequent_query(request: Request):
    config = request.app.state.config
    form = await request.form()
    filters = plays_module.resolve_filters(
        config,
        period=_form_int(form.get("period")),
        plays_minimum=_form_int(form.get("plays_minimum")),
        period_minimum=_form_int(form.get("period_minimum")),
    )
    playlist_id = _form_str(form.get("playlist_id"))
    playlists = spotify_misc.list_playlists()
    # Pre-fill the form with the submitted values so the filters stay iterable
    # from the results view (the form renders above the results table)
    form_values = {**filters, "playlist_id": playlist_id}

    try:
        tracks = plays_module.recent_plays(**filters, playlist_id=playlist_id)
    except ValueError as exc:
        # e.g. period=0 or an absurdly large period from a hand-crafted POST —
        # show the form again with the error instead of an uncaught 500
        return templates.TemplateResponse(
            request,
            "plays_frequent.html",
            context=_plays_context(
                request,
                config,
                state=_FORM_CONTEXT,
                error=str(exc),
                form_values=form_values,
                playlists=playlists,
            ),
        )
    # recent_plays() already returns rows ordered by period_plays DESC

    # Batch-fetch the playlist names for the result rows (1 query per ≤900 tracks)
    names_by_track = plays_module.track_playlist_names(t["id"] for t in tracks)
    for track in tracks:
        track["playlists"] = names_by_track.get(track["id"], [])
    selected_playlist_name = next((name for pid, name in playlists if pid == playlist_id), None)

    return templates.TemplateResponse(
        request,
        "plays_frequent.html",
        context=_plays_context(
            request,
            config,
            state="results",
            tracks=tracks,
            period=filters["period"],
            form_values=form_values,
            playlists=playlists,
            selected_playlist_name=selected_playlist_name,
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
