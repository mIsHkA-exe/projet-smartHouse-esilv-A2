"""NiceGUI 4.0 pages: /login and / (supervision).

Every page checks the session first: no page is reachable without it.
Display texts are in French (view.py); the code is in English.
"""

from __future__ import annotations

import base64
import logging
from typing import Callable

from fastapi import Request
from fastapi.responses import RedirectResponse
from nicegui import app, run, ui

from .. import config, energy
from ..alerts import get_setpoint, set_setpoint
from ..commands import CommandUnavailable, available_commands, command_status, unavailable_reason
from ..contract import Command
from ..storage import now_ms
from . import view
from .auth import (
    Authenticator, LoginResult, close_session, open_session, session_user, touch_session,
)

log = logging.getLogger(__name__)

LOGIN_PATH = "/login"
HOME_PATH = "/"


def _client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _jpeg_source(jpeg: bytes) -> str:
    """Image shown from memory: no file is ever written in clear."""
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


def register_pages(services) -> None:
    settings = services.settings
    storage = services.storage
    state = services.state
    authenticator = Authenticator(storage, settings.dashboard_username,
                                  settings.dashboard_password_hash)

    # --- login --------------------------------------------------------------
    @ui.page(LOGIN_PATH, title="Smart House — connexion")
    def login_page(request: Request):
        session = app.storage.user
        if session_user(session, now_ms()) is not None:
            return RedirectResponse(HOME_PATH)
        address = _client_address(request)

        if not settings.https_enabled:
            ui.label(view.UNPROTECTED_WARNING).classes("w-full bg-orange-2 p-2 text-weight-bold")
        with ui.card().classes("absolute-center w-80"):
            ui.label("Smart House").classes("text-h6")
            username = ui.input("Nom d'utilisateur").classes("w-full")
            password = ui.input("Mot de passe", password=True).classes("w-full")
            message = ui.label("").classes("text-negative")

            async def try_login() -> None:
                button.disable()
                at = now_ms()
                result = await run.io_bound(authenticator.login, username.value,
                                            password.value, address, at)
                password.value = ""
                button.enable()
                if result is LoginResult.SUCCESS:
                    open_session(session, settings.dashboard_username, at)
                    ui.navigate.to(HOME_PATH)
                elif result is LoginResult.BLOCKED:
                    message.set_text("Trop de tentatives : réessayez plus tard.")
                else:
                    message.set_text("Identifiants incorrects")

            password.on("keydown.enter", try_login)
            button = ui.button("Se connecter", on_click=try_login).classes("w-full")

    # --- supervision ---------------------------------------------------------
    @ui.page(HOME_PATH, title="Smart House — supervision")
    def supervision_page(request: Request):
        session = app.storage.user
        user = session_user(session, now_ms())
        if user is None:
            close_session(session)
            return RedirectResponse(LOGIN_PATH)
        touch_session(session, now_ms())
        _build_supervision(services, session, user)


def _build_supervision(services, session, user: str) -> None:
    storage = services.storage
    state = services.state
    commands = services.commands
    images = services.images
    period = {"ms": view.PERIODS["24 h"]}

    def action(callback: Callable[[], None]) -> Callable[[], None]:
        """A user action: keeps the session alive, then runs."""
        def run_action() -> None:
            touch_session(session, now_ms())
            callback()
        return run_action

    def logout() -> None:
        close_session(session)
        ui.navigate.to(LOGIN_PATH)

    page = ui.column().classes("w-full max-w-3xl mx-auto gap-3 p-2")   # one column (phone)
    with page:
        # --- status banner (1 s) -----------------------------------------
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Smart House").classes("text-h5")
            with ui.row().classes("items-center"):
                ui.label(user).classes("text-caption")
                ui.button("Déconnexion", on_click=logout).props("flat dense")
        if not services.settings.https_enabled:
            ui.label(view.UNPROTECTED_WARNING).classes("w-full bg-orange-2 p-2 text-weight-bold")
        with ui.card().classes("w-full"):
            board_label = ui.label()
            broker_label = ui.label()
            restart_label = ui.label().classes("text-warning")

        # --- alarm (1 s) --------------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Alarme").classes("text-subtitle1 text-weight-bold")
            alarm_label = ui.label()
            light_label = ui.label()
            stream_label = ui.label()
            intrusion_box = ui.column().classes("w-full bg-red-1 p-2")
            with intrusion_box:
                intrusion_label = ui.label().classes("text-negative text-weight-bold")
                with ui.row():
                    for command in (Command.GET_IMAGES, Command.STOP_STREAM, Command.ALERT):
                        ui.button(view.COMMAND_LABELS[command],
                                  on_click=action(lambda c=command: send(c))).props("dense")

        # --- commands (1 s) ------------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Commandes").classes("text-subtitle1 text-weight-bold")
            unavailable_label = ui.label().classes("text-negative")
            buttons = {}
            with ui.row():
                for command in Command:
                    if command is Command.STOP_BUZZER and not config.BUZZER_INSTALLED:
                        ui.label(view.BUZZER_ABSENT).classes("text-grey self-center")
                        continue
                    buttons[command] = ui.button(
                        view.COMMAND_LABELS[command],
                        on_click=action(lambda c=command: send(c)))
            command_table = ui.table(
                columns=[{"name": "at", "label": "Heure", "field": "at", "align": "left"},
                         {"name": "word", "label": "Commande", "field": "word", "align": "left"},
                         {"name": "by", "label": "Par", "field": "by", "align": "left"},
                         {"name": "status", "label": "Résultat", "field": "status",
                          "align": "left"}],
                rows=[], row_key="id").classes("w-full").props("dense flat")

        # --- current measurements (15 s) -----------------------------------
        with ui.card().classes("w-full"):
            ui.label("Mesures actuelles").classes("text-subtitle1 text-weight-bold")
            temperature_label = ui.label()
            ui.label(view.TEMPERATURE_BIAS_NOTE).classes("text-caption text-grey")
            humidity_label = ui.label()
            pressure_label = ui.label()
            gas_label = ui.label()
            age_label = ui.label().classes("text-caption")

        # --- charts (15 s) ---------------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Courbes").classes("text-subtitle1 text-weight-bold")
            ui.toggle(list(view.PERIODS), value="24 h",
                      on_change=lambda e: choose_period(e.value))
            charts = {name: ui.echart(view.chart_options(title, unit, [])).classes("w-full h-56")
                      for name, title, unit in (("temperature", "Température", "°C"),
                                                ("humidity", "Humidité", "%"),
                                                ("pressure", "Pression", "hPa"),
                                                ("gas", "Gaz", "kΩ"))}

        # --- alerts (15 s) ---------------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Alertes de température").classes("text-subtitle1 text-weight-bold")
            alerts_box = ui.column().classes("w-full gap-0")

        # --- images (3 s) -----------------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Images").classes("text-subtitle1 text-weight-bold")
            live_label = ui.label().classes("text-caption")
            live_image = ui.image().classes("w-full max-w-md")
            ui.label("Images conservées (intrusion)").classes("text-weight-medium")
            gallery_box = ui.column().classes("w-full gap-0")
            with ui.dialog() as image_dialog, ui.card():
                dialog_label = ui.label()
                dialog_image = ui.image().classes("w-96 max-w-full")
                ui.button("Fermer", on_click=image_dialog.close)

        # --- events (15 s) ----------------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Événements d'intrusion").classes("text-subtitle1 text-weight-bold")
            events_box = ui.column().classes("w-full gap-0")

        # --- consumption (60 s) ----------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Consommation estimée").classes("text-subtitle1 text-weight-bold")
            energy_period_label = ui.label().classes("text-caption")
            energy_box = ui.column().classes("w-full gap-0")
            energy_excluded_label = ui.label().classes("text-caption text-grey")
            ui.label(view.ENERGY_NEVER_COUNTED).classes("text-caption text-grey")

        # --- setpoint (on demand) --------------------------------------------
        with ui.card().classes("w-full"):
            ui.label("Consigne de température").classes("text-subtitle1 text-weight-bold")
            with ui.row().classes("items-center"):
                setpoint_input = ui.number(
                    "Consigne (°C)", value=get_setpoint(storage),
                    min=config.TEMP_SETPOINT_MIN_C, max=config.TEMP_SETPOINT_MAX_C,
                    step=0.5, format="%.1f")
                ui.button("Enregistrer", on_click=action(lambda: save_setpoint()))
            ui.label(f"Tolérance ± {config.TEMP_TOLERANCE_C:g} °C, hystérésis "
                     f"{config.TEMP_HYSTERESIS_C:g} °C").classes("text-caption text-grey")

    # --- actions -----------------------------------------------------------
    def send(command: Command) -> None:
        try:
            command_id = commands.send(command, user)
        except CommandUnavailable as exc:
            ui.notify(view.UNAVAILABLE_MESSAGES[exc.reason], type="negative")
            return
        ui.notify(f"{view.COMMAND_LABELS[command]} envoyée (n° {command_id})")
        refresh_fast()

    def save_setpoint() -> None:
        try:
            value = set_setpoint(storage, setpoint_input.value, user, now_ms())
        except (TypeError, ValueError):
            ui.notify("Consigne invalide : de 10 à 30 °C par pas de 0,5 °C", type="negative")
            return
        ui.notify(f"Consigne enregistrée : {value:.1f} °C (prise en compte à la mesure suivante)")

    def choose_period(label: str) -> None:
        touch_session(session, now_ms())
        period["ms"] = view.PERIODS[label]
        refresh_charts()
        refresh_energy()

    def show_kept_image(row) -> None:
        touch_session(session, now_ms())
        jpeg = images.read_kept_image(row["file_path"])
        if jpeg is None:
            ui.notify("Image illisible", type="negative")
            return
        dialog_label.set_text(f"Image du {view.format_datetime(row['received_at'])}")
        dialog_image.set_source(_jpeg_source(jpeg))
        image_dialog.open()

    # --- refreshes ------------------------------------------------------------
    def refresh_fast() -> None:   # every second
        now = now_ms()
        if session_user(session, now) is None:   # idle or too long: logout
            logout()
            return
        snap = state.snapshot()
        board_label.set_text(view.board_text(snap.board_online, snap.board_changed_at))
        broker_label.set_text(view.broker_text(snap.broker_connected))
        restart = view.restart_text(snap.restart_detected_at)
        restart_label.set_text(restart or "")
        restart_label.set_visibility(restart is not None)

        alarm_label.set_text("État : " + (view.ALARM_LABELS[snap.alarm] if snap.alarm
                                          else "inconnu"))
        light_label.set_text("Voyant : " + (view.LIGHT_LABELS[snap.status_light]
                                            if snap.status_light else "inconnu"))
        stream_label.set_text("Diffusion en cours" if snap.streaming else "Pas de diffusion")
        intrusion_box.set_visibility(snap.intrusion_pending_at is not None)
        if snap.intrusion_pending_at is not None:
            intrusion_label.set_text(
                f"Intrusion détectée à {view.format_time(snap.intrusion_pending_at)}")

        reason = unavailable_reason(snap)
        unavailable_label.set_text(view.UNAVAILABLE_MESSAGES[reason] if reason else "")
        enabled = available_commands(snap)
        for command, button in buttons.items():
            button.set_enabled(enabled[command])
        command_table.update_rows([
            {"id": row["id"], "at": view.format_time(row["sent_at"]),
             "word": view.WORD_LABELS.get(row["word"], row["word"]),
             "by": row["sent_by"],
             "status": view.STATUS_LABELS[command_status(row, now)]}
            for row in storage.recent_commands(limit=5)])

    def refresh_measurements() -> None:   # every 15 s
        now = now_ms()
        row = storage.latest_measurement()
        if row is None:
            temperature_label.set_text("Aucune mesure reçue")
            for label in (humidity_label, pressure_label, gas_label, age_label):
                label.set_text("")
        else:
            temperature_label.set_text("Température : " + view.temperature_text(row["temperature"]))
            humidity_label.set_text(f"Humidité : {row['humidity']:.1f} %")
            pressure_label.set_text("Pression : " + view.pressure_text(row["pressure_pa"]))
            gas_text = view.gas_text(row["gas_ohm"], row["seq"], bool(row["gas_valid"]))
            gas_label.set_text(gas_text if not row["gas_valid"] else "Gaz : " + gas_text)
            age_label.set_text(view.measurement_age_text(row["received_at"], now))

        alerts_box.clear()
        with alerts_box:
            rows = storage.recent_alerts(limit=10)
            if not rows:
                ui.label("Aucune alerte").classes("text-grey")
            for alert in rows:
                label = view.ALERT_LABELS.get(alert["type"], alert["type"])
                if alert["ended_at"] is None:
                    ui.label(f"{label} : en cours depuis {view.format_datetime(alert['started_at'])}"
                             ).classes("text-negative text-weight-bold")
                else:
                    ui.label(f"{label} : du {view.format_datetime(alert['started_at'])}"
                             f" au {view.format_datetime(alert['ended_at'])}")

        events_box.clear()
        with events_box:
            rows = storage.recent_events(limit=10)
            if not rows:
                ui.label("Aucun événement").classes("text-grey")
            for event in rows:
                text = (f"{view.format_datetime(event['received_at'])} — "
                        f"{event['distance_cm']:.1f} cm")
                if event["plausible"]:
                    ui.label(text)
                else:
                    ui.label(text + " — douteux").classes("text-grey")

    def refresh_charts() -> None:   # every 15 s
        end = now_ms()
        start = end - period["ms"]
        series = view.chart_series(storage.measurements_between(start, end), start, end)
        setpoint = get_setpoint(storage)
        band = (setpoint - config.TEMP_TOLERANCE_C, setpoint + config.TEMP_TOLERANCE_C)
        for name, chart in charts.items():
            options = view.chart_options(
                *{"temperature": ("Température", "°C"), "humidity": ("Humidité", "%"),
                  "pressure": ("Pression", "hPa"), "gas": ("Gaz", "kΩ")}[name],
                series[name], band if name == "temperature" else None)
            chart.options.clear()
            chart.options.update(options)
            chart.update()

    def refresh_images() -> None:   # every 3 s
        snap = state.snapshot()
        live = images.live_image()
        if snap.streaming and live is not None:
            live_label.set_text(f"En direct — image reçue à {view.format_time(live.received_at)}")
            live_image.set_source(_jpeg_source(live.jpeg))
            live_image.set_visibility(True)
        else:
            live_label.set_text("Pas de diffusion en cours")
            live_image.set_visibility(False)
        gallery_box.clear()
        with gallery_box:
            rows = storage.list_images(limit=30)
            if not rows:
                ui.label("Aucune image conservée").classes("text-grey")
            for row in rows:
                with ui.row().classes("items-center"):
                    ui.label(f"{view.format_datetime(row['received_at'])} — expire le "
                             f"{view.format_datetime(row['expires_at'])}")
                    ui.button("Voir", on_click=lambda r=row: show_kept_image(r)).props(
                        "flat dense")

    def refresh_energy() -> None:   # every 60 s
        end = now_ms()
        estimate = energy.estimate_between(storage, end - period["ms"], end)
        label = next(k for k, v in view.PERIODS.items() if v == period["ms"])
        energy_period_label.set_text(f"Période : {label} (tension {estimate.voltage_v:g} V)")
        energy_box.clear()
        with energy_box:
            for name, text in view.energy_lines(estimate):
                ui.label(f"{name} : {text}").classes(
                    "text-weight-bold" if name == "Total" else "")
        excluded = view.energy_excluded_text(estimate)
        energy_excluded_label.set_text(excluded or "")

    for interval, callback in ((1, refresh_fast), (15, refresh_measurements),
                               (15, refresh_charts), (3, refresh_images),
                               (60, refresh_energy)):
        ui.timer(interval, callback)
