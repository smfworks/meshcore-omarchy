"""mcxd: the long-running MeshCore daemon."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal

from aiohttp import web

from mcx import __version__
from mcx import config as cfg
from mcx.ai.llm import LocalChatModel
from mcx.flash.catalog import Catalog
from mcx.flash.library import Library
from mcx.flash.manager import Flasher
from mcx.paths import default_paths
from mcx.radio.meshcore_backend import MeshCoreSerialBackend
from mcx.service import Service
from mcx.web import WebApp, load_or_create_token

log = logging.getLogger("mcxd")


async def serve() -> None:
    paths = default_paths()
    paths.ensure()
    config = cfg.load(paths.config_file)
    if not paths.config_file.exists():
        cfg.save(paths.config_file, config)
    token = load_or_create_token(paths.token_file)
    backend = MeshCoreSerialBackend(config.radio.port, config.radio.baudrate, config.radio.command_timeout_s)
    service = Service(config, paths, backend, LocalChatModel(config.ai))
    library = Library(config.flash.library_path(paths.firmware_dir), "mcx")
    library.ensure()
    flasher = Flasher(
        library=library,
        catalog=Catalog(library),
        radio=service,
        publish=service.publish,
        protected_ports=config.flash.protected_ports,
        baud=config.flash.baud,
        cli="mcx",
    )
    webapp = WebApp(service, paths, token, config.web.port, flasher)
    runner = web.AppRunner(webapp.build(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, config.web.host, config.web.port)
    await site.start()
    url = f"http://127.0.0.1:{config.web.port}"
    paths.endpoint_file.write_text(json.dumps({"url": url, "pid": os.getpid(), "version": __version__}))
    log.info("mcxd %s listening on %s", __version__, url)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    radio_task = asyncio.create_task(service.run())
    await stop.wait()
    log.info("stopping")
    await flasher.close()
    await service.stop()
    radio_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await radio_task
    webapp.tiles.close()
    await runner.cleanup()
    service.store.close()
    paths.endpoint_file.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="mcxd", description="MeshCore daemon for Omarchy")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("meshcore").setLevel(logging.WARNING)
    asyncio.run(serve())


if __name__ == "__main__":
    main()
