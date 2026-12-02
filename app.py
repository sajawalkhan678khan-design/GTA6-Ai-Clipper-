import os
import re
import uuid
import shutil
import subprocess
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, HttpUrl


BASE = Path(__file__).resolve().parent
CLIPS = BASE / "clips"
CLIPS.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="GTA6 AI Clipper MVP")

app.mount(
    "/static",
    StaticFiles(directory=BASE / "static"),
    name="static"
)

jobs = {}
lock = threading.Lock()


def parse_time(value: str) -> int:
    value = value.strip()

    # Seconds only
    if value.isdigit():
        return int(value)

    parts = value.split(":")

    try:
        if len(parts) == 2:
            minutes = int(parts[0])
            seconds = int(parts[1])

            if seconds > 59:
                raise ValueError

            return minutes * 60 + seconds

        if len(parts) == 3:
            hours = int(parts[0])
            minutes = int(parts[1])
            seconds = int(parts[2])

            if minutes > 59 or seconds > 59:
                raise ValueError

            return hours * 3600 + minutes * 60 + seconds

    except ValueError:
        pass

    raise ValueError(f"Invalid timestamp: {value}")


def safe_name(name: str) -> str:
    name = re.sub(
        r"[^A-Za-z0-9._-]+",
        "_",
        name
    ).strip("_")

    return name[:80] or "clip"


def update_job(job_id, **values):
    with lock:
        if job_id in jobs:
            jobs[job_id].update(values)


def add_log(job_id, message):
    with lock:
        if job_id in jobs:
            jobs[job_id]["log"].append(message)


def run_clip(job_id, url, start, end, name):

    temp_dir = CLIPS / f"temp_{job_id}"
    temp_dir.mkdir(parents=True, exist_ok=True)

    try:
        start_seconds = parse_time(start)
        end_seconds = parse_time(end)

        if end_seconds <= start_seconds:
            raise ValueError(
                "End time must be greater than start time."
            )

        duration = end_seconds - start_seconds

        if duration > 600:
            raise ValueError(
                "Maximum clip length is 10 minutes."
            )

        output_name = (
            f"{job_id}_{safe_name(name)}.mp4"
        )

        output_path = CLIPS / output_name

        add_log(
            job_id,
            f"Starting clip: {start} → {end}"
        )

        # Check yt-dlp
        yt_dlp_path = shutil.which("yt-dlp")

        if not yt_dlp_path:
            raise RuntimeError(
                "yt-dlp is not installed on the server."
            )

        # Check FFmpeg
        ffmpeg_path = shutil.which("ffmpeg")

        if not ffmpeg_path:
            raise RuntimeError(
                "FFmpeg is not installed on the server."
            )

        add_log(
            job_id,
            "Downloading video..."
        )

        command = [
            yt_dlp_path,

            "--no-playlist",
            "--no-warnings",
            "--newline",

            "--merge-output-format",
            "mp4",

            "--download-sections",
            f"*{start_seconds}-{end_seconds}",

            "--force-keyframes-at-cuts",

            "-o",
            str(output_path),

            url
        ]

        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )

        if process.stdout:

            for line in process.stdout:

                line = line.strip()

                if line:
                    add_log(
                        job_id,
                        line[-500:]
                    )

        return_code = process.wait()

        if return_code != 0:
            raise RuntimeError(
                "yt-dlp failed. Make sure the YouTube video is public and accessible."
            )

        # yt-dlp can sometimes create a slightly different filename,
        # so find the generated MP4 if the expected one isn't there.
        if not output_path.exists():

            mp4_files = list(
                CLIPS.glob(
                    f"{job_id}_*.mp4"
                )
            )

            if mp4_files:
                output_path = mp4_files[0]

            else:
                raise RuntimeError(
                    "Clip was not created. FFmpeg/yt-dlp may have failed."
                )

        update_job(
            job_id,
            status="done",
            files=[output_path.name],
            error=None
        )

        add_log(
            job_id,
            "Clip ready."
        )

    except Exception as error:

        update_job(
            job_id,
            status="error",
            error=str(error)
        )

        add_log(
            job_id,
            f"ERROR: {error}"
        )

    finally:

        try:
            if temp_dir.exists():
                shutil.rmtree(
                    temp_dir,
                    ignore_errors=True
                )
        except Exception:
            pass


class ClipRequest(BaseModel):
    url: HttpUrl
    start: str
    end: str
    name: str = "clip"


@app.get("/", response_class=HTMLResponse)
def home():

    index_file = BASE / "static" / "index.html"

    if not index_file.exists():
        raise HTTPException(
            status_code=500,
            detail="static/index.html not found."
        )

    return FileResponse(index_file)


@app.post("/api/clip")
def create_clip(request: ClipRequest):

    job_id = uuid.uuid4().hex

    with lock:

        jobs[job_id] = {
            "status": "running",
            "log": [],
            "files": [],
            "error": None
        }

    thread = threading.Thread(
        target=run_clip,
        args=(
            job_id,
            str(request.url),
            request.start,
            request.end,
            request.name
        ),
        daemon=True
    )

    thread.start()

    return {
        "id": job_id
    }


@app.get("/api/job/{job_id}")
def get_job(job_id: str):

    with lock:

        job_data = jobs.get(job_id)

        if not job_data:
            raise HTTPException(
                status_code=404,
                detail="Job not found"
            )

        return job_data


@app.get("/clips/{filename}")
def download_clip(filename: str):

    # Prevent path traversal
    safe_filename = Path(filename).name

    file_path = CLIPS / safe_filename

    if not file_path.exists():
        raise HTTPException(
            status_code=404,
            detail="File not found"
        )

    return FileResponse(
        file_path,
        media_type="video/mp4",
        filename=safe_filename
    )


@app.get("/health")
def health():

    return {
        "ok": True,
        "service": "GTA6 AI Clipper"
    }
