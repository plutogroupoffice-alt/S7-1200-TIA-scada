"""Run the React register smoke against real HTTP and a fresh *copy* of the demo.

Run from an installed Python environment after `npm ci` in frontend/:
    python scripts/smoke_registers.py

No factory URL is accepted. No PLC driver, seed worker or backup scheduler starts.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import secrets
import shutil
import socket
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


async def smoke(tmp: Path) -> int:
    db = tmp / "smoke.db"
    shutil.copyfile(ROOT / "demo_data" / "pluto_factory_demo_year.db", db)
    os.environ.update(
        PLUTO_DATA_DIR=str(tmp),
        PLUTO_DB_PATH=str(db),
        PLUTO_LOG_DIR=str(tmp / "logs"),
        PLUTO_BACKUP_DIR=str(tmp / "backups"),
        PLUTO_DEMO_DATA="0",
        PLUTO_FORCE_DEFAULT_ROTATION="1",
    )
    sys.path.insert(0, str(ROOT))
    import uvicorn
    from pluto_scada.db.bootstrap import bootstrap_database
    from pluto_scada.db.engine import engine
    from pluto_scada.main import app

    bootstrap_database()
    marker = secrets.token_hex(16)

    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    async def identify_copy(request):
        return JSONResponse(marker)

    test_app = Starlette(routes=[Route("/__disposable_register_test__", identify_copy), Mount("/", app=app)])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(test_app, lifespan="off", access_log=False, log_level="warning")
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        proc = None
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Disposable server did not start")
                    await asyncio.sleep(0.03)
            proc = await asyncio.create_subprocess_exec(
                "node",
                "--import",
                "tsx",
                "test/isolated-smoke.tsx",
                cwd=ROOT / "frontend",
                env={
                    **os.environ,
                    "DISPOSABLE_PLUTO_URL": f"http://127.0.0.1:{port}",
                    "SMOKE_COPY_ID": marker,
                },
            )
            return await asyncio.wait_for(proc.wait(), timeout=180)
        finally:
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()
            server.should_exit = True
            await task
            engine.dispose()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="pluto-registers-") as directory:
        sys.exit(asyncio.run(smoke(Path(directory))))
