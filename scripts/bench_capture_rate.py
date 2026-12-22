"""Run a bench_speed.py as if the client captured the screen only every PERIOD seconds.

    python scripts/bench_capture_rate.py scripts/bench_speed.py 0.2 --scenario click --runs 10

A changed screen is sent on the client's next capture, not the moment it changes.
"""

import pathlib
import sys

src = pathlib.Path(sys.argv[1]).resolve()
period = float(sys.argv[2])
code = src.read_text(encoding="utf-8")
render = "await asyncio.sleep(args.render_ms / 1000)\n            "
old = render + "await frame("
assert code.count(old) == 1
wait = f"await asyncio.sleep({period} - (time.monotonic() - t0) % {period})\n            "
code = code.replace(old, render + wait + "await frame(")
sys.argv = [str(src)] + sys.argv[3:]
sys.path.insert(0, str(src.parent))
exec(compile(code, str(src), "exec"), {"__name__": "__main__", "__file__": str(src)})
