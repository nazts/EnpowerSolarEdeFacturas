"""Descargas de PDF: el nombre del archivo llega limpio al navegador.

El problema: Starlette por defecto percent-encodea el nombre con tildes
('MARÍA PÉREZ 123.pdf' -> 'MAR%C3%8DA...') y Chrome lo muestra literal,
pareciendo un archivo basura. `_descarga` arma un Content-Disposition con
nombre ASCII de respaldo + variante UTF-8 (RFC 5987).
"""
from app.dashboard import _descarga


def test_nombre_con_tildes_tiene_respaldo_ascii():
    cabecera = _descarga("MARÍA PÉREZ 1234567-8.pdf")
    assert 'filename="MARIA PEREZ 1234567-8.pdf"' in cabecera
    assert "filename*=UTF-8''" in cabecera
    assert "%C3%8D" in cabecera and "%C3%89" in cabecera  # Í y É en UTF-8


def test_nombre_ascii_no_se_rompe():
    cabecera = _descarga("RFQ-2026-001.pdf")
    assert 'filename="RFQ-2026-001.pdf"' in cabecera
    assert "attachment;" in cabecera


def test_inline_usa_inline():
    assert _descarga("X.pdf", inline=True).startswith("inline;")
    assert _descarga("X.pdf").startswith("attachment;")


def test_sin_extension_ni_nombre_vacio_no_deja_cabecera_rota():
    cabecera = _descarga("")
    assert 'filename="documento' in cabecera
    assert "filename*=UTF-8''" in cabecera
