"""Categorías de gestión A, B, C y D.

Adaptan las categorías AA, BB, CC y DD de Flores y Whybark (1987). Como la criticidad no puede evaluarse título por
título con el registro disponible, se usa la recurrencia de la demanda y la salida de bodega:

    A   clase Recurrente o Estacional
    B   clase Esporádica (venta neta en uno o dos meses de la ventana)
    C   sin venta neta y con salida en guía de despacho en la ventana, con existencias en bodega o en consignación
    D   no se repone: con existencias y sin venta neta ni salida en guía, o con existencias y un solo ejemplar vendido en la
        ventana hace 12 meses o más (sin existencias, ese título queda sin categoría). Una vez en D, el título sigue en D aunque venda, salvo que pase a A o que se cambie a mano;
        al agotarse, la Fundación decide si sigue en el catálogo.
    Sin categoría   sin existencias y sin demanda, o sin existencias y con una venta única antigua (se exhibe igual en el sitio)

Prioridad: primero la demanda (A y B), después C y D. La categoría se recalcula en cada ejecución con los últimos 20
meses: no hay una revisión aparte.
"""
from __future__ import annotations

import pandas as pd

IVA = 0.19
SIN_CATEGORIA = "Sin categoría"
ORDEN = ("A", "B", "C", "D", SIN_CATEGORIA)
DESCRIPCION = {
    "A": "Demanda recurrente o previsible",
    "B": "Venta ocasional (uno o dos meses)",
    "C": "Salió en guía sin facturar (en bodega o en consignación)",
    "D": "No se repone",
    SIN_CATEGORIA: "Sin existencias y sin demanda, o con una venta única antigua",
}


def categoria(clase: str, bodega: float, salida_guia: bool, venta_unica_antigua: bool = False, era_d: bool = False,
              consignacion: float = 0) -> str:
    """`venta_unica_antigua`: vendió un solo ejemplar en la ventana y hace 12 meses o más. `era_d`: estaba en D en el
    cálculo anterior (columna «Categoría de gestión» de «Inventario»)."""
    if clase in ("Recurrente", "Estacional"):
        return "A"
    if era_d:
        return "D"
    if clase == "Esporádica":
        if venta_unica_antigua:
            return "D" if bodega > 0 else SIN_CATEGORIA
        return "B"
    if salida_guia and (bodega > 0 or consignacion > 0):
        return "C"          # salió en guía y no se vendió: sus ejemplares están en bodega o en poder de los clientes
    if bodega > 0:
        return "D"
    return SIN_CATEGORIA


def venta_unica_antigua(serie, meses: int) -> bool:
    """Un solo ejemplar vendido en la serie mensual de la ventana, y el último mes con venta hace `meses` o más."""
    vals = [float(x) for x in serie]
    if round(sum(vals)) != 1:
        return False
    ultimo = max(i for i, x in enumerate(vals) if x > 0)
    return (len(vals) - 1 - ultimo) >= meses


def resumen_categorias(t: pd.DataFrame) -> pd.DataFrame:
    """Por categoría: títulos, títulos con existencias, ejemplares, valor a precio de venta y % del valor
    """
    t = t.assign(_bodega=t["bodega"].clip(lower=0))
    t = t.assign(_valor=t["_bodega"] * t["precio_lista"])
    total = float(t["_valor"].sum()) or 1.0
    filas = []
    for c in ORDEN:
        g = t[t["categoria_gestion"] == c]
        filas.append({"categoria": c, "criterio": DESCRIPCION[c], "titulos": int(len(g)),
                      "con_existencias": int((g["_bodega"] > 0).sum()), "ejemplares": int(g["_bodega"].sum()),
                      "valor_pvp": int(g["_valor"].sum()), "pct_valor": round(float(g["_valor"].sum()) / total, 4)})
    filas.append({"categoria": "Total", "criterio": "", "titulos": int(len(t)), "con_existencias": int((t["_bodega"] > 0).sum()),
                  "ejemplares": int(t["_bodega"].sum()), "valor_pvp": int(t["_valor"].sum()), "pct_valor": 1.0 if len(t) else 0.0})
    return pd.DataFrame(filas)
