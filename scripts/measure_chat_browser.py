"""Time a real Chromium conversation through a localhost-only API and built frontend."""

import argparse
import asyncio
import json
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.main import create_app

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
BROWSER = """
const { chromium } = require('playwright');
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.goto(process.argv[1]);
    await page.getByLabel('Message', { exact: true }).fill(process.argv[2]);
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    await page.waitForFunction(() => performance.getEntriesByName('support.stream.delivery-ended').length, null,
                               {timeout: 120000});
    await page.locator('article.assistant').last().waitFor();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const marks = await page.evaluate(() => performance.getEntriesByType('mark')
        .filter(entry => entry.name.startsWith('support.stream.'))
        .map(entry => ({name:entry.name, ...entry.detail})));
    console.log(JSON.stringify(marks));
  } finally { await browser.close(); }
})().catch(() => { console.error('Browser measurement failed'); process.exitCode = 1; });
"""


async def measure(query: str) -> list:
    dist = FRONTEND / "dist"
    if not (dist / "index.html").is_file():
        raise ValueError("Build the frontend before measuring the browser.")
    app = create_app()
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/chat/{cid}")
    async def chat(cid: str):
        return FileResponse(dist / "index.html")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(60):
                while not server.started:
                    if serving.done():
                        raise RuntimeError("Local API startup failed")
                    await asyncio.sleep(0.05)
            async with httpx.AsyncClient(base_url=base, timeout=60, trust_env=False) as client:
                created = await client.post("/api/v1/conversations")
                created.raise_for_status()
                cid = created.json()["id"]
                try:
                    result = await asyncio.to_thread(
                        subprocess.run,
                        ["node", "-e", BROWSER, f"{base}/chat/{cid}", query],
                        cwd=FRONTEND,
                        capture_output=True,
                        text=True,
                        timeout=155,
                        check=True,
                    )
                    return json.loads(result.stdout)
                finally:
                    (await client.delete(f"/api/v1/conversations/{cid}")).raise_for_status()
        finally:
            server.should_exit = True
            await serving


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", required=True)
    cli.add_argument("--query", required=True)
    cli.add_argument("--output", required=True, type=Path)
    args = cli.parse_args()
    if args.output.exists():
        cli.error("Choose a new output file.")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    marks = asyncio.run(measure(args.query))
    with args.output.open("x", encoding="utf8") as f:
        json.dump(marks, f, indent=2)
    print({mark["name"]: round(mark["elapsed_ms"]) for mark in marks if "elapsed_ms" in mark})
