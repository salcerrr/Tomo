"""Avisos por email de próximos lanzamientos y reediciones (idempotencia y filtros)."""

from datetime import date, timedelta

from tomo import notifications, store


def _seed_catalog(catalog, today):
    """Carga un catálogo Ivrea mínimo en memoria y base para las pruebas."""

    soon = (today + timedelta(days=3)).isoformat()
    later = (today + timedelta(days=25)).isoformat()

    ivrea = {
        "dandadan": {
            "slug": "dandadan",
            "url": "https://www.ivrea.com.ar/titulo/dandadan/",
            "title": "Dandadan",
            "title_jp": "Dandadan",
            "status_ar": "En curso",
            "volumes_ar": 15,
            "parse_ok": True,
        },
        "kagurabachi": {
            "slug": "kagurabachi",
            "url": "https://www.ivrea.com.ar/titulo/kagurabachi/",
            "title": "Kagurabachi",
            "title_jp": "Kagurabachi",
            "status_ar": "En curso",
            "volumes_ar": 6,
            "parse_ok": True,
        },
    }

    links = {11: "dandadan", 22: "kagurabachi"}

    calendar = [
        {
            "title": "Dandadan",
            "slug": "dandadan",
            "volume": 16,
            "kind": "tomo",
            "date": soon,
            "precision": "day",
        },
        {
            "title": "Dandadan",
            "slug": "dandadan",
            "volume": 5,
            "kind": "reedicion",
            "date": soon,
            "precision": "day",
        },
        {
            "title": "Dandadan",
            "slug": "dandadan",
            "volume": 17,
            "kind": "tomo",
            "date": later,
            "precision": "day",
        },
        {
            "title": "Kagurabachi",
            "slug": "kagurabachi",
            "volume": 7,
            "kind": "especial",
            "edition": "con sobrecubierta",
            "date": soon,
            "precision": "day",
        },
    ]

    store.save_ivrea(ivrea, links, 100.0)
    store.save_calendar(calendar, 100.0)
    catalog.load()


def test_detecta_lanzamientos_y_salta_tomos_que_ya_tiene(register, catalog):
    hoy = date.today()
    _seed_catalog(catalog, hoy)

    cliente = register("lector@test.com", name="Santi")
    uid = cliente.user["id"]

    # En su biblioteca ya tiene el tomo 5 de Dandadan (no debería avisar la reedición #5)
    # y tiene Kagurabachi #7 normal pero no edición especial (sí debe avisar la especial).
    cliente.post("/api/library/11", json={"title": "Dandadan"})
    cliente.put("/api/library/11", json={"owned": [5]})

    cliente.post("/api/library/22", json={"title": "Kagurabachi"})
    cliente.put("/api/library/22", json={"owned": [7], "special": []})

    eventos = notifications.collect_upcoming_for_user(uid, days_ahead=10)

    resumen = [(e["mal_id"], e["kind"], e["volume"]) for e in eventos]
    assert resumen == [
        (11, "tomo", 16),
        (22, "especial", 7),
    ]


def test_envio_idempotente_y_dry_run(register, catalog):
    hoy = date.today()
    _seed_catalog(catalog, hoy)

    cliente = register("santi@test.com", name="Santiago")
    cliente.post("/api/library/11", json={"title": "Dandadan"})

    enviados = []

    def falso_envio(to_email, subject, text_body, html_body):
        enviados.append((to_email, subject, text_body, html_body))

    # Dry-run no envía ni marca como enviado.
    preview = notifications.run_notifications(
        days_ahead=10,
        dry_run=True,
        refresh_calendar=False,
        sender=falso_envio,
    )
    assert preview["emails_sent"] == 0
    assert preview["events_notified"] == 2
    assert len(enviados) == 0

    # Primera corrida real: envía 1 correo con los 2 eventos.
    primera = notifications.run_notifications(
        days_ahead=10,
        dry_run=False,
        refresh_calendar=False,
        sender=falso_envio,
    )
    assert primera["emails_sent"] == 1
    assert primera["events_notified"] == 2
    assert len(enviados) == 1
    assert enviados[0][0] == "santi@test.com"
    assert "Dandadan #16" in enviados[0][2]
    assert "Reedición" in enviados[0][2]

    # Segunda corrida: idempotente, no vuelve a mandar nada.
    segunda = notifications.run_notifications(
        days_ahead=10,
        dry_run=False,
        refresh_calendar=False,
        sender=falso_envio,
    )
    assert segunda["emails_sent"] == 0
    assert segunda["events_notified"] == 0
    assert len(enviados) == 1


def test_render_email_escapa_html():
    subject, text, html_body = notifications.render_email(
        {"name": "<script>x</script>", "email": "a@b.com"},
        [{
            "mal_id": 1,
            "title": "Manga <Especial>",
            "kind": "tomo",
            "volume": 3,
            "edition": None,
            "date": "2026-12-10",
            "date_label": "10 dic",
            "days_left": 1,
            "last": False,
            "new": False,
            "url": "https://www.ivrea.com.ar/titulo/x/",
            "in_library": True,
        }],
        app_url="https://tomo-66x2.onrender.com",
    )

    assert "Manga <Especial> #3" in subject
    assert "Mañana (10 dic)" in text
    assert "<script>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "Manga &lt;Especial&gt;" in html_body
    assert "https://tomo-66x2.onrender.com" in html_body


def test_detecta_serie_nueva_en_calendario_sin_ficha_ivrea(register, catalog, mal_xml):
    hoy = date.today()
    proximo_mes = (hoy.replace(day=1) + timedelta(days=35)).replace(day=1)
    dia_exacto = (hoy + timedelta(days=4)).isoformat()

    # Solo cargamos el calendario (ivrea_titles vacío): Dandadan #1 recién
    # anunciado con mes, y Kagurabachi #14 con solo mes (no debería avisar).
    store.save_calendar([
        {
            "title": "Dandadan",
            "slug": "dandadan",
            "volume": 1,
            "kind": "tomo",
            "date": proximo_mes.isoformat(),
            "precision": "month",
            "new": True,
        },
        {
            "title": "Kagurabachi",
            "slug": "kagurabachi",
            "volume": 14,
            "kind": "tomo",
            "date": proximo_mes.isoformat(),
            "precision": "month",
            "new": False,
        },
    ], 100.0)
    catalog.load()

    cliente = register("nuevo@test.com", name="Santi")
    uid = cliente.user["id"]
    store.save_mal_export(uid, "lector", 2, mal_xml)

    # 1. Se detecta Dandadan #1 como anuncio mensual aunque no exista en ivrea_titles.
    resuelto = catalog.resolve(11, ["Dandadan"])
    assert resuelto is not None
    assert resuelto["ar_status"] == "Próximamente"
    assert resuelto["sources"] == ["calendar"]

    eventos = notifications.collect_upcoming_for_user(uid, days_ahead=10)
    assert [(e["mal_id"], e["kind"], e["volume"], e["days_left"]) for e in eventos] == [
        (11, "anuncio", 1, None),
    ]

    # Se registra el anuncio mensual como enviado.
    store.record_sent_notifications(
        uid, [(11, "anuncio", 1, proximo_mes.isoformat()[:7])]
    )
    assert notifications.collect_upcoming_for_user(uid, days_ahead=10) == []

    # 2. Cuando Ivrea le pone día exacto, vuelve a avisar la salida concreta.
    store.save_calendar([
        {
            "title": "Dandadan",
            "slug": "dandadan",
            "volume": 1,
            "kind": "tomo",
            "date": dia_exacto,
            "precision": "day",
            "new": True,
        },
    ], 200.0)
    catalog.load()

    eventos_dia = notifications.collect_upcoming_for_user(uid, days_ahead=10)
    assert [(e["mal_id"], e["kind"], e["volume"], e["days_left"]) for e in eventos_dia] == [
        (11, "tomo", 1, 4),
    ]
