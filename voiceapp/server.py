"""The hidden helper: serves the interface to this computer only."""
import asyncio
import html
import json
import logging
import secrets
import tempfile
import time

from fastapi import Body, FastAPI, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import windows
from .files import Problem, read_json, write_json
from .delivery import copy_recording, new_recording
from .jobs import Jobs
from .perform import START_STRENGTH
from .settings import APP
from .textplan import plan
from .voices import Voices

log = logging.getLogger("voiceapp")
WEB = APP / "web"
LARGEST_TEXT = 20 * 1024 * 1024
LARGEST_SOUND = 200 * 1024 * 1024
LARGEST_RECORDING = 600 * 1024 * 1024  # ten minutes, even from a studio microphone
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


class ConvertRequest(BaseModel):
    begin: float
    end: float
    voice: str
    close: bool = True
    keep_accent: bool = True  # older pages don't send it, and get the method they know
    engine: str = ""
    settings: dict = {}
    strength: float = START_STRENGTH


class PerformanceRequest(BaseModel):
    begin: float
    end: float
    text: str | None = None


class SmoothRequest(BaseModel):
    smooth: float


class StrengthRequest(BaseModel):
    strength: float


class DeliveryRequest(BaseModel):
    job: str
    name: str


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
            limit = {"/api/voices": LARGEST_SOUND, "/api/recordings": LARGEST_RECORDING}.get(request.url.path, LARGEST_TEXT)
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
                "history": jobs.history(), "progress": jobs.progress(), "prefs": read_json(prefs_file, {}), "act": act()}

    def act():
        """What the page needs to know about Act it out."""
        changer = settings.changer
        more = {"can_listen": jobs.performer.can_listen, "start_strength": START_STRENGTH,
                "engine": next((engine.id for engine in settings.engines.values() if engine.best_likeness and not engine.problem()), "")}
        if not changer:
            return {"problem": "None of the models set up on this computer can do this.", "min_sample_seconds": 0, **more}
        return {"problem": changer.problem(), "min_sample_seconds": changer.min_sample_seconds, **more}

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

    def low_memory(engine):
        if jobs.host.is_ready(engine.id):
            return False
        free, other = windows.free_memory_gb(), jobs.engines.get(jobs.host.engine_id)
        if other and other.id != engine.id:
            free += other.memory_gb  # it is unloaded before the new one is loaded
        return free < engine.memory_gb * 0.6

    # ----- speaking -----
    @app.post("/api/plan")
    def make_plan(body: PlanRequest):
        engine = settings.engines.get(body.engine)
        if not engine:
            raise Problem("That model is not set up on this computer.")
        chunks, warnings = plan(body.text, engine.tag_groups())
        power = windows.power()
        return {"sentences": chunks[:PREVIEW], "total": len(chunks), "warnings": warnings,
                "seconds": round(jobs.estimate(engine, chunks)) if chunks else 0, "power": power,
                "low_memory": low_memory(engine)}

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
        more = {}
        if found.act:
            more = {"trim": fixed["trim"], "close": fixed["close"], "seconds": fixed["seconds"], "notes": fixed.get("notes", [])}
        if found.fresh:
            strength = found.state["strength"]
            more.update(strength=strength, version=f"{strength:03d}", doubtful=found.state.get("doubtful", []),
                        version_saved=found.state["status"] == "done" and jobs.performer.version_saved(found))
        if found.state["status"] == "done":
            reason = jobs.delivery.why_not(found)
            drawn = [] if reason else jobs.delivery.shaped(found)
            more.update(why_not_shape=reason, shaped_current=not reason and jobs.delivery.is_saved(found),
                        pieces=pieces(found, drawn))
        return {**found.summary(), "text": fixed["text"], "voice": fixed["voice"], "settings": fixed["settings"],
                "seconds_left": round(jobs.time_left(found)), **more}

    def pieces(found, drawn):
        return [{"n": n, "text": chunk["text"], "mood": chunk["mood"], "shaped": n in drawn,
                 **({"from": chunk["from"], "to": chunk["to"]} if "from" in chunk else {})}
                for n, chunk in enumerate(found.fixed["chunks"], 1)]

    # ----- drawing how a sentence is said -----
    @app.get("/api/jobs/{job_id}/pieces/{n}")
    def open_piece(job_id: str, n: int):
        return jobs.delivery.open(jobs.get(job_id), n)

    @app.post("/api/jobs/{job_id}/pieces/{n}/words")
    def find_words(job_id: str, n: int):
        return jobs.delivery.find_words(jobs.get(job_id), n)

    @app.post("/api/jobs/{job_id}/pieces/{n}/shape")
    def draw(job_id: str, n: int, drawn: dict = Body(...)):
        return {"shaped": jobs.delivery.draw(jobs.get(job_id), n, drawn)}

    @app.get("/api/jobs/{job_id}/pieces/{n}/sound")
    def piece_sound(job_id: str, n: int, plain: bool = False):
        return FileResponse(jobs.delivery.sound(jobs.get(job_id), n, plain), media_type="audio/wav")

    @app.post("/api/jobs/{job_id}/shaped")
    def save_shaped(job_id: str):
        made = jobs.delivery.save_shaped(jobs.get(job_id))
        announce("history")
        return made

    @app.get("/api/jobs/{job_id}/shaped/sound")
    def shaped_sound(job_id: str, download: bool = False):
        path = jobs.shaped_result(job_id)
        return FileResponse(path, media_type="audio/wav", filename=path.name if download else None)

    @app.post("/api/jobs/{job_id}/shaped/folder")
    def shaped_folder(job_id: str):
        windows.show_in_folder(jobs.shaped_result(job_id))
        return {}

    # ----- acting it out -----
    @app.post("/api/recordings")
    def add_recording(file: UploadFile, name: str = Form("")):
        if not settings.changer:
            raise Problem(act()["problem"])
        return new_recording(jobs, jobs.delivery, file.file, name).summary()

    @app.get("/api/jobs/{job_id}/recording")
    def recording(job_id: str):
        return jobs.delivery.recording(acted(job_id))

    @app.get("/api/jobs/{job_id}/recording/sound")
    def recording_sound(job_id: str):
        found = acted(job_id)
        if not jobs.performer.has_recording(found):
            raise Problem("There is no recording in this item.")
        return FileResponse(found.folder / "recording.wav", media_type="audio/wav")

    def acted(job_id):
        found = jobs.get(job_id)
        if not found.act:
            raise Problem("This item was not acted out.")
        return found

    @app.get("/api/jobs/{job_id}/estimate")
    def estimate(job_id: str, begin: float = 0, end: float = 0, engine: str = ""):
        if engine:  # a fresh reading
            chosen = jobs.engine(engine)
            return {"seconds": round(jobs.performer.estimate(acted(job_id), chosen)), "power": windows.power(),
                    "low_memory": low_memory(chosen)}
        seconds = jobs.estimate(settings.changer, [{"from": begin, "to": max(begin, end)}])
        return {"seconds": round(seconds), "power": windows.power()}

    @app.post("/api/jobs/{job_id}/convert")
    def convert(job_id: str, body: ConvertRequest):
        if body.keep_accent:
            return jobs.convert(job_id, body.begin, body.end, body.voice, body.close).summary()
        return jobs.performer.convert(job_id, body.begin, body.end, body.voice, body.engine, body.settings,
                                      body.strength).summary()

    @app.post("/api/jobs/{job_id}/performance")
    def start_performance(job_id: str, body: PerformanceRequest):
        return jobs.performer.start(acted(job_id), body.begin, body.end, body.text)

    @app.get("/api/jobs/{job_id}/performance")
    def performance(job_id: str):
        return jobs.performer.get(acted(job_id))

    @app.post("/api/jobs/{job_id}/performance/smooth")
    def smooth(job_id: str, body: SmoothRequest):
        return jobs.performer.smooth(acted(job_id), body.smooth)

    @app.get("/api/jobs/{job_id}/performance/{n}")
    def performance_piece(job_id: str, n: int):
        return jobs.performer.piece(acted(job_id), n)

    @app.post("/api/jobs/{job_id}/performance/{n}/shape")
    def performance_draw(job_id: str, n: int, drawn: dict = Body(...)):
        return {"shaped": jobs.performer.draw(acted(job_id), n, drawn)}

    @app.get("/api/jobs/{job_id}/performance/{n}/sound")
    def performance_sound(job_id: str, n: int):
        return FileResponse(jobs.performer.sound(acted(job_id), n), media_type="audio/wav")

    @app.post("/api/jobs/{job_id}/strength")
    def strength(job_id: str, body: StrengthRequest):
        found = jobs.get(job_id)
        made = jobs.performer.strength(found, body.strength)
        announce("history")
        return {"strength": made, "version": f"{made:03d}", "pieces": pieces(found, jobs.delivery.shaped(found)),
                "seconds": found.state.get("audio_seconds"), "version_saved": jobs.performer.version_saved(found)}

    @app.post("/api/jobs/{job_id}/version")
    def save_version(job_id: str):
        path = jobs.performer.save_version(jobs.get(job_id))
        announce("history")
        return {"file": str(path)}

    # ----- saved deliveries -----
    @app.get("/api/deliveries")
    def deliveries():
        return jobs.performer.deliveries()

    @app.post("/api/deliveries")
    def save_delivery(body: DeliveryRequest):
        return jobs.performer.save_delivery(body.job, body.name)

    @app.post("/api/deliveries/{delivery_id}/use")
    def use_delivery(delivery_id: str):
        return jobs.performer.use_delivery(delivery_id).summary()

    @app.post("/api/deliveries/{delivery_id}/rename")
    def rename_delivery(delivery_id: str, body: NameRequest):
        jobs.performer.rename_delivery(delivery_id, body.name)
        return {}

    @app.delete("/api/deliveries/{delivery_id}")
    def delete_delivery(delivery_id: str):
        jobs.performer.delete_delivery(delivery_id)
        return {}

    @app.post("/api/jobs/{job_id}/again")
    def again(job_id: str):
        return copy_recording(jobs, acted(job_id)).summary()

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
        found = jobs.get(job_id)
        finished = found.fresh and found.state["status"] == "done"  # show the result, not the app's working file
        windows.show_in_folder(jobs.performer.result_file(found) if finished else jobs.sound(job_id))
        return {}

    @app.delete("/api/jobs/{job_id}")
    def delete_job(job_id: str):
        jobs.delete(job_id)
        return {}

    @app.get("/api/jobs/{job_id}/sound")
    def sound(job_id: str, download: bool = False):
        path = jobs.sound(job_id)
        found, name = jobs.get(job_id), path.name
        if download and found.fresh and found.state["status"] == "done":
            name = jobs.performer.download_name(found)
        return FileResponse(path, media_type="audio/wav", filename=name if download else None)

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
