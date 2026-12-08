"""Local server launcher with the Windows loop required by async psycopg."""

import asyncio
import sys

import uvicorn

if __name__ == "__main__":
    if sys.platform == "win32":
        server = uvicorn.Server(uvicorn.Config("app.main:app", lifespan="on"))
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(server.serve())
    else:
        uvicorn.run("app.main:app", lifespan="on")
