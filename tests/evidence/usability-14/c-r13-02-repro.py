import asyncio, sys, tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, "/workspace/vanilla-dream/backend")
from app import media, upload_space
from app.upload_space import UploadSpaceMiddleware

base = Path("/tmp/opencode/u14-c-audit/tmp")
base.mkdir(parents=True, exist_ok=True)
pending = base / "pending"
pending.mkdir(parents=True, exist_ok=True)

state = {"free": 1000}
media.disk_free_bytes = lambda directory: state["free"]
upload_space.UPLOAD_SPACE_BATCH_BYTES = 8

events = []
real_reserve_space = media.reserve_space

def wrapped_reserve_space(*a, **kw):
    space = real_reserve_space(*a, **kw)
    orig_note = space.note_written
    def note(written):
        events.append(("note_written", written, state["free"], space.reserved))
        return orig_note(written)
    space.note_written = note
    return space

media.reserve_space = wrapped_reserve_space

settings = SimpleNamespace(
    pending_dir=pending,
    music_dir=base,
    min_free_bytes=0,
    platform_base_url=None,
    platform_internal_token="",
    station_id="",
)
scope = {
    "type": "http",
    "asgi": {"version": "3.0"},
    "http_version": "1.1",
    "method": "POST",
    "scheme": "http",
    "path": "/api/admin/tracks/upload",
    "raw_path": b"/api/admin/tracks/upload",
    "query_string": b"",
    "headers": [(b"content-type", b"multipart/form-data; boundary=x"), (b"transfer-encoding", b"chunked")],
    "client": ("test", 1),
    "server": ("test", 80),
    "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
}

got_chunk = asyncio.Event()
second_result = {}

async def receive():
    return {"type": "http.request", "body": b"a" * 1000, "more_body": False}

async def downstream(scope, receive, send):
    msg = await receive()
    events.append(("downstream_received_chunk", len(msg["body"]), state["free"]))
    got_chunk.set()
    await asyncio.sleep(0.05)  # spool/write delay before the body reaches disk
    events.append(("downstream_writes_chunk", len(msg["body"]), state["free"]))
    state["free"] = max(0, state["free"] - len(msg["body"]))
    events.append(("after_write", 0, state["free"]))
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"{}"})

async def main():
    async def run_first():
        await UploadSpaceMiddleware(downstream)(scope, receive, lambda m: asyncio.sleep(0))
    task = asyncio.create_task(run_first())
    await got_chunk.wait()
    # Before the first chunk is written to disk, a parallel 1000-byte claim succeeds:
    second = real_reserve_space(base, floor_bytes=0)
    try:
        second.ensure(1000)
        second_result["ok"] = True
        second_result["reserved"] = second.reserved
        second_result["free_at_reserve"] = state["free"]
    except Exception as exc:
        second_result["ok"] = False
        second_result["error"] = str(exc)
    await task
    second.release()
    return second_result

res = asyncio.run(main())
print("EVENTS:")
for e in events:
    print(" ", e)
print("SECOND_RESERVATION_DURING_UNWRITTEN_WINDOW:", res)
