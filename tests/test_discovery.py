"""Pruebas de Descubrir: mangas en Reading asociados a cada revista."""

from tomo import server
from tomo.sources.argentina_catalog import argentina_catalog
from tomo.sources.jikan_client import JikanClient


def _fake_jikan_client():
    """Cliente Jikan aislado sin tocar la caché en PostgreSQL ni internet."""
    client = JikanClient()
    client.load_disk_cache = lambda *args, **kwargs: None
    client.save_disk_cache = lambda *args, **kwargs: None
    return client


def test_detect_magazines_incluye_ids_de_reading_y_guarda_portadas():
    client = _fake_jikan_client()

    payloads = {
        "/manga/1": {
            "data": {
                "images": {"jpg": {"large_image_url": "https://cdn.example/1.jpg"}},
                "serializations": [{"mal_id": 83, "name": "Shounen Jump (Weekly)"}],
            }
        },
        "/manga/2": {
            "data": {
                "images": {"jpg": {"image_url": "https://cdn.example/2.jpg"}},
                "serializations": [{"mal_id": 83, "name": "Shounen Jump (Weekly)"}],
            }
        },
        "/manga/3": {
            "data": {
                "images": {"jpg": {"large_image_url": "https://cdn.example/3.jpg"}},
                "serializations": [{"mal_id": 23, "name": "Afternoon"}],
            }
        },
    }

    client.get = lambda endpoint, params=None: payloads[endpoint]

    result = client.detect_magazines([3, 1, 2])

    by_name = {mag["name"]: mag for mag in result["magazines"]}

    assert set(by_name) == {"Shounen Jump (Weekly)", "Afternoon"}
    assert by_name["Shounen Jump (Weekly)"]["manga_ids"] == [1, 2]
    assert by_name["Afternoon"]["manga_ids"] == [3]
    assert client.cover_urls == {
        1: "https://cdn.example/1.jpg",
        2: "https://cdn.example/2.jpg",
        3: "https://cdn.example/3.jpg",
    }


def test_build_search_result_devuelve_reading_matches_sin_mezclarlos_en_results():
    client = _fake_jikan_client()

    raw_mangas = [
        {
            "mal_id": 10,
            "title": "Chainsaw Man",
            "url": "https://myanimelist.net/manga/10",
            "images": {"jpg": {"large_image_url": "https://cdn.example/csm.jpg"}},
            "score": 8.7,
            "members": 500000,
        },
        {
            "mal_id": 20,
            "title": "Sakamoto Days",
            "url": "https://myanimelist.net/manga/20",
            "images": {"jpg": {"image_url": "https://cdn.example/sd.jpg"}},
            "score": 8.1,
            "members": 200000,
        },
    ]

    result = client.build_search_result(
        raw_mangas,
        1,
        {10},
        False,
    )

    assert [m["mal_id"] for m in result["results"]] == [20]
    assert result["excluded"] == 1
    assert result["pages_checked"] == 1
    assert result["reading_matches"] == {
        10: {
            "mal_id": 10,
            "title": "Chainsaw Man",
            "url": "https://myanimelist.net/manga/10",
            "image": "https://cdn.example/csm.jpg",
        }
    }


def test_run_discovery_devuelve_reading_por_revista_con_portadas(monkeypatch):
    client = _fake_jikan_client()
    client.cover_urls = {11: "https://cdn.example/11.jpg"}
    argentina_catalog.covers = {12: "https://cdn.example/12.jpg"}

    monkeypatch.setattr(server, "jikan", client)
    monkeypatch.setattr(
        client,
        "detect_magazines",
        lambda reading_ids, progress_callback=None: {
            "magazines": [
                {"mal_id": 83, "name": "Shounen Jump (Weekly)", "manga_ids": [10, 11, 12]},
            ],
            "failed": 0,
            "checked": len(reading_ids),
            "cache_hits": 0,
        },
    )
    monkeypatch.setattr(
        client,
        "search_manga",
        lambda magazine_id, reading_ids, order_by="score", progress_callback=None: {
            "results": [{"mal_id": 99, "title": "Nuevo Manga", "score": 8.0, "members": 1000}],
            "excluded": 1,
            "pages_checked": 1,
            "cache_hit": False,
            "reading_matches": {
                10: {
                    "mal_id": 10,
                    "title": "Chainsaw Man",
                    "url": "https://myanimelist.net/manga/10",
                    "image": "https://cdn.example/10.jpg",
                }
            },
        },
    )
    monkeypatch.setattr(
        client,
        "get_latest_chapter_discussion",
        lambda manga_id: {
            "forum_status": "empty",
            "latest_chapter": None,
            "chapter_date": None,
            "chapter_url": None,
            "chapter_title": None,
            "forum_error": None,
        },
    )

    job_id = "test-job-reading"
    server.discovery_jobs[job_id] = {
        "user_id": 1,
        "status": "running",
        "phase": "magazines",
        "message": "",
        "magazines": [],
        "reading_by_magazine": {},
        "total_magazines": 0,
        "completed_count": 0,
        "current_index": 0,
        "current_magazine": "",
        "current_page": 0,
        "total_pages": 0,
        "lookup_failed": 0,
        "fatal_error": None,
        "sections": [],
        "errors": 0,
        "forum_total": 0,
        "forum_completed": 0,
        "forum_errors": 0,
        "forum_updates": [],
    }

    reading_mangas = {
        10: {"mal_id": 10, "title": "Chainsaw Man"},
        11: {"mal_id": 11, "title": "Kagurabachi"},
        12: {"mal_id": 12, "title": "Centuria"},
    }

    server.run_discovery(job_id, {10, 11, 12}, reading_mangas)

    job = server.discovery_jobs[job_id]

    assert job["status"] == "completed"
    assert "Shounen Jump (Weekly)" in job["reading_by_magazine"]

    section = job["sections"][0]
    reading_by_id = {item["mal_id"]: item for item in section["reading"]}

    assert set(reading_by_id) == {10, 11, 12}
    assert reading_by_id[10]["image"] == "https://cdn.example/10.jpg"
    assert reading_by_id[11]["image"] == "https://cdn.example/11.jpg"
    assert reading_by_id[12]["image"] == "https://cdn.example/12.jpg"
    assert reading_by_id[10]["url"] == "https://myanimelist.net/manga/10"
    assert reading_by_id[11]["title"] == "Kagurabachi"


def test_discover_status_expone_reading_by_magazine_y_reading_en_secciones(user):
    me = user.get("/api/auth/me").get_json()["user"]
    job_id = "job-http-reading"

    reading_items = [
        {
            "mal_id": 10,
            "title": "Chainsaw Man",
            "image": "https://cdn.example/10.jpg",
            "url": "https://myanimelist.net/manga/10",
        }
    ]

    server.discovery_jobs[job_id] = {
        "user_id": me["id"],
        "status": "completed",
        "phase": "finished",
        "message": "Catálogo completado.",
        "magazines": ["Shounen Jump (Weekly)"],
        "reading_by_magazine": {"Shounen Jump (Weekly)": reading_items},
        "total_magazines": 1,
        "completed_count": 1,
        "current_index": 1,
        "current_magazine": "Shounen Jump (Weekly)",
        "current_page": 1,
        "total_pages": 1,
        "lookup_failed": 0,
        "fatal_error": None,
        "sections": [
            {
                "name": "Shounen Jump (Weekly)",
                "status": "completed",
                "count": 0,
                "reading": reading_items,
                "results": [],
            }
        ],
        "errors": 0,
        "forum_total": 0,
        "forum_completed": 0,
        "forum_errors": 0,
        "forum_updates": [],
    }

    data = user.get(f"/api/discover-status/{job_id}").get_json()

    assert data["ok"] is True
    assert data["reading_by_magazine"] == {"Shounen Jump (Weekly)": reading_items}
    assert data["sections"][0]["reading"] == reading_items
