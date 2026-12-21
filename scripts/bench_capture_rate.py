# Freefall's own bench, but a changed screen is only captured on the client's next capture tick.
import sys, runpy, pathlib, tempfile
src=pathlib.Path(sys.argv[1]).resolve(); period=float(sys.argv[2])
code=src.read_text(encoding='utf-8')
old="await asyncio.sleep(args.render_ms / 1000)\n            await frame("
assert code.count(old)==1
code=code.replace(old,f"await asyncio.sleep(args.render_ms / 1000)\n            await asyncio.sleep({period} - (time.monotonic() - t0) % {period})\n            await frame(")
sys.argv=[str(src)]+sys.argv[3:]
sys.path.insert(0,str(src.parent))
g={'__name__':'__main__','__file__':str(src)}
exec(compile(code,str(src),'exec'),g)
