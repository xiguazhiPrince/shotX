"""开发用：验证可用的录制容器/编码组合。"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst, GLib

Gst.init(None)
Gst.debug_set_active(False)
base = Path(__file__).resolve().parent.parent / ".cache"
base.mkdir(exist_ok=True)

CASES = {
    "mkv-h264": lambda out: (
        "videotestsrc is-live=true num-buffers=90 pattern=smpte ! videoconvert "
        "! videorate ! videoscale ! video/x-raw,format=I420,width=1280,height=720,framerate=30/1 "
        "! x264enc tune=zerolatency speed-preset=veryfast bitrate=4000 key-int-max=60 "
        f'! matroskamux ! filesink location="{out}"'
    ),
    "webm-vp8": lambda out: (
        "videotestsrc is-live=true num-buffers=90 pattern=smpte ! videoconvert "
        "! videorate ! videoscale ! video/x-raw,format=I420,width=1280,height=720,framerate=30/1 "
        "! vp8enc deadline=1 cpu-used=8 target-bitrate=4000000 threads=4 "
        f'! webmmux ! filesink location="{out}"'
    ),
}

for name, builder in CASES.items():
    out = base / f"test-{name}.bin"
    if out.exists(): out.unlink()
    desc = builder(out)
    print("====", name, flush=True)
    pipeline = Gst.parse_launch(desc)
    loop = GLib.MainLoop()
    errors = []
    def on_bus(bus, msg):
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error(); errors.append(err.message); print("ERR", err.message, flush=True); loop.quit(); return False
        if msg.type == Gst.MessageType.EOS:
            loop.quit(); return False
        return True
    pipeline.get_bus().add_watch(GLib.PRIORITY_DEFAULT, on_bus)
    started = time.time()
    pipeline.set_state(Gst.State.PLAYING)
    GLib.timeout_add_seconds(10, loop.quit)
    loop.run()
    pipeline.set_state(Gst.State.NULL)
    print("case", name, "size", out.stat().st_size if out.exists() else 0,
          "secs", round(time.time()-started, 2), "errors", errors, flush=True)
    if out.exists():
        print("header", out.read_bytes()[:16], flush=True)
