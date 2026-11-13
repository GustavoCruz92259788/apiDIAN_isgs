import pytest

from app.documents.pdf import amount_in_words, latin1, money, quantity


@pytest.mark.parametrize(("value", "expected"), [
    (0, "CERO PESOS M/CTE"),
    (1, "UN PESO M/CTE"),
    (16, "DIECISÉIS PESOS M/CTE"),
    (21, "VEINTIÚN PESOS M/CTE"),
    (31, "TREINTA Y UN PESOS M/CTE"),
    (100, "CIEN PESOS M/CTE"),
    (101, "CIENTO UN PESOS M/CTE"),
    (1000, "MIL PESOS M/CTE"),
    (21000, "VEINTIÚN MIL PESOS M/CTE"),
    (119000, "CIENTO DIECINUEVE MIL PESOS M/CTE"),
    (1_000_000, "UN MILLÓN DE PESOS M/CTE"),
    (2_500_000, "DOS MILLONES QUINIENTOS MIL PESOS M/CTE"),
    ("1785000.50", "UN MILLÓN SETECIENTOS OCHENTA Y CINCO MIL PESOS CON 50/100 M/CTE"),
    (1_000_000_000, "MIL MILLONES DE PESOS M/CTE"),
    (21_301_001, "VEINTIÚN MILLONES TRESCIENTOS UN MIL UN PESOS M/CTE"),
])
def test_amount_in_words(value, expected):
    assert amount_in_words(value) == expected


def test_amount_in_words_other_currency():
    assert amount_in_words("10.05", "USD") == "DIEZ USD CON 05/100"


def test_money_and_quantity_use_colombian_format():
    assert money("1234567.891") == "$ 1.234.567,89"
    assert money("-5") == "-$ 5,00"
    assert money("10", "USD") == "USD 10,00"
    assert quantity("1.500000") == "1,5"
    assert quantity("2500") == "2.500"


def test_latin1_keeps_spanish_and_replaces_the_rest():
    assert latin1("Dirección – “ñandú” ¿sí?") == 'Dirección - "ñandú" ¿sí?'
    assert latin1("emoji 🙂") == "emoji ?"


# --------------------------------------------------------------------------- logo

import io  # noqa: E402

from PIL import Image  # noqa: E402

from app.documents.logo import LogoError, normalize_logo  # noqa: E402
from app.documents.pdf import _fit  # noqa: E402


def _image_bytes(size, fmt, mode="RGB", color=(31, 78, 121)):
    out = io.BytesIO()
    Image.new(mode, size, color).save(out, format=fmt)
    return out.getvalue()


def test_logo_is_resized_and_converted_to_png():
    png, size = normalize_logo(_image_bytes((2000, 1000), "JPEG"))
    assert size == (800, 400)
    with Image.open(io.BytesIO(png)) as img:
        assert img.format == "PNG" and img.size == (800, 400)


def test_logo_keeps_transparency():
    png, _ = normalize_logo(_image_bytes((300, 100), "PNG", mode="RGBA", color=(0, 0, 0, 0)))
    with Image.open(io.BytesIO(png)) as img:
        assert img.mode == "RGBA"


@pytest.mark.parametrize(("data", "message"), [
    (b"", "vacía"),
    (b"esto no es una imagen", "no es una imagen"),
    (_image_bytes((10, 10), "BMP"), "no soportado"),
    (_image_bytes((6000, 5000), "PNG", mode="1", color=1), "demasiados píxeles"),
])
def test_invalid_logos_are_rejected(data, message):
    with pytest.raises(LogoError, match=message):
        normalize_logo(data)


def test_fit_keeps_aspect_ratio():
    assert _fit((800, 400), 45, 20) == (40, 20)  # limitado por el alto
    assert _fit((900, 100), 45, 20) == (45, 5)  # limitado por el ancho
