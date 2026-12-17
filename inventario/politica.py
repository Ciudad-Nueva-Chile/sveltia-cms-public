"""Qué hacer con cada título según su categoría de gestión.

La «decisión manual» del catálogo (Sveltia) siempre manda sobre estas reglas:

    A Recurrente                Reponer             hasta el nivel objetivo S (modelo compuesto al 90 %)
    A Estacional                Temporada           un pedido anual que debe llegar antes de septiembre
    B                           Reponer lo vendido  lo vendido desde el embarque anterior, solo cuando la bodega llega a cero
    C y D                       No reponer          solo se muestran con su valor; una D agotada la decide la Fundación
    Sin categoría               A pedido            no se mantiene stock

Cantidades:
- B: unidades vendidas desde el embarque anterior, es decir, la última llegada registrada del origen donde se compra (o la
  del propio título, si es más reciente; sin ninguna, desde el inicio de la ventana), menos lo que ya viene en camino.
- Estacional: se pide entre junio y agosto, hasta la venta neta de la última temporada completa (septiembre a marzo).
"""
from __future__ import annotations

import pandas as pd

POLITICAS = ("Reponer", "Reponer lo vendido", "Temporada", "No reponer", "A pedido")
MESES_PEDIDO_TEMPORADA = (6, 7, 8)     # para que llegue antes de septiembre
MESES_TEMPORADA = (9, 10, 11, 12, 1, 2, 3)


def decidir(categoria: str, clase: str, manual: str = "") -> str:
    manual = (manual or "").strip()
    if manual and manual.lower() != "auto":
        for p in POLITICAS:
            if p.lower() == manual.lower():
                return p
    if categoria == "A":
        if clase == "Estacional":
            return "Temporada"
        return "Reponer"
    if categoria == "B":
        return "Reponer lo vendido"
    if categoria in ("C", "D"):
        return "No reponer"
    return "A pedido"


def reponer_lo_vendido(vendido_desde_importacion: float, en_camino: float, bodega: float = 0) -> int:
    """B: lo vendido desde el embarque anterior, menos lo que ya viene en camino, y solo cuando la bodega llegó a cero.
    Mientras queden ejemplares se vende de lo que hay: 67 de los 77 títulos B con existencias del diagnóstico tenían en
    bodega tanto o más de lo que vendieron en 20 meses."""
    if bodega > 0:
        return 0
    return int(max(0, round(vendido_desde_importacion - en_camino)))


def ultima_temporada(fecha_corte: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Inicio y fin de la última temporada completa (septiembre a marzo) antes de la fecha de corte."""
    anio = fecha_corte.year if fecha_corte.month >= 4 else fecha_corte.year - 1
    return pd.Timestamp(anio - 1, 9, 1), pd.Timestamp(anio, 3, 31, 23, 59)


def es_mes_de_pedido_temporada(fecha_corte: pd.Timestamp) -> bool:
    return fecha_corte.month in MESES_PEDIDO_TEMPORADA
