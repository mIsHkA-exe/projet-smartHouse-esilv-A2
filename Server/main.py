"""Smart House server: entry point (section 3).

One Python program: MQTT client (its own thread), SQLite, NiceGUI dashboard
(asyncio loop of the main thread).

    cd Server
    .\\.venv\\Scripts\\python.exe main.py

It reads Server/.env, opens the database, starts the MQTT link, schedules
the periodic tasks and serves the dashboard on port 8443 (HTTPS with the
team certificate; HTTP with a visible warning when HTTPS_CERTFILE /
HTTPS_KEYFILE are empty: phase 1 of the E6 demonstration only).

Periodic tasks (every TICK_S):
- abandon of incomplete images (IMAGE_ABANDON_S after their announce);
- automatic stop of a stream that lasts more than STREAM_MAX_S;
- purge at start-up, then once a day (data 30 days, images 7 days).
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field

from smarthouse import config
from smarthouse.alerts import AlertService
from smarthouse.commands import CommandService
from smarthouse.config import ConfigError, Settings
from smarthouse.images import ImageService
from smarthouse.mqtt_link import MqttLink, Router
from smarthouse.state import SharedState
from smarthouse.storage import DAY_MS, Storage, now_ms

log = logging.getLogger("smarthouse.main")


@dataclass
class Server:
    settings: Settings
    storage: Storage
    state: SharedState
    router: Router
    link: MqttLink
    images: ImageService
    commands: CommandService
    alerts: AlertService
    last_purge: int | None = field(default=None)


def build_server(settings: Settings) -> Server:
    """Create and connect every module (nothing is started yet)."""
    storage = Storage(settings.database_path)
    state = SharedState()
    try:
        images = ImageService(storage, state, settings.images_dir, settings.image_key)
    except ConfigError:
        storage.close()
        raise
    router = Router(storage, state)
    link = MqttLink(settings, router, state)
    commands = CommandService(storage, state, link.publish_command, now_ms)
    alerts = AlertService(storage)
    for service in (images, commands, alerts):
        service.register(router)
    return Server(settings, storage, state, router, link, images, commands, alerts)


def purge(server: Server, now: int) -> None:
    """Retention: data 30 days, images 7 days (file first, then row).

    Open alerts and settings are never purged.
    """
    deleted = server.storage.purge(now, config.DATA_RETENTION_DAYS)
    images = server.images.purge(now)
    server.last_purge = now
    log.info("purge done: %s rows, %s images", sum(deleted.values()), images)


def tick(server: Server, now: int) -> None:
    """Periodic work of the server (main thread, never the MQTT thread)."""
    for task in (server.images.check_timeouts, server.commands.check_stream):
        try:
            task(now)
        except Exception:   # one failing task must not stop the others
            log.exception("periodic task %s failed", getattr(task, "__name__", task))
    if server.last_purge is None or now - server.last_purge >= DAY_MS:
        try:
            purge(server, now)
        except Exception:
            log.exception("purge failed")
            server.last_purge = now   # retried tomorrow, not every second


def run_options(settings: Settings) -> dict:
    """Arguments of ui.run (HTTPS only with both certificate files)."""
    options = dict(
        host=config.DASHBOARD_HOST,
        port=config.DASHBOARD_PORT,
        title="Smart House",
        language="fr",
        storage_secret=settings.storage_secret,
        reload=False,          # one process: the MQTT thread must not be duplicated
        show=False,
        show_welcome_message=False,
    )
    if settings.https_enabled:
        options["ssl_certfile"] = str(settings.https_certfile)
        options["ssl_keyfile"] = str(settings.https_keyfile)
    return options


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main() -> int:
    configure_logging()
    try:
        settings = config.load_settings()
        server = build_server(settings)
    except ConfigError as exc:
        # The message names the missing variable, never its value.
        print(f"Configuration invalide : {exc}", file=sys.stderr)
        return 1
    log.info("starting with %r", settings)   # Settings.__repr__ hides the secrets

    from nicegui import app, ui
    from smarthouse.dashboard import Services, setup

    setup(Services(settings, server.storage, server.state, server.commands, server.images))
    purge(server, now_ms())                              # at start-up
    app.on_startup(server.link.start)
    app.on_shutdown(server.link.stop)
    app.timer(config.TICK_S, lambda: tick(server, now_ms()))

    if settings.https_enabled:
        log.info("dashboard: https://<adresse>:%s", config.DASHBOARD_PORT)
    else:
        log.warning("UNPROTECTED MODE: dashboard in HTTP, no certificate "
                    "(phase 1 of the E6 demonstration only)")
    ui.run(**run_options(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
