"""Logo de la empresa para la representación gráfica (PDF).

Se guarda normalizado como PNG en storage/logos/{company_id}.png, sin cambios en la base de datos.
"""

import io
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from app.config import get_settings

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 25_000_000  # evita "bombas de descompresión" (imágenes pequeñas en bytes y enormes al decodificar)
MAX_SIDE_PX = 800  # suficiente para imprimir el logo a ~45 mm con buena calidad
ALLOWED_FORMATS = {"PNG", "JPEG", "GIF", "WEBP"}


class LogoError(ValueError):
    pass


def logo_path(company_id: int) -> Path:
    return get_settings().storage_path / "logos" / f"{company_id}.png"


def load_logo(company_id: int) -> bytes | None:
    path = logo_path(company_id)
    return path.read_bytes() if path.is_file() else None


def normalize_logo(data: bytes) -> tuple[bytes, tuple[int, int]]:
    """Valida la imagen y la devuelve como PNG (máximo MAX_SIDE_PX de lado). Devuelve (png, (ancho, alto))."""
    if not data:
        raise LogoError("La imagen está vacía.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise LogoError(f"La imagen supera {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            width, height = probe.size
        if fmt not in ALLOWED_FORMATS:
            raise LogoError(f"Formato {fmt} no soportado; use PNG, JPEG, GIF o WebP.")
        if width * height > MAX_PIXELS:
            raise LogoError("La imagen tiene demasiados píxeles.")
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            image = image.convert("RGBA") if image.mode in ("P", "LA", "RGBA", "PA") else image.convert("RGB")
            image.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
            out = io.BytesIO()
            image.save(out, format="PNG", optimize=True)
            return out.getvalue(), image.size
    except LogoError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise LogoError("El archivo no es una imagen válida.") from exc


def save_logo(company_id: int, data: bytes) -> tuple[int, int]:
    png, size = normalize_logo(data)
    path = logo_path(company_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return size


def delete_logo(company_id: int) -> bool:
    path = logo_path(company_id)
    if path.is_file():
        path.unlink()
        return True
    return False
