"""The hidden helper: serves the interface to this computer only."""
import asyncio
import html
import json
import logging
import secrets
import tempfile
import time

from fastapi import FastAPI, Request, UploadFile, Form
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import windows
from .files import Problem, read_json, write_json
from .jobs import Jobs
from .settings import APP
from .textplan import plan
from .voices import Voices

log = logging.getLogger("voiceapp")
WEB = APP / "web"
LARGEST_TEXT = 20 * 1024 * 1024
LARGEST_SOUND = 200 * 1024 * 1024
PREVIEW = 300
TITLE = "My Voice App"
POLICY = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
          "media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class PlanRequest(BaseModel):
    engine: str
    text: str


class JobRequest(BaseModel):
    engine: str
    text: str
    voice: str
    settings: dict = {}


class NameRequest(BaseModel):
    name: str


def create_app(settings, port, show_window=lambda: False):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = secrets.token_urlsafe(24)
    cookie = f"voiceapp{port}"
    listeners = set()
    state = app.state
    state.token, state.listeners, state.last_seen, state.closing = token, listeners, None, False
    state.loop = None

    def announce(what):
        """Called from any thread. Wakes every open window."""
        if state.loop and not state.loop.is_closed():
            state.loop.call_soon_threadsafe(lambda: [queue.put_nowait(what) for queue in list(listeners)])

    voices = Voices(settings)
    jobs = state.jobs = Jobs(settings, voices, announce)
    prefs_file = settings.data / "preferences.json"

    # ----- safety: only our own page may talk to the helper -----
    @app.middleware("http")
    async def guard(request: Request, call_next):
        def refuse(code, text):
            return JSONResponse({"problem": text}, code)
        here = f"127.0.0.1:{port}"
        if request.headers.get("host") != here:
            return refuse(403, "Wrong address.")
        if request.headers.get("origin", f"http://{here}") != f"http://{here}":
            return refuse(403, "Requests from other pages are not allowed.")
        if request.headers.get("sec-fetch-site", "none") not in ("none", "same-origin"):
            return refuse(403, "Requests from other pages are not allowed.")
        if request.url.path.startswith("/api/"):
            header = request.headers.get("x-voice-app", "")
            allowed = secrets.compare_digest(header.encode(), token.encode())
            if request.method == "GET" and not allowed:  # sound players can't send a header
                allowed = secrets.compare_digest(request.cookies.get(cookie, "").encode(), token.encode())
            if not allowed:
                return refuse(401, "This window belongs to an earlier run of the app. Close it and open the app again.")
            limit = LARGEST_SOUND if request.url.path == "/api/voices" else LARGEST_TEXT
            if request.method != "GET":
                size = request.headers.get("content-length", "0")
                if not size.isdigit() or "transfer-encoding" in request.headers:
                    return refuse(411, "The size of the request is missing.")
                if int(size) > limit:
                    return refuse(413, f"That is too big. The limit is {limit // 1024 // 1024} MB.")
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(Problem)
    async def explain(request, error):
        return JSONResponse({"problem": str(error)}, 400)

    @app.exception_handler(Exception)
    async def unexpected(request, error):
        log.error("unexpected problem", exc_info=error)
        text = str(error) if isinstance(error, OSError) else "Something unexpected went wrong. Please try again."
        return JSONResponse({"problem": text}, 500)

    # ----- pages -----
    @app.get("/")
    def page():
        prefs = read_json(prefs_file, {})
        theme = prefs.get("theme") if isinstance(prefs, dict) else None
        text = (WEB / "index.html").read_text(encoding="utf-8")
        text = text.replace("{{token}}", html.escape(token)).replace("{{title}}", TITLE)
        text = text.replace("{{theme}}", theme if theme in ("light", "dark") else "auto")
        response = HTMLResponse(text)
        response.set_cookie(cookie, token, httponly=True, samesite="strict")
        return response

    app.mount("/web", StaticFiles(directory=WEB), name="web")

    @app.get("/favicon.ico")
    def icon():
        return FileResponse(WEB / "icon.png")

    # ----- state -----
    @app.get("/api/ping")
    def ping():
        return {"closing": state.closing}

    @app.post("/api/show")
    def show():
        return {"shown": show_window()}

    @app.get("/api/start")
    def start():
        return {"engines": [engine.describe() for engine in settings.engines.values()], "voices": voices.list(),
                "history": jobs.history(), "progress": jobs.progress(), "prefs": read_json(prefs_file, {})}

    @app.get("/api/history")
    def history():
        return {"history": jobs.history(), "progress": jobs.progress()}

    @app.get("/api/events")
    async def events():
        queue = asyncio.Queue()
        listeners.add(queue)
        state.last_seen = time.monotonic()

        async def stream():
            try:
                yield "retry: 1000\n\n"
                while True:
                    try:
                        what = await asyncio.wait_for(queue.get(), 10)
                    except asyncio.TimeoutError:
                        what = "progress"
                    yield f"event: {what}\ndata: {json.dumps(jobs.progress())}\n\n"
            finally:
                listeners.discard(queue)
                state.last_seen = time.monotonic()
        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/prefs")
    async def save_prefs(request: Request):
        prefs = await request.json()
        if isinstance(prefs, dict):
            await asyncio.to_thread(write_json, prefs_file, prefs)
        return {}

    # ----- speaking -----
    @app.post("/api/plan")
    def make_plan(body: PlanRequest):
        engine = settings.engines.get(body.engine)
        if not engine:
            raise Problem("That model is not set up on this computer.")
        chunks, warnings = plan(body.text, engine.tag_groups())
        power = windows.power()
        ready = jobs.host.is_ready(engine.id)
        free = windows.free_memory_gb()
        other = settings.engines.get(jobs.host.engine_id)
        if other and other.id != engine.id:
            free += other.memory_gb  # it is unloaded before the new one is loaded
        return {"sentences": chunks[:PREVIEW], "total": len(chunks), "warnings": warnings,
                "seconds": round(jobs.estimate(engine, chunks)) if chunks else 0, "power": power,
                "low_memory": not ready and free < engine.memory_gb * 0.6}

    @app.post("/api/jobs")
    def create_job(body: JobRequest):
        return jobs.create(body.engine, body.text, body.voice, body.settings).summary()

    @app.post("/api/stop")
    def stop():
        jobs.stop()
        return {}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        found = jobs.get(job_id)
        fixed = found.fixed
        return {**found.summary(), "text": fixed["text"], "voice": fixed["voice"], "settings": fixed["settings"],
                "seconds_left": round(jobs.time_left(found))}

    @app.post("/api/jobs/{job_id}/resume")
    def resume(job_id: str):
        jobs.resume(job_id)
        return {}

    @app.post("/api/jobs/{job_id}/keep")
    def keep(job_id: str):
        return {"file": str(jobs.keep(job_id))}

    @app.post("/api/jobs/{job_id}/rename")
    def rename_job(job_id: str, body: NameRequest):
        jobs.rename(job_id, body.name)
        return {}

    @app.post("/api/jobs/{job_id}/folder")
    def folder(job_id: str):
        windows.show_in_folder(jobs.sound(job_id))
        return {}

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str):
        jobs.delete(job_id)
        return {}

    @app.get("/api/jobs/{job_id}/sound")
    def sound(job_id: str, download: bool = False):
        path = jobs.sound(job_id)
        return FileResponse(path, media_type="audio/wav", filename=path.name if download else None)

    # ----- voices -----
    @app.get("/api/voices")
    def list_voices():
        return voices.list()

    @app.post("/api/voices")
    def add_voice(file: UploadFile, name: str = Form("")):
        with tempfile.TemporaryDirectory(dir=settings.data) as folder:
            voice, notes = voices.add(file.file, name, settings.data / folder / "sample.wav")
        return {"voice": voice, "notes": notes, "voices": voices.list()}

    @app.get("/api/voices/{voice_id}/sound")
    def voice_sound(voice_id: str):
        path = voices.path(voice_id)
        return FileResponse(path, media_type="audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav")

    @app.post("/api/voices/{voice_id}/rename")
    def rename_voice(voice_id: str, body: NameRequest):
        new = voices.rename(voice_id, body.name)
        jobs.voice_renamed(voice_id, new)
        return {"voice": new, "voices": voices.list()}

    @app.delete("/api/voices/{voice_id}")
    def delete_voice(voice_id: str):
        voices.delete(voice_id)
        return {"voices": voices.list()}

    return app
