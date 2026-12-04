"""
Extracción automática del color de borde/lomo a partir de portadas de manga.

En mangas con lectura japonesa (como las ediciones argentinas de Ivrea),
el lomo se une al borde derecho de la tapa. Se analiza esa franja lateral
de la imagen y el resultado se guarda en caché en PostgreSQL (cover_colors)
para no volver a descargar la misma portada.
"""

from __future__ import annotations

import colorsys
import io
import logging
import re
from typing import Optional
from urllib.parse import urlparse

import requests

log = logging.getLogger("tomo.spine_color")

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

# Solo se descargan imágenes de dominios de portadas conocidos (contra SSRF).
ALLOWED_COVER_HOSTS = frozenset({
    "www.ivrea.com.ar",
    "ivrea.com.ar",
    "cdn.myanimelist.net",
    "myanimelist.net",
})

MAX_IMAGE_BYTES = 2 * 1024 * 1024
REQUEST_TIMEOUT = 8
USER_AGENT = "Tomo/1.0 (herramienta personal de biblioteca de manga)"


def clean_hex_color(value: object) -> Optional[str]:
    """Valida y normaliza '#RRGGBB' en minúsculas. None si viene vacío."""

    if value is None or value == "":
        return None

    text = str(value).strip()

    if not HEX_COLOR_RE.match(text):
        raise ValueError("El color tiene que estar en formato #RRGGBB.")

    return text.lower()


def is_allowed_cover_url(url: Optional[str]) -> bool:

    if not url:
        return False

    parsed = urlparse(url.strip())

    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() in ALLOWED_COVER_HOSTS
    )


def extract_color_from_bytes(raw: bytes) -> Optional[str]:
    """
    Devuelve el color dominante (#rrggbb) de la franja derecha de la portada.
    Si Pillow no está instalado o la imagen no se puede leer, devuelve None.
    """

    try:
        from PIL import Image
    except ImportError:
        log.warning("Pillow no está instalado; se omite extracción de color")
        return None

    try:

        with Image.open(io.BytesIO(raw)) as img:

            rgb = img.convert("RGB")
            rgb.thumbnail((96, 144))
            width, height = rgb.size

            if width < 4 or height < 4:
                return None

            # Franja derecha (donde pega el lomo en lectura oriental),
            # evitando un pequeño margen exterior por posibles bordes de recorte.
            x0 = max(0, int(width * 0.86))
            x1 = max(x0 + 1, int(width * 0.98))
            y0 = max(0, int(height * 0.12))
            y1 = max(y0 + 1, int(height * 0.88))

            strip = rgb.crop((x0, y0, x1, y1))

            quantized = strip.quantize(
                colors=6, method=Image.Quantize.MEDIANCUT
            )

            palette = quantized.getpalette() or []
            counts = quantized.getcolors() or []

    except Exception:
        return None

    clusters: list[tuple[int, tuple[int, int, int]]] = []

    for count, idx in counts:
        offset = idx * 3
        if offset + 2 < len(palette):
            clusters.append(
                (count, (palette[offset], palette[offset + 1], palette[offset + 2]))
            )

    if not clusters:
        return None

    clusters.sort(key=lambda item: item[0], reverse=True)
    total_pixels = sum(count for count, _ in clusters)

    top_count, top_rgb = clusters[0]

    # Si el borde es claramente uniforme (p. ej. lomo blanco, negro o liso),
    # respetamos ese color real aunque no sea saturado.
    if total_pixels > 0 and top_count / total_pixels >= 0.60:
        r, g, b = top_rgb
        return f"#{r:02x}{g:02x}{b:02x}"

    # En tapas ilustradas hasta el borde, priorizamos tonos con algo más de
    # presencia cromática en lugar de un gris intermedio.
    best_rgb = top_rgb
    best_score = -1.0

    for count, (r, g, b) in clusters:
        _, sat, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        score = count * (0.35 + sat)
        if score > best_score:
            best_score = score
            best_rgb = (r, g, b)

    r, g, b = best_rgb
    return f"#{r:02x}{g:02x}{b:02x}"


def fetch_and_extract_color(url: str) -> Optional[str]:
    """Descarga una portada permitida (con tope de tamaño) y extrae su color."""

    if not is_allowed_cover_url(url):
        return None

    try:

        response = requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
            stream=True,
        )

        if response.status_code != 200:
            response.close()
            return None

        # Verifica también el destino final tras redirecciones.
        if not is_allowed_cover_url(response.url):
            response.close()
            return None

        chunks = []
        total = 0

        try:
            for chunk in response.iter_content(chunk_size=16384):
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    return None
                chunks.append(chunk)
        finally:
            response.close()

    except requests.RequestException:
        return None

    return extract_color_from_bytes(b"".join(chunks))
