"""Pruebas de reintentos HTTP del catálogo y cargas manuales fuera de MAL."""

from datetime import date, timedelta
from types import SimpleNamespace

import requests

from tomo import notifications, server, store
from tomo.sources import argentina_catalog as ac


def _setup_ivrea_series(catalog, *, slug="dandadan", title="Dandadan", volumes=14, status="En curso"):
    tomorrow = (date.today() + timedelta(days=2)).isoformat()
    catalog.ivrea = {
        slug: {
            "slug": slug,
            "title": title,
            "volumes_ar": volumes,
            "status_ar": status,
            "image": f"https://www.ivrea.com.ar/covers/{slug}.jpg",
            "url": f"https://www.ivrea.com.ar/titulo/{slug}/",
            "parse_ok": True,
        }
    }
    catalog.calendar = [
        {
            "title": title.upper(),
            "slug": slug,
            "volume": volumes + 1,
            "kind": "tomo",
            "date": tomorrow,
            "precision": "day",
            "last": False,
            "new": False,
        }
    ]
    catalog._rebuild_ivrea_index()
    return tomorrow


# ---------- reintentos HTTP (503 / timeout)

def test_get_reintenta_ante_503_y_timeout(monkeypatch):
    catalog = ac.ArgentinaCatalog()
    monkeypatch.setattr(ac.time, "sleep", lambda _s: None)

    responses = [
        SimpleNamespace(status_code=503, headers={}),
        requests.Timeout("slow ivrea"),
        SimpleNamespace(status_code=503, headers={}),
        SimpleNamespace(status_code=200, headers={}, text="ok"),
    ]
    calls = []

    def fake_get(url, timeout=30, **kwargs):
        calls.append(url)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(catalog.session, "get", fake_get)

    res = catalog._get("ivrea", "https://www.ivrea.com.ar/titulo/tower-of-god/", 0.0)

    assert res.status_code == 200
    assert len(calls) == 4


# ---------- resolución manual vinculada con Ivrea

def test_resolve_manual_auto_hereda_ivrea_y_calendario():
    catalog = ac.ArgentinaCatalog()
    _setup_ivrea_series(catalog, slug="dandadan", title="Dandadan", volumes=18)

    manual = {
        135496: {
            "mal_id": 135496,
            "title": "Dandadan",
            "publisher": "Ivrea",
            "volumes_ar": 14,
            "status": "En curso",
            "auto": True,
        }
    }

    info = catalog.resolve(135496, ["Dandadan"], manual)

    assert info is not None
    assert info["publisher"] == "Ivrea"
    # En modo auto toma los tomos actuales de Ivrea (18), no los viejos guardados (14).
    assert info["volumes_ar"] == 18
    assert info["url"] == "https://www.ivrea.com.ar/titulo/dandadan/"
    assert len(info["upcoming"]) == 1
    assert info["upcoming"][0]["volume"] == 19
    assert "ivrea" in info["sources"]
    assert "manual" in info["sources"]
    assert info["auto"] is True


def test_resolve_manual_override_misma_editorial_conserva_calendario():
    catalog = ac.ArgentinaCatalog()
    _setup_ivrea_series(catalog, slug="dandadan", title="Dandadan", volumes=18)

    manual = {
        135496: {
            "mal_id": 135496,
            "title": "Dandadan",
            "publisher": "Ivrea",
            "volumes_ar": 20,
            "status": "Completa",
            "auto": False,
        }
    }

    info = catalog.resolve(135496, ["Dandadan"], manual)

    assert info is not None
    assert info["volumes_ar"] == 20
    assert info["ar_status"] == "Completa"
    assert info["url"] == "https://www.ivrea.com.ar/titulo/dandadan/"
    assert len(info["upcoming"]) == 1


def test_resolve_manual_otra_editorial_no_mezcla_ivrea():
    catalog = ac.ArgentinaCatalog()
    _setup_ivrea_series(catalog, slug="dandadan", title="Dandadan", volumes=18)

    manual = {
        135496: {
            "mal_id": 135496,
            "title": "Dandadan",
            "publisher": "Panini",
            "volumes_ar": 5,
            "status": "En curso",
        }
    }

    info = catalog.resolve(135496, ["Dandadan"], manual)

    assert info is not None
    assert info["publisher"] == "Panini"
    assert info["volumes_ar"] == 5
    assert info["url"] is None
    assert info["upcoming"] == []
    assert info["sources"] == ["manual"]


# ---------- endpoints: búsqueda con autocompletado, alta en biblioteca y notificaciones

def test_argentina_search_devuelve_match_de_catalogo_para_autocompletar(user, catalog, monkeypatch):
    _setup_ivrea_series(catalog, slug="ichi-the-witch", title="Ichi the Witch", volumes=3)

    monkeypatch.setattr(
        server.jikan,
        "get",
        lambda endpoint, params=None: {
            "data": [
                {
                    "mal_id": 173698,
                    "title": "Madan no Ichi",
                    "title_english": "Ichi the Witch",
                    "type": "Manga",
                    "volumes": None,
                    "images": {"jpg": {"image_url": "https://cdn.example/ichi.jpg"}},
                    "url": "https://myanimelist.net/manga/173698",
                },
                {
                    "mal_id": 999999,
                    "title": "Manga Desconocido",
                    "title_english": None,
                    "type": "Manga",
                    "volumes": 4,
                    "images": {"jpg": {"image_url": "https://cdn.example/other.jpg"}},
                    "url": "https://myanimelist.net/manga/999999",
                },
            ]
        },
    )

    resp = user.get("/api/argentina/search?q=ichi").get_json()

    assert resp["ok"] is True
    by_id = {item["mal_id"]: item for item in resp["results"]}

    assert by_id[173698]["catalog"] is not None
    assert by_id[173698]["catalog"]["publisher"] == "Ivrea"
    assert by_id[173698]["catalog"]["volumes_ar"] == 3
    assert by_id[173698]["catalog"]["ar_status"] == "En curso"
    assert by_id[999999]["catalog"] is None


def test_manual_fuera_de_mal_con_biblioteca_y_notificaciones(user, catalog):
    _setup_ivrea_series(catalog, slug="ichi-the-witch", title="Ichi the Witch", volumes=3)
    me = user.get("/api/auth/me").get_json()["user"]

    res = user.post(
        "/api/argentina/manual",
        json={
            "mal_id": 173698,
            "title": "Madan no Ichi",
            "title_english": "Ichi the Witch",
            "publisher": "Ivrea",
            "volumes_ar": 3,
            "status": "En curso",
            "auto": True,
            "add_to_library": True,
        },
    ).get_json()

    assert res["ok"] is True
    assert res["in_library"] is True

    # Funciona en En Argentina incluso sin haber subido lista de MAL.
    arg_list = user.get("/api/argentina/list").get_json()
    assert arg_list["ok"] is True
    assert len(arg_list["items"]) == 1
    item = arg_list["items"][0]
    assert item["mal_id"] == 173698
    assert item["in_library"] is True
    assert item["url"] == "https://www.ivrea.com.ar/titulo/ichi-the-witch/"
    assert len(item["upcoming"]) == 1

    # Aparece también en Mi biblioteca con tomos publicados de Ivrea.
    lib = user.get("/api/library").get_json()
    assert len(lib["items"]) == 1
    assert lib["items"][0]["mal_id"] == 173698
    assert lib["items"][0]["published"] == 3

    # Y entra en los avisos automáticos por email.
    events = notifications.collect_upcoming_for_user(me["id"], days_ahead=10)
    assert len(events) == 1
    assert events[0]["mal_id"] == 173698
    assert events[0]["volume"] == 4
