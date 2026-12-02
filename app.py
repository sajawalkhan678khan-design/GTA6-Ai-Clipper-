import os, re, uuid, json, shutil, subprocess, threading
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, HttpUrl

BASE = Path(__file__).resolve().parent
CLIPS = BASE / "clips"
CLIPS.mkdir(exist_ok=True)

app = FastAPI(title="GTA6 AI Clipper MVP")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

jobs = {}
lock = threading.Lock()

TIME_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")

def parse_time(value: str) -> int:
    value = value.strip()
    m = TIME_RE.match(value)
    if not m:
        raise ValueError(f"Invalid timestamp: {value}")
    h = int(m.group(1) or 0)
    mi = int(m.group(2))
    s = int(m.group(3))
    if mi > 59 or s > 59:
        raise ValueError(f"Invalid timestamp: {value}")
    return h * 3600 + mi * 60 + s

def safe_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_")
    return name[:80] or "clip"

def log(job_id, message):
    with lock:
        jobs[job_id]["log"].append(message)

def run_clip(job_id, url, start, end, name):
    try:
        start_s = parse_time(start)
        end_s = parse_time(end)
        if end_s <= start_s:
            raise ValueError("End time must be greater than start time.")
        if end_s - start_s > 600:
            raise ValueError("MVP limit: each clip can be up to 10 minutes.")

        out = CLIPS / f"{job_id}_{safe_name(name)}.mp4"
        log(job_id, f"Downloading section {start} → {end} ...")

        cmd = [
            "yt-dlp",
            "--no-playlist",
            "--no-warnings",
            "--newline",
            "--download-sections", f"*{start_s}-{end_s}",
            "--force-keyframes-at-cuts",
            "--merge-output-format", "mp4",
            "-o", str(out),
            url,
        ]

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1
        )
        for line in proc.stdout:
            line = line.strip()
            if line:
                log(job_id, line[-500:])
        code = proc.wait()

        if code != 0 or not out.exists():
            raise RuntimeError("yt-dlp/FFmpeg failed. Check that the YouTube video is public and accessible.")

        with lock:
            jobs[job_id]["status"] = "done"
            jobs[job_id]["files"] = [out.name]
        log(job_id, "Clip ready.")
    except Exception as e:
        with lock:
            jobs[job_id]["status"] = "error"
            jobs[job_id]["error"] = str(e)
        log(job_id, f"ERROR: {e}")

class ClipRequest(BaseModel):
    url: HttpUrl
    start: str
    end: str
    name: str = "clip"

@app.get("/", response_class=HTMLResponse)
def home():
    return FileResponse(BASE / "static" / "index.html")

@app.post("/api/clip")
def create_clip(req: ClipRequest):
    job_id = uuid.uuid4().hex
    with lock:
        jobs[job_id] = {"status": "running", "log": [], "files": [], "error": None}
    threading.Thread(
        target=run_clip,
        args=(job_id, str(req.url), req.start, req.end, req.name),
        daemon=True
    ).start()
    return {"id": job_id}

@app.get("/api/job/{job_id}")
def job(job_id: str):
    with lock:
        data = jobs.get(job_id)
        if not data:
            raise HTTPException(404, "Job not found")
        return data

@app.get("/clips/{filename}")
def download_clip(filename: str):
    path = CLIPS / Path(filename).name
    if not path.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(path, media_type="video/mp4", filename=path.name)

@app.get("/health")
def health():
    return {"ok": True}
