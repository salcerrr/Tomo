"""
Tareas que se pueden lanzar a mano o desde un programador (cron, el
Programador de tareas de Windows, un cron de Render, etc.).

    python -m tomo.jobs refresh           # actualiza el catálogo de Ivrea
    python -m tomo.jobs refresh --force   # vuelve a leer todo, aunque esté al día
    python -m tomo.jobs status            # estado y fechas del catálogo
    python -m tomo.jobs notify            # envía avisos por email de próximas salidas
    python -m tomo.jobs notify --dry-run  # muestra qué avisos enviaría sin mandar mails

Si ya hay una actualización en curso (en la app web o en otro proceso),
no arranca otra: el candado vive en la base de datos.
Termina con código 0 si todo salió bien y 1 si hubo errores.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime

from tomo import db


def _when(timestamp: float) -> str:

    if not timestamp:
        return "nunca"

    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def _print_status(status: dict) -> None:

    print(f"Series de Ivrea:     {status['ivrea_count']} "
          f"({status['ivrea_unread']} sin leer)  "
          f"· actualizado: {_when(status['ivrea_updated_at'])}")
    print(f"Listas de MAL:       {status['stacks_count']}  "
          f"· actualizado: {_when(status['stacks_updated_at'])}")
    print(f"Calendario:          {status['calendar_count']} lanzamientos  "
          f"· actualizado: {_when(status['calendar_updated_at'])}")

    if status.get("job_running"):
        print(f"En curso: {status.get('job_message') or status.get('job_phase')}")

    elif status.get("job_finished_at"):
        print(f"Última actualización terminó: {_when(status['job_finished_at'])}")

    if status.get("job_last_error"):
        print(f"Último error: {status['job_last_error']}")


def cmd_status() -> int:

    from tomo.sources.argentina_catalog import argentina_catalog

    _print_status(argentina_catalog.status())

    return 0


def cmd_refresh(force: bool) -> int:

    from tomo.sources.argentina_catalog import argentina_catalog

    if not argentina_catalog.start_refresh(force=force):

        print("Ya hay una actualización en curso. No hago nada.")

        return 0

    print("Actualizando el catálogo (puede tardar unos 10 minutos)...")

    last_message = ""

    while True:

        job = argentina_catalog.status()

        message = job.get("job_message") or ""

        if message and message != last_message:
            print(f"  {message}")
            last_message = message

        if not argentina_catalog.is_running():
            break

        time.sleep(2)

    status = argentina_catalog.status()

    print()
    _print_status(status)

    if status.get("job_last_error") or status.get("calendar_error"):

        print()
        print("Terminó con errores.")

        return 1

    print()
    print("Listo.")

    return 0


def cmd_notify(
    days_ahead: int,
    dry_run: bool,
    refresh_calendar: bool,
    emails: list[str] | None,
) -> int:

    from tomo.notifications import run_notifications

    summary = run_notifications(
        days_ahead=days_ahead,
        dry_run=dry_run,
        refresh_calendar=refresh_calendar,
        only_emails=emails or None,
    )

    if not summary["locked"]:
        print("Ya hay otro envío de avisos en curso. No hago nada.")
        return 0

    if dry_run:
        print(
            f"[dry-run] Usuarios revisados: {summary['users_checked']} · "
            f"avisos pendientes: {summary['events_notified']}"
        )
        for preview in summary["previews"]:
            print()
            print(f"Para:   {preview['email']}")
            print(f"Asunto: {preview['subject']}")
            print(preview["text"].rstrip())
        return 0

    print(
        f"Usuarios revisados: {summary['users_checked']} · "
        f"emails enviados: {summary['emails_sent']} · "
        f"lanzamientos notificados: {summary['events_notified']}"
    )

    if summary["errors"]:
        print()
        print("Errores:")
        for err in summary["errors"]:
            print(f"  - {err}")
        return 1

    return 0


def main(argv: list[str] | None = None) -> int:

    parser = argparse.ArgumentParser(prog="python -m tomo.jobs")
    commands = parser.add_subparsers(dest="command", required=True)

    refresh = commands.add_parser("refresh", help="actualiza el catálogo")
    refresh.add_argument("--force", action="store_true")

    commands.add_parser("status", help="muestra el estado del catálogo")

    notify = commands.add_parser(
        "notify", help="envía avisos por email de próximas salidas y reediciones"
    )
    notify.add_argument(
        "--days", type=int, default=10,
        help="ventana de días hacia adelante (por defecto 10)",
    )
    notify.add_argument(
        "--dry-run", action="store_true",
        help="muestra los correos sin enviarlos ni marcarlos como enviados",
    )
    notify.add_argument(
        "--no-refresh", action="store_true",
        help="no actualiza el calendario de Ivrea antes de revisar",
    )
    notify.add_argument(
        "--email", action="append", default=[],
        help="limita el envío a uno o más emails específicos",
    )

    args = parser.parse_args(argv)

    try:

        from tomo import store

        store.ready()

        if args.command == "refresh":
            return cmd_refresh(args.force)

        if args.command == "notify":
            return cmd_notify(
                days_ahead=max(0, args.days),
                dry_run=args.dry_run,
                refresh_calendar=not args.no_refresh,
                emails=args.email,
            )

        return cmd_status()

    except db.DatabaseError as error:

        print(f"\n{error}\n", file=sys.stderr)

        return 2


if __name__ == "__main__":
    sys.exit(main())