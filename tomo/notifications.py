"""
Avisos por email de próximos lanzamientos y reediciones en Argentina.

Cruza el calendario de salidas de Ivrea (guardado en PostgreSQL) con los
mangas de cada usuario (lista de MyAnimeList, biblioteca física y cargas
manuales), descarta los tomos que ya tiene marcados en Mi biblioteca y los
avisos ya enviados (sent_notifications), y manda un resumen por SMTP.

Diseñado para correr desde GitHub Actions (`python -m tomo.jobs notify`)
incluso cuando el servidor web de Render está dormido y la PC apagada.
"""

from __future__ import annotations

import html
import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Any, Callable, Optional

from tomo import db, store
from tomo.sources.argentina_catalog import argentina_catalog
from tomo.sources.manga_list import MangaListError, load_mal_list_bytes

log = logging.getLogger("tomo.notifications")

# Candado de PostgreSQL para evitar dos envíos simultáneos.
NOTIFY_LOCK_ID = 727302

DEFAULT_DAYS_AHEAD = 10

_KIND_LABELS = {
    "tomo": "Nuevo tomo",
    "especial": "Edición especial",
    "reedicion": "Reedición",
    "anuncio": "Nueva serie en Argentina",
}

_KIND_COLORS = {
    "tomo": "#6366f1",
    "especial": "#d97706",
    "reedicion": "#0d9488",
    "anuncio": "#db2777",
}


class NotificationConfigError(Exception):
    pass


def _user_series_map(uid: int) -> tuple[dict[int, dict[str, Any]], dict[int, dict]]:
    """
    Reúne todas las series que sigue el usuario (biblioteca + MAL + manuales
    no ocultas) junto con los tomos que ya tiene en Mi biblioteca.
    """

    manual = store.load_manual(uid)
    owned_library = store.load_library(uid)
    series: dict[int, dict[str, Any]] = {}

    # 1. Exportación de MyAnimeList (si subió una)
    raw = store.load_mal_export(uid)
    if raw is not None:
        try:
            parsed = load_mal_list_bytes(raw)
        except MangaListError:
            parsed = {"mangas": []}

        for manga in parsed.get("mangas") or []:
            mal_id = manga.get("mal_id")
            if not mal_id:
                continue
            series[int(mal_id)] = {
                "mal_id": int(mal_id),
                "title": manga.get("title") or "",
                "in_library": int(mal_id) in owned_library,
            }

    # 2. Series en Mi biblioteca (tienen prioridad de título si no estaba en MAL)
    for mal_id, entry in owned_library.items():
        existing = series.get(mal_id)
        series[mal_id] = {
            "mal_id": mal_id,
            "title": (existing or {}).get("title") or entry.get("title") or "",
            "in_library": True,
        }

    # 3. Cargas manuales no ocultas
    for mal_id, entry in manual.items():
        if entry.get("hidden"):
            series.pop(mal_id, None)
            continue
        if mal_id not in series:
            series[mal_id] = {
                "mal_id": mal_id,
                "title": entry.get("title") or "",
                "in_library": mal_id in owned_library,
            }

    # Quita las ocultas por el usuario (por si estaban en MAL o biblioteca)
    for mal_id, entry in manual.items():
        if entry.get("hidden"):
            series.pop(mal_id, None)

    return series, owned_library


def collect_upcoming_for_user(
    uid: int,
    *,
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    include_already_sent: bool = False,
) -> list[dict[str, Any]]:
    """
    Devuelve los próximos lanzamientos/reediciones de un usuario dentro de
    los próximos `days_ahead` días que todavía no tiene ni se le avisaron.
    """

    series, owned_library = _user_series_map(uid)
    manual = store.load_manual(uid)
    sent = set() if include_already_sent else store.load_sent_notifications(uid)

    events: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, str, int, str]] = set()

    for mal_id, meta in series.items():

        title_hint = [meta["title"]] if meta.get("title") else None
        info = argentina_catalog.resolve(mal_id, title_hint, manual)

        if not info:
            continue

        lib_entry = owned_library.get(mal_id) or {}
        owned_vols = set(lib_entry.get("owned") or [])
        special_vols = set(lib_entry.get("special") or [])

        title = meta.get("title") or info.get("title") or f"Manga {mal_id}"

        for ev in info.get("upcoming") or []:

            kind = str(ev.get("kind") or "tomo")
            volume = int(ev.get("volume") or 0)
            rel_date = str(ev.get("date") or "")

            if volume <= 0 or not rel_date:
                continue

            days_left = ev.get("days_left")
            is_new_series_announcement = (
                days_left is None
                and kind != "reedicion"
                and (bool(ev.get("new")) or volume == 1)
            )

            if is_new_series_announcement:
                notify_kind = "anuncio"
                notify_date = rel_date[:7]
            else:
                if days_left is None or days_left < 0 or days_left > days_ahead:
                    continue
                notify_kind = kind
                notify_date = rel_date

            # Si el usuario ya marcó ese tomo como suyo en Mi biblioteca,
            # no hace falta avisarle (salvo edición especial que no tenga).
            if kind == "especial":
                if volume in special_vols:
                    continue
            elif volume in owned_vols:
                continue

            key = (mal_id, notify_kind, volume, notify_date)
            if key in sent or key in seen_keys:
                continue

            seen_keys.add(key)

            events.append({
                "mal_id": mal_id,
                "title": title,
                "kind": notify_kind,
                "volume": volume,
                "edition": ev.get("edition"),
                "date": notify_date,
                "date_label": ev.get("date_label") or rel_date,
                "days_left": days_left,
                "last": bool(ev.get("last")),
                "new": bool(ev.get("new")) or is_new_series_announcement,
                "url": info.get("url"),
                "in_library": bool(meta.get("in_library")),
            })

    events.sort(
        key=lambda e: (
            e["days_left"] is None,
            e["date"],
            e["title"].lower(),
            e["volume"],
        )
    )

    return events


def _kind_label(event: dict[str, Any]) -> str:

    base = _KIND_LABELS.get(event["kind"], "Lanzamiento")
    if event.get("edition"):
        return f"{base} ({event['edition']})"
    if event.get("last"):
        return f"{base} · último tomo"
    if event.get("new") and event["kind"] != "anuncio":
        return f"{base} · serie nueva"
    return base


def _when_text(days_left: Optional[int], date_label: str) -> str:

    if days_left is None:
        return f"Anunciado para {date_label}"
    if days_left == 0:
        return f"Hoy ({date_label})"
    if days_left == 1:
        return f"Mañana ({date_label})"
    return f"En {days_left} días ({date_label})"


def render_email(
    user: dict[str, Any],
    events: list[dict[str, Any]],
    app_url: Optional[str] = None,
) -> tuple[str, str, str]:
    """Arma (subject, text_body, html_body) para el correo de novedades."""

    count = len(events)
    if count == 1:
        ev = events[0]
        subject = (
            f"Tomo · {_KIND_LABELS.get(ev['kind'], 'Lanzamiento')}: "
            f"{ev['title']} #{ev['volume']}"
        )
    else:
        subject = f"Tomo · {count} próximos lanzamientos en Argentina"

    greeting_name = (user.get("name") or "").strip()
    greeting = f"Hola {greeting_name}," if greeting_name else "Hola,"

    # ---- Texto plano
    lines = [
        greeting,
        "",
        "Estos son los próximos tomos y reediciones de tus mangas en Argentina:",
        "",
    ]

    for ev in events:
        when = _when_text(ev["days_left"], ev["date_label"])
        label = _kind_label(ev)
        mark = " [En tu biblioteca]" if ev["in_library"] else ""
        lines.append(
            f"- {ev['title']} #{ev['volume']} — {label} · {when}{mark}"
        )
        if ev.get("url"):
            lines.append(f"  {ev['url']}")

    if app_url:
        lines.extend(["", f"Ver en Tomo: {app_url}"])

    text_body = "\n".join(lines) + "\n"

    # ---- HTML
    rows_html = []
    for ev in events:
        title_esc = html.escape(ev["title"])
        label_esc = html.escape(_kind_label(ev))
        when_esc = html.escape(_when_text(ev["days_left"], ev["date_label"]))
        badge_bg = _KIND_COLORS.get(ev["kind"], "#4f46e5")

        if ev.get("url"):
            url_esc = html.escape(ev["url"], quote=True)
            title_cell = (
                f'<a href="{url_esc}" style="color:#f3f4f6;'
                f'text-decoration:none;font-weight:600;">'
                f"{title_esc} #{ev['volume']}</a>"
            )
        else:
            title_cell = (
                f'<strong style="color:#f3f4f6;">'
                f"{title_esc} #{ev['volume']}</strong>"
            )

        lib_tag = (
            ' <span style="font-size:11px;color:#93c5fd;'
            'background:#1e293b;padding:2px 6px;border-radius:4px;">'
            "Mi biblioteca</span>"
            if ev["in_library"]
            else ""
        )

        rows_html.append(
            f"""
            <tr>
              <td style="padding:12px 14px;border-bottom:1px solid #262b38;">
                <div style="font-size:15px;margin-bottom:4px;">
                  {title_cell}{lib_tag}
                </div>
                <div style="font-size:13px;color:#a1a7b8;">
                  <span style="display:inline-block;background:{badge_bg};
                        color:#fff;font-size:11px;font-weight:600;
                        padding:2px 7px;border-radius:999px;
                        margin-right:6px;">{label_esc}</span>
                  {when_esc}
                </div>
              </td>
            </tr>
            """
        )

    cta_html = ""
    if app_url:
        app_esc = html.escape(app_url, quote=True)
        cta_html = (
            f'<p style="margin:20px 0 0;">'
            f'<a href="{app_esc}" style="display:inline-block;'
            f'background:#6366f1;color:#ffffff;text-decoration:none;'
            f'font-weight:600;font-size:14px;padding:10px 18px;'
            f'border-radius:8px;">Abrir Tomo</a></p>'
        )

    html_body = f"""<!doctype html>
<html lang="es">
<body style="margin:0;padding:24px;background:#0f1219;
             font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
             color:#e5e7eb;">
  <div style="max-width:560px;margin:0 auto;background:#171b26;
              border:1px solid #262b38;border-radius:12px;padding:24px;">
    <h1 style="margin:0 0 8px;font-size:20px;color:#ffffff;">Tomo · Próximas salidas</h1>
    <p style="margin:0 0 18px;font-size:14px;color:#a1a7b8;">
      {html.escape(greeting)} Estos tomos y reediciones de tus mangas salen pronto en Argentina:
    </p>
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0"
           style="border-collapse:collapse;background:#121620;
                  border:1px solid #262b38;border-radius:8px;">
      {"".join(rows_html)}
    </table>
    {cta_html}
    <p style="margin:20px 0 0;font-size:12px;color:#6b7280;">
      No volvemos a avisarte del mismo tomo en la misma fecha, ni de los que ya marcaste en Mi biblioteca.
    </p>
  </div>
</body>
</html>
"""

    return subject, text_body, html_body


def send_email_smtp(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
) -> None:
    """Envía un correo por SMTP (por defecto Gmail en puerto 587 con STARTTLS)."""

    host = (os.environ.get("SMTP_HOST") or "smtp.gmail.com").strip()
    port = int(os.environ.get("SMTP_PORT") or "587")
    username = (os.environ.get("SMTP_USER") or "").strip()
    password = (os.environ.get("SMTP_PASSWORD") or "").strip()
    sender = (os.environ.get("SMTP_FROM") or f"Tomo <{username}>").strip()

    if not username or not password:
        raise NotificationConfigError(
            "Faltan SMTP_USER o SMTP_PASSWORD en las variables de entorno."
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as server:
            server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(username, password)
            server.send_message(msg)


def _allowed_emails(explicit: Optional[list[str]] = None) -> set[str]:

    if explicit:
        return {e.strip().lower() for e in explicit if e.strip()}

    raw = os.environ.get("TOMO_NOTIFY_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def run_notifications(
    *,
    days_ahead: int = DEFAULT_DAYS_AHEAD,
    dry_run: bool = False,
    refresh_calendar: bool = True,
    only_emails: Optional[list[str]] = None,
    sender: Callable[[str, str, str, str], None] = send_email_smtp,
) -> dict[str, Any]:
    """
    Revisa los lanzamientos de los próximos días y envía los avisos pendientes.
    Usa un candado en PostgreSQL para no duplicar envíos si corren dos procesos.
    """

    summary: dict[str, Any] = {
        "locked": False,
        "users_checked": 0,
        "emails_sent": 0,
        "events_notified": 0,
        "errors": [],
        "previews": [],
    }

    with db.advisory_lock(NOTIFY_LOCK_ID) as obtained:

        if not obtained:
            return summary

        summary["locked"] = True

        if refresh_calendar:
            argentina_catalog.refresh_calendar(force=True)
            argentina_catalog.reload_if_changed(force=True)

        filter_emails = _allowed_emails(only_emails)
        app_url = (os.environ.get("TOMO_APP_URL") or "").strip() or None

        for user in store.list_users():

            email = (user.get("email") or "").strip()
            if not email:
                continue

            if filter_emails and email.lower() not in filter_emails:
                continue

            summary["users_checked"] += 1

            events = collect_upcoming_for_user(
                user["id"], days_ahead=days_ahead
            )

            if not events:
                continue

            subject, text_body, html_body = render_email(user, events, app_url)

            if dry_run:
                summary["previews"].append({
                    "email": email,
                    "subject": subject,
                    "text": text_body,
                    "count": len(events),
                })
                summary["events_notified"] += len(events)
                continue

            try:
                sender(email, subject, text_body, html_body)
            except Exception as error:
                log.exception("No se pudo enviar aviso a %s", email)
                summary["errors"].append(f"{email}: {error}")
                continue

            store.record_sent_notifications(
                user["id"],
                [
                    (ev["mal_id"], ev["kind"], ev["volume"], ev["date"])
                    for ev in events
                ],
            )

            summary["emails_sent"] += 1
            summary["events_notified"] += len(events)

    return summary
