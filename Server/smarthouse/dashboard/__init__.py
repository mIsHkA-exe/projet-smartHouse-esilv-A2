"""NiceGUI dashboard (section 7): login page and supervision page.

The dashboard never talks to the broker and is never called by the MQTT
thread: it re-reads the database and the shared state with ui.timer, and
sends commands through commands.py.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..commands import CommandService
from ..config import Settings
from ..images import ImageService
from ..state import SharedState
from ..storage import Storage


@dataclass(frozen=True)
class Services:
    """Everything the pages need, built by main.py."""

    settings: Settings
    storage: Storage
    state: SharedState
    commands: CommandService
    images: ImageService


def setup(services: Services) -> None:
    """Register the pages (call before ui.run)."""
    from .pages import register_pages   # imports NiceGUI only when needed
    register_pages(services)
