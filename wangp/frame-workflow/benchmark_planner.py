"""Benchmark both installed local planning options on synthetic, labeled pairs."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import statistics
import tempfile
import time
from uuid import uuid4

from PIL import Image, ImageDraw

import engine
import planner
import telemetry


def draw(path: Path, subject: str, palette, position: int):
    image = Image.new("RGB", (640, 360), palette[0])
    d = ImageDraw.Draw(image)
    x, y, ink = 170 + position * 70, 225, palette[1]
    if subject == "boat":
        d.rectangle((0, 180, 640, 360), fill=palette[2])
        for i in range(0, 640, 55):
            d.arc((i, 300, i + 40, 310), 0, 180, fill="white", width=2)
        d.polygon([(x-63,y),(x+70,y),(x+42,y+29),(x-29,y+29)], fill=ink)
        d.polygon([(x,y-85),(x,y-10),(x+52,y-10)], fill=ink, outline="white", width=3)
    elif subject == "bicycle":
        d.rectangle((0, 273, 640, 360), fill=palette[2])
        for t in (x-55, x+55):
            d.ellipse((t-35,y-17,t+35,y+53), outline="#22232a", width=7)
        d.line([(x-55,y+18),(x-7,y-33),(x+55,y+18),(x-55,y+18)], fill=ink, width=8)
    elif subject == "mountain":
        d.polygon([(0,300),(210,60),(430,290),(567,110),(640,280),(640,360),(0,360)], fill=ink)
    else:
        d.ellipse((x-58,y-105,x+58,y+11), fill=ink)
        d.rectangle((x-40,y+15,x+55,y+55), fill=palette[2])
    image.save(path)


def fixtures(root):
    out = []
    styles = {
        "first_last": "保持同一条纸船和水面，连贯呈现它在水上的漂移。",
        "reference": "接下来拍新的河段，船身和帆沿用较早画面里的设计，构图可以变化。",
        "first": "从纸船镜头起步，水面继续漂动。下一张图是后续独立镜头，到了再硬切。",
        "text": "这里需要一个纯抽象的光晕过渡，不出现两张图中的实物。",
    }
    for i in range(5):
        tint = ("skyblue", "khaki", "powderblue", "thistle", "lightsteelblue")[i]
        hue = ("crimson", "orange", "blue", "purple", "green")[i]
        palette = (tint, hue, "teal")
        for expected in planner.ROUTES:
            folder = root / f"{expected}-{i}"
            folder.mkdir()
            older = folder / "0.png"
            start = folder / "1.png"
            end = folder / "2.png"
            draw(older, "boat", palette, 0)
            if expected == "first_last":
                draw(start, "boat", palette, 1)
                draw(end, "boat", palette, 2)
            elif expected == "reference":
                draw(start, "mountain", ("bisque","slategray","olivedrab"), 0)
                draw(end, "boat", ("mistyrose",hue,"royalblue"), 3)
            elif expected == "first":
                draw(start, "boat", palette, 1)
                draw(end, "bicycle", ("lightyellow","seagreen","gray"), 3)
            else:
                draw(start, "mountain", palette, 1)
                draw(end, "bicycle", ("plum","navy","gray"), 1)
            project = {"style":styles[expected], "actual_seconds":124/24,
                       "images":[{"name":file.name,"thumbnail":file.name} for file in (older,start,end)]}
            out.append((expected, project, folder))
    return out


async def wait_idle(wan):
    while True:
        queue = await wan.action("wangp_session", "list_queue", limit=1)
        if not queue["total_count"]:
            return
        await asyncio.sleep(5)


async def run(model, wan, cases):
    routes, times, samples = [], [], []
    await wait_idle(wan)
    async def measure():
        while True:
            samples.append(await telemetry.sample())
            await asyncio.sleep(1)
    if model == "4b":
        for _, project, folder in cases:
            for asset in project["images"]:
                asset["media_id"] = await wan.upload(folder/asset["thumbnail"],f"{folder.name}-{asset['thumbnail']}")
    monitor = asyncio.create_task(measure())
    try:
        async with planner.Planner(wan,model) as agent:
            for expected, project, folder in cases:
                if (await wan.action("wangp_session","list_queue",limit=1))["total_count"]:
                    raise RuntimeError("A WanGP job started. Stopped the benchmark so it can proceed.")
                start = time.monotonic()
                plan = await agent.plan(project,folder,1)
                if plan:
                    planner.Plan.model_validate(plan).check(1)
                routes.append({"expected":expected,"actual":plan["route"] if plan else None,
                               "uncertain":plan["uncertain"] if plan else True,
                               "earlier_reference": bool(plan and 0 in plan["refs"])})
                times.append(round(time.monotonic()-start,3))
                print(model, folder.name, routes[-1],times[-1],flush=True)
    finally:
        monitor.cancel()
        await asyncio.gather(monitor,return_exceptions=True)
    return {"model":model,"correct":sum(x["expected"]==x["actual"] for x in routes),
            "cases":len(cases),"uncertain":sum(x["uncertain"] for x in routes),
            "earlier_reference_hits":sum(x["expected"]=="reference" and x["earlier_reference"] for x in routes),
            "median_seconds":round(statistics.median(times),3),
            "peak_vram_mib":max((x["vram_mib"] for x in samples if "vram_mib" in x),default=None),
            "peak_ram_mib":max((x["ram_mib"] for x in samples if "ram_mib" in x),default=None),
            "routes":routes}


async def main():
    results=[]
    with tempfile.TemporaryDirectory(dir=engine.HOME) as tmp:
        cases=fixtures(Path(tmp))
        async with engine.connect() as wan:
            wan.context=await wan.workspace({"workspace_name":f"Local planner benchmark {uuid4().hex[:8]}"})
            for model in ("9b","4b"):
                results.append(await run(model,wan,cases))
                (engine.HOME/"planner-benchmark.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    for result in results:
        print({key:value for key,value in result.items() if key!="routes"},flush=True)


if __name__=="__main__":
    asyncio.run(main())
