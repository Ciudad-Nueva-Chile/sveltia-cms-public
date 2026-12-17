import math
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.stats import poisson

from inventario import categorias, demanda, politica, stock
from inventario.config import HISTORIA_MESES, INICIO_DEMANDA, Parametros, cargar_parametros
from inventario.modelo import calcular, conteo_ciclico


# ---------- Clase de demanda por meses con venta (k) ----------
def test_clase_por_k():
    s = np.zeros(21)
    assert demanda.clasificar(s)[:2] == ("Sin venta neta", 0)
    s[5] = 3
    assert demanda.clasificar(s)[:2] == ("Esporádica", 1)
    s[9] = 1
    assert demanda.clasificar(s)[:2] == ("Esporádica", 2)         # «Puntual» se funde en Esporádica
    s[15] = 2
    assert demanda.clasificar(s)[:2] == ("Recurrente", 3)


def test_tres_o_mas_meses_es_recurrente_cualquiera_sea_el_cuadrante():
    clase, k, adi, cv2 = demanda.clasificar(np.full(21, 4.0))          # zona suave
    assert clase == "Recurrente" and k == 21 and adi == 1 and cv2 == 0
    # Casi todos los meses pero con tamaños muy distintos: CV² alto, también Recurrente
    assert demanda.clasificar(np.array([1, 10, 1, 12, 1, 9, 2, 11] * 2, dtype=float))[0] == "Recurrente"


def test_adi_y_cv2_son_informativos():
    s = np.array([0, 2, 0, 0, 2, 0, 0, 2, 0, 0, 2, 0], dtype=float)  # ADI 3, tamaño constante
    adi, cv2 = demanda.indicadores(s)
    assert adi == 3 and cv2 == 0
    assert demanda.cuadrante(adi, cv2) == "Intermitente"
    assert demanda.cuadrante(1.0, 0.8) == "Errática"
    assert demanda.cuadrante(*demanda.indicadores(np.array([0, 1, 0, 0, 9, 0, 0, 1, 0, 0, 12, 0], dtype=float))) == "Grumosa"
    assert math.isnan(demanda.indicadores(np.array([0, 0, 3.0]))[0])   # un solo mes: sin indicadores


# ---------- Pronóstico SBA ----------
def test_sba_demanda_regular_intermitente():
    # 2 unidades cada 3 meses → tasa 0,667; SBA la corrige por (1 - alfa/2)
    s = np.array([0, 0, 2] * 8, dtype=float)
    assert demanda.sba(s, 0.1) == pytest.approx((1 - 0.05) * 2 / 3, rel=1e-6)


def test_sba_sin_demanda_es_cero_y_esporadica_no_se_estima():
    assert demanda.sba(np.zeros(6)) == 0
    s = np.zeros(21); s[3] = 5
    assert demanda.pronosticar(s, "Esporádica", 0.15) == 0


# ---------- Nivel objetivo S sin tamaños de pedido: Poisson al 95 % con T y L por origen ----------
def test_nivel_objetivo_es_el_percentil_de_poisson():
    lam, T, L = 0.66, 8.5, 7 / 30
    assert demanda.nivel_objetivo(lam, T, L, 0.95) == int(poisson.ppf(0.95, lam * (T + L)))
    assert demanda.nivel_objetivo(0, T, L) == 0


# ---------- Nivel objetivo S: modelo compuesto (pedidos Poisson × tamaño registrado) ----------
def test_compuesto_con_pedidos_de_un_ejemplar_es_poisson():
    for lam, T, L in ((0.66, 6, 39 / 30), (2.3, 6, 5.5 / 30), (0.08, 6, 39 / 30)):
        assert demanda.nivel_objetivo(lam, T, L, 0.95, [1, 1, 1]) == int(poisson.ppf(0.95, lam * (T + L)))


def test_compuesto_exacto_con_pedidos_de_dos():
    # Un pedido esperado de 2 ejemplares siempre: la venta es 2 × Poisson(1), su percentil 95 es 2 × 3 = 6
    assert demanda._percentil_compuesto(1.0, [2, 2], 0.95) == 6
    assert demanda.nivel_objetivo(2 / 6.5, 6, 0.5, 0.95, [2]) == 6


def test_compuesto_coincide_con_simulacion_y_supera_a_poisson():
    rng = np.random.default_rng(0)
    tamanos = [1, 1, 1, 2, 2, 3, 5, 10]
    lam, T, L = 1.5, 6, 5.5 / 30
    S = demanda.nivel_objetivo(lam, T, L, 0.95, tamanos)
    pedidos = rng.poisson(lam * (T + L) / np.mean(tamanos), 200000)
    venta = np.array([rng.choice(tamanos, k).sum() if k else 0 for k in pedidos])
    assert (venta <= S).mean() >= 0.95 and (venta <= S - 1).mean() < 0.95
    assert S > demanda.nivel_objetivo(lam, T, L, 0.95)


def test_compuesto_sin_tamanos_o_con_todos_de_uno_es_la_poisson_simple():
    for lam, T, L in ((0.66, 6, 39 / 30), (2.3, 6, 5.5 / 30), (0.08, 6, 39 / 30), (12.5, 6, 39 / 30)):
        poisson_simple = int(poisson.ppf(0.95, lam * (T + L)))
        assert demanda.nivel_objetivo(lam, T, L, 0.95) == poisson_simple
        assert demanda.nivel_objetivo(lam, T, L, 0.95, []) == poisson_simple
        assert demanda.nivel_objetivo(lam, T, L, 0.95, [1, 1, 1, 1]) == poisson_simple
        # La recursión de Panjer con pedidos de 1 es la misma Poisson
        assert demanda._percentil_compuesto(lam * (T + L), [1], 0.95) == poisson_simple


def test_panjer_coincide_con_la_formula_exacta_de_un_caso_chico():
    # Pedidos Poisson(1) de 1 o 3 ejemplares con igual probabilidad; P(0) = e⁻¹, P(1) = e⁻¹/2, P(2) = e⁻¹/8, P(3) = ...
    e = math.exp(-1)
    p3 = e * (1 / 48 + 1 / 2)          # tres pedidos de 1, o uno de 3
    assert demanda._percentil_compuesto(1.0, [1, 3], e + e / 2 + e / 8 + p3 - 1e-9) == 3
    assert demanda._percentil_compuesto(1.0, [1, 3], e + e / 2 + e / 8 + p3 + 1e-9) == 4


def test_tamanos_de_pedido_son_las_lineas_de_venta_del_titulo():
    mov = _mov([("2026-01-05", "a", "venta", 3), ("2026-02-05", "a", "consignacion_liquidada", 2),
                ("2026-03-05", "a", "venta_perdida", 1), ("2026-04-05", "a", "devolucion_cliente", 2),
                ("2026-04-06", "a", "consignacion_salida", 9), ("2026-04-07", "a", "importacion", 50),
                ("2026-05-05", "b", "venta", 1), ("2027-01-01", "a", "venta", 7)])
    t = demanda.tamanos_de_pedido(mov, pd.Timestamp("2026-08-31"))
    assert sorted(t["a"]) == [1, 2, 3] and t["b"] == [1]


def test_stock_de_seguridad_es_s_menos_la_demanda_del_horizonte():
    catalogo = _catalogo([{"id": "x", "titulo": "x", "origen": "Argentina", "precio_lista": 1000}])
    filas = [("2024-12-01", "x", "inventario_inicial", 200)]
    filas += [(f"2026-0{m}-10", "x", "venta", c) for m, c in ((1, 5), (3, 1), (5, 8), (7, 2))]
    r = calcular(catalogo, _mov(filas), pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31"))
    t = r.titulos.set_index("id").loc["x"]
    media = demanda.demanda_horizonte(demanda.sba(r.series.loc["x"].to_numpy(dtype=float), 0.15), 3, 5.5 / 30)
    assert t["clase"] == "Recurrente" and t["nivel_objetivo"] == demanda.nivel_objetivo(media / (3 + 5.5 / 30), 3, 5.5 / 30, 0.90, [5, 1, 8, 2])
    assert t["demanda_horizonte"] == pytest.approx(media, abs=0.05)
    assert t["stock_seguridad"] == pytest.approx(t["nivel_objetivo"] - media, abs=0.05)
    assert t["nivel_objetivo"] > int(poisson.ppf(0.90, media))     # los pedidos grandes piden más colchón que la Poisson


def test_esporadica_repone_lo_vendido_sin_s_ni_stock_de_seguridad():
    catalogo = _catalogo([{"id": "b", "titulo": "b", "origen": "España", "precio_lista": 1000}])
    filas = [("2024-12-01", "b", "inventario_inicial", 2), ("2026-03-10", "b", "venta", 2)]   # se agota: se repone lo vendido
    r = calcular(catalogo, _mov(filas), pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31"))
    t = r.titulos.set_index("id").loc["b"]
    assert t["categoria_gestion"] == "B" and t["politica"] == "Reponer lo vendido"
    assert t["nivel_objetivo"] == 0 and t["stock_seguridad"] == "" and t["demanda_horizonte"] == "" and t["sugerido"] == 2


def test_t_y_l_por_origen():
    p = Parametros()
    assert p.intervalo_meses("Argentina") == 3 and p.plazo_meses("Argentina") == pytest.approx(5.5 / 30)
    assert p.intervalo_meses("España") == 6 and p.plazo_meses("España") == pytest.approx(39 / 30)
    assert p.intervalo_meses("Uruguay") == 6            # todo origen distinto de Argentina se trata como España
    assert p.origen("Argentina").meses_embarque == [2, 5, 8, 11] and not p.origen("España").meses_embarque
    assert p.nivel_servicio == 0.90 and HISTORIA_MESES == 20


def test_humo_s_con_lambda_t_y_l_conocidos():
    """Prueba de humo: S con λ, T y L conocidos coincide con scipy para ambos orígenes."""
    p = Parametros()
    for origen, lam in (("España", 0.5), ("Argentina", 0.5), ("España", 2.3)):
        media = lam * (p.intervalo_meses(origen) + p.plazo_meses(origen))
        assert demanda.nivel_objetivo(lam, p.intervalo_meses(origen), p.plazo_meses(origen), p.nivel_servicio) == \
            int(poisson.ppf(0.90, media))


# ---------- Categorías A, B, C y D ----------
@pytest.mark.parametrize("clase,bodega,guia,esperada", [
    ("Recurrente", 0, False, "A"), ("Recurrente", 3, True, "A"), ("Estacional", 0, False, "A"),
    ("Esporádica", 2, True, "B"),          # la demanda manda sobre la guía
    ("Sin venta neta", 4, True, "C"), ("Sin venta neta", 4, False, "D"), ("Sin venta neta", 0, True, "Sin categoría"),
])
def test_categoria(clase, bodega, guia, esperada):
    assert categorias.categoria(clase, bodega, guia) == esperada


def test_d_por_venta_unica_antigua_y_d_se_mantiene():
    assert categorias.categoria("Esporádica", 3, False, venta_unica_antigua=True) == "D"
    assert categorias.categoria("Esporádica", 0, False, venta_unica_antigua=True) == "Sin categoría"   # sin existencias
    assert categorias.categoria("Esporádica", 3, False, era_d=True) == "D"          # vendió, pero no se repone
    assert categorias.categoria("Sin venta neta", 0, False, era_d=True) == "D"      # agotada: decide la Fundación
    assert categorias.categoria("Recurrente", 3, False, era_d=True) == "A"         # si pasa a recurrente, vuelve a A


def test_c_cuenta_lo_que_esta_en_consignacion():
    assert categorias.categoria("Sin venta neta", 0, True, consignacion=4) == "C"   # todo en poder de clientes
    assert categorias.categoria("Sin venta neta", 0, True) == "Sin categoría"       # salió en guía, pero ya no queda nada


def test_venta_unica_antigua():
    serie = [0] * 20
    serie[5] = 1
    assert categorias.venta_unica_antigua(serie, 12)          # vendió en el mes 6 de 20: hace 14 meses
    serie[5], serie[12] = 0, 1
    assert not categorias.venta_unica_antigua(serie, 12)      # hace 7 meses
    serie[5] = 1
    assert not categorias.venta_unica_antigua(serie, 12)      # dos ejemplares


# ---------- Política por categoría ----------
def test_politica_manual_manda():
    assert politica.decidir("D", "Sin venta neta", manual="Reponer lo vendido") == "Reponer lo vendido"
    assert politica.decidir("A", "Recurrente", manual="auto") == "Reponer"


@pytest.mark.parametrize("categoria,clase,esperada", [
    ("A", "Recurrente", "Reponer"), ("A", "Estacional", "Temporada"), ("B", "Esporádica", "Reponer lo vendido"),
    ("C", "Sin venta neta", "No reponer"), ("D", "Sin venta neta", "No reponer"), ("Sin categoría", "Sin venta neta", "A pedido"),
])
def test_politica_por_categoria(categoria, clase, esperada):
    assert politica.decidir(categoria, clase) == esperada


def test_bb_repone_lo_vendido_menos_lo_que_viene():
    assert politica.reponer_lo_vendido(5, 2) == 3
    assert politica.reponer_lo_vendido(1, 4) == 0
    assert politica.reponer_lo_vendido(5, 0, bodega=3) == 0      # quedan ejemplares: se vende de lo que hay
    assert politica.reponer_lo_vendido(5, 0, bodega=0) == 5


# ---------- Existencias ----------
def _mov(filas):
    df = pd.DataFrame(filas, columns=["fecha", "id", "tipo", "cantidad"] + (["cliente"] if len(filas) and len(filas[0]) > 4 else []))
    if "cliente" not in df:
        df["cliente"] = ""
    df["fecha"] = pd.to_datetime(df["fecha"])
    return df


def test_consignacion_no_descuenta_dos_veces():
    mov = _mov([
        ("2025-01-01", "x", "importacion", 10),
        ("2025-02-01", "x", "consignacion_salida", 4),
        ("2025-06-01", "x", "consignacion_liquidada", 3),   # la factura de liquidación no toca la bodega
        ("2025-07-01", "x", "consignacion_devolucion", 1),
        ("2025-08-01", "x", "venta", 2),
    ])
    ex = stock.existencias(mov, pd.DataFrame(columns=["id", "cantidad"]), pd.Timestamp("2025-12-31")).set_index("id")
    assert ex.loc["x", "bodega"] == 10 - 4 + 1 - 2
    assert ex.loc["x", "consignacion"] == 0
    assert pd.isna(ex.loc["x", "consignacion_desde"])


def test_consignacion_abierta_mas_antigua():
    mov = _mov([
        ("2025-01-01", "x", "consignacion_salida", 2),
        ("2025-03-01", "x", "consignacion_salida", 2),
        ("2025-04-01", "x", "consignacion_liquidada", 2),  # liquida la primera (FIFO)
    ])
    ex = stock.existencias(mov, pd.DataFrame(columns=["id", "cantidad"]), pd.Timestamp("2025-12-31")).set_index("id")
    assert ex.loc["x", "consignacion_desde"] == pd.Timestamp("2025-03-01")


def test_venta_neta_incluye_la_venta_perdida_y_no_la_guia():
    mov = _mov([("2026-01-01", "x", "importacion", 5), ("2026-02-01", "x", "venta_perdida", 3),
                ("2026-02-15", "x", "consignacion_salida", 2), ("2026-03-01", "x", "venta", 1)])
    ex = stock.existencias(mov, pd.DataFrame(columns=["id", "cantidad"]), pd.Timestamp("2026-03-31")).set_index("id")
    assert ex.loc["x", "bodega"] == 5 - 2 - 1
    serie = demanda.venta_neta_mensual(mov, ["x"], pd.Timestamp("2026-03-31"), 3)
    assert serie.loc["x"].tolist() == [0, 3, 1]


# ---------- Cálculo completo ----------
def _catalogo(filas):
    base = {"isbn": "", "categoria": "", "clase_manual": "", "politica_manual": "", "compra_en": ""}
    return pd.DataFrame([base | f for f in filas])


def test_calculo_completo_categorias_politica_y_s():
    catalogo = _catalogo([
        {"id": "aa", "titulo": "Rota", "origen": "España", "precio_lista": 20000},
        {"id": "bb", "titulo": "Ocasional", "origen": "Argentina", "precio_lista": 20000},
        {"id": "cc", "titulo": "En guía", "origen": "España", "precio_lista": 20000},
        {"id": "dd", "titulo": "Quieto", "origen": "España", "precio_lista": 20000},
        {"id": "sc", "titulo": "Nada", "origen": "España", "precio_lista": 20000},
        {"id": "co", "titulo": "Evento", "origen": "España", "precio_lista": 20000},
    ])
    filas = [("2025-01-01", "aa", "inventario_inicial", 2), ("2025-01-01", "cc", "inventario_inicial", 6),
             ("2025-01-01", "dd", "inventario_inicial", 4), ("2025-01-01", "co", "inventario_inicial", 30),
             ("2026-02-01", "bb", "importacion", 5), ("2026-03-10", "bb", "venta", 2), ("2026-05-10", "bb", "venta", 1),
             ("2026-04-01", "cc", "consignacion_salida", 2)]
    for m in ("2025-03", "2025-06", "2025-09", "2025-12", "2026-03", "2026-06"):
        filas.append((f"{m}-10", "aa", "venta", 1))
    for m in ("2025-09", "2025-10", "2025-11"):
        filas.append((f"{m}-10", "co", "venta", 8))
    transito = pd.DataFrame([{"id": "bb", "cantidad": 1}])
    r = calcular(catalogo, _mov(filas), transito, pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31"))
    t = r.titulos.set_index("id")
    assert t["categoria_gestion"].to_dict() == {"aa": "A", "bb": "B", "cc": "C", "dd": "D", "sc": "Sin categoría", "co": "A"}
    assert t.loc["aa", "clase"] == "Recurrente" and t.loc["aa", "politica"] == "Reponer"
    lam = t.loc["aa", "tasa_mensual"]
    p = Parametros()
    esperado = int(poisson.ppf(0.90, demanda.sba(r.series.loc["aa"].to_numpy(dtype=float), 0.15) * (6 + 39 / 30)))
    assert lam > 0 and t.loc["aa", "nivel_objetivo"] == esperado
    assert t.loc["aa", "sugerido"] == esperado              # bodega 2 − 6 ventas = −4: se avisa y cuenta como 0
    assert "Stock negativo" in t.loc["aa", "alertas"]
    # B: vendió 3 desde la importación de febrero y viene 1 en camino → repone 2
    assert t.loc["bb", "politica"] == "Reponer lo vendido" and t.loc["bb", "sugerido"] == 0   # le quedan 2 en bodega
    assert t.loc["cc", "sugerido"] == 0 and t.loc["dd", "sugerido"] == 0
    # Un acontecimiento que vende en tres meses es recurrente y se repone hasta S, como cualquier título
    assert t.loc["co", "clase"] == "Recurrente" and t.loc["co", "politica"] == "Reponer" and t.loc["co", "nivel_objetivo"] > 0
    # Las categorías suman el total de títulos (con «Sin categoría»)
    cats = r.categorias.set_index("categoria")
    assert cats.loc[["A", "B", "C", "D", "Sin categoría"], "titulos"].sum() == cats.loc["Total", "titulos"] == len(catalogo)
    assert "abc" not in r.titulos.columns


def _ventas_mensuales(desde, hasta, cada=3):
    """Una venta de 2 ejemplares cada `cada` meses, entre dos meses (incluidos)."""
    return [(str(m.start_time.date() + pd.Timedelta(days=9)), "x", "venta", 2)
            for i, m in enumerate(pd.period_range(desde, hasta, freq="M")) if i % cada == 0]


def test_con_20_meses_o_menos_el_pronostico_usa_la_misma_serie():
    catalogo = _catalogo([{"id": "x", "titulo": "x", "origen": "España", "precio_lista": 10000}])
    mov = _mov([("2025-04-01", "x", "inventario_inicial", 30)] + _ventas_mensuales("2025-04", "2026-08"))
    fc = pd.Timestamp("2026-08-31")
    r = calcular(catalogo, mov, pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), fc)
    t = r.titulos.set_index("id")
    ventana = demanda.venta_neta_mensual(stock.limpiar(mov), ["x"], fc, HISTORIA_MESES).loc["x"].to_numpy(dtype=float)
    assert t.loc["x", "meses_pronostico"] == HISTORIA_MESES == 20
    assert t.loc["x", "tasa_mensual"] == round(demanda.sba(ventana, 0.15), 3)


def test_con_mas_meses_que_la_ventana_el_pronostico_incorpora_los_meses_anteriores():
    catalogo = _catalogo([{"id": "x", "titulo": "x", "origen": "España", "precio_lista": 10000}])
    # Enero a marzo de 2025: se vendía todos los meses. Desde abril (la ventana de 20 meses al corte): cada 3 meses.
    antes = [(str(m.start_time.date() + pd.Timedelta(days=9)), "x", "venta", 4) for m in pd.period_range("2025-01", "2025-03", freq="M")]
    mov = _mov([("2025-01-01", "x", "inventario_inicial", 200)] + antes + _ventas_mensuales("2025-04", "2026-11"))
    fc = pd.Timestamp("2026-11-30")
    r = calcular(catalogo, mov, pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), fc)
    t = r.titulos.set_index("id")
    limpio = stock.limpiar(mov)
    ventana = demanda.venta_neta_mensual(limpio, ["x"], fc, HISTORIA_MESES).loc["x"].to_numpy(dtype=float)
    completa = demanda.venta_neta_mensual(limpio, ["x"], fc, 23).loc["x"].to_numpy(dtype=float)
    assert t.loc["x", "meses_pronostico"] == 23
    assert t.loc["x", "clase"] == demanda.clasificar(ventana)[0]                 # la clase sigue usando la ventana de 20 meses
    assert t.loc["x", "tasa_mensual"] == round(demanda.sba(completa, 0.15), 3)
    assert t.loc["x", "tasa_mensual"] != round(demanda.sba(ventana, 0.15), 3)    # λ cambia con la historia anterior


def test_la_demanda_se_cuenta_desde_enero_de_2025_aunque_haya_movimientos_anteriores():
    """Si el primer movimiento es de junio de 2024, la tasa SBA parte de enero de 2025: los meses anteriores no cuentan
    como ventas en cero ni como ventas, y los pedidos grandes de 2024 no entran a los tamaños de pedido."""
    assert INICIO_DEMANDA == "2025-01-01"
    catalogo = _catalogo([{"id": "x", "titulo": "x", "origen": "España", "precio_lista": 10000}])
    de_2024 = [(f"2024-{m:02d}-10", "x", "venta", 30) for m in (6, 7, 8, 9, 10, 11, 12)]      # un ritmo muy distinto
    mov = _mov([("2024-06-01", "x", "inventario_inicial", 500)] + de_2024 + _ventas_mensuales("2025-01", "2026-08"))
    fc = pd.Timestamp("2026-08-31")
    r = calcular(catalogo, mov, pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), fc)
    t = r.titulos.set_index("id").loc["x"]
    limpio = stock.limpiar(mov)
    desde_2025 = demanda.venta_neta_mensual(limpio, ["x"], fc, 20).loc["x"].to_numpy(dtype=float)
    desde_2024 = demanda.venta_neta_mensual(limpio, ["x"], fc, 27).loc["x"].to_numpy(dtype=float)
    assert t["meses_pronostico"] == 20
    assert t["tasa_mensual"] == round(demanda.sba(desde_2025, 0.15), 3)
    assert t["tasa_mensual"] != round(demanda.sba(desde_2024, 0.15), 3)
    # Los tamaños de pedido del nivel objetivo son solo los de 2025 en adelante (todos de 2 ejemplares)
    tamanos = [2.0] * int((desde_2025 > 0).sum())
    T, L = Parametros().intervalo_meses("España"), Parametros().plazo_meses("España")
    assert t["nivel_objetivo"] == demanda.nivel_objetivo(demanda.sba(desde_2025, 0.15), T, L, 0.90, tamanos)


def test_solicitud_web_de_un_d_no_lo_repone():
    catalogo = _catalogo([{"id": "d", "titulo": "Quieto", "origen": "España", "precio_lista": 10000}])
    mov = _mov([("2025-01-01", "d", "inventario_inicial", 3, ""),
                ("2026-03-01", "d", "venta_perdida", 1, "Web / WhatsApp")])
    hoja = _ventas([("2026-03-01", "d", 1, "", "Web / WhatsApp", "No había stock", "")])
    vacio = pd.DataFrame(columns=["id", "cantidad"])
    # Recién anotada (sin marcar en «Ventas»): sigue en D, con el aviso de que no se repone
    r = calcular(catalogo, mov, vacio, pd.DataFrame(), Parametros(), pd.Timestamp("2026-04-30"), hoja_ventas=hoja)
    t = r.titulos.set_index("id")
    assert t.loc["d", "categoria_gestion"] == "D" and bool(t.loc["d", "reclasificar"])
    assert "no se repone" in t.loc["d", "alertas"]
    # En el cálculo siguiente la solicitud cuenta como venta neta, pero el título estaba en D: sigue en D
    hoja["descontado"] = "Anotada el 30-04-2026 (no mueve stock)"
    r = calcular(catalogo, mov, vacio, pd.DataFrame(), Parametros(), pd.Timestamp("2026-04-30"), hoja_ventas=hoja,
                 categorias_previas={"d": "D"})
    t = r.titulos.set_index("id")
    assert t.loc["d", "categoria_gestion"] == "D" and t.loc["d", "sugerido"] == 0


def test_solicitud_web_de_un_c_pasa_a_b_en_el_proximo_calculo():
    catalogo = _catalogo([{"id": "c", "titulo": "En consignación", "origen": "España", "precio_lista": 10000}])
    mov = _mov([("2025-01-01", "c", "inventario_inicial", 3, ""),
                ("2025-06-01", "c", "consignacion_salida", 1, ""),
                ("2026-03-01", "c", "venta_perdida", 1, "Web / WhatsApp")])
    hoja = _ventas([("2026-03-01", "c", 1, "", "Web / WhatsApp", "No había stock", "")])
    vacio = pd.DataFrame(columns=["id", "cantidad"])
    r = calcular(catalogo, mov, vacio, pd.DataFrame(), Parametros(), pd.Timestamp("2026-04-30"), hoja_ventas=hoja)
    t = r.titulos.set_index("id")
    assert t.loc["c", "categoria_gestion"] == "C" and "pasa a B en el próximo cálculo" in t.loc["c", "alertas"]
    hoja["descontado"] = "Anotada el 30-04-2026 (no mueve stock)"
    r = calcular(catalogo, mov, vacio, pd.DataFrame(), Parametros(), pd.Timestamp("2026-04-30"), hoja_ventas=hoja,
                 categorias_previas={"c": "C"})
    assert r.titulos.set_index("id").loc["c", "categoria_gestion"] == "B"


def test_d_agotado_avisa_que_decide_la_fundacion():
    catalogo = _catalogo([{"id": "d", "titulo": "Quieto", "origen": "España", "precio_lista": 10000}])
    mov = _mov([("2025-01-01", "d", "inventario_inicial", 1, ""), ("2026-03-01", "d", "venta", 1, "")])
    vacio = pd.DataFrame(columns=["id", "cantidad"])
    r = calcular(catalogo, mov, vacio, pd.DataFrame(), Parametros(), pd.Timestamp("2026-04-30"), categorias_previas={"d": "D"})
    t = r.titulos.set_index("id")
    assert t.loc["d", "categoria_gestion"] == "D" and t.loc["d", "sugerido"] == 0
    assert "decide en Sveltia si sigue en el catálogo" in t.loc["d", "alertas"]


def test_conteo_ciclico_por_categoria():
    t = pd.DataFrame({"id": [f"a{i}" for i in range(8)] + ["b0", "c0", "d0"],
                      "titulo": ["x"] * 11, "bodega": [1] * 11,
                      "categoria_gestion": ["A"] * 8 + ["B", "C", "D"]})
    c = conteo_ciclico(t, Parametros(), pd.Timestamp("2026-10-07"))
    frec = {h["categoria"]: h for h in c["frecuencias"]}
    assert frec["A"]["titulos"] == 8 and frec["A"]["conteos_por_anio"] == 12 and frec["D"]["conteos_por_anio"] == 1
    # A se cuenta cada 4 semanas: 8 títulos → 2 por semana
    assert sum(1 for x in c["contar"] if x["categoria"] == "A") == 2
    # Repartido en el año, cada título A se cuenta 13 veces (≈ mensual)
    veces = {}
    for semana in range(1, 53):
        fecha = pd.Timestamp.fromisocalendar(2026, semana, 3)
        for x in conteo_ciclico(t, Parametros(), fecha)["contar"]:
            veces[x["id"]] = veces.get(x["id"], 0) + 1
    assert veces["a0"] == 13 and veces["d0"] == 1


# ---------- Lectura de fechas ----------
def test_fechas_iso_chilenas_y_numero_de_serie_de_sheets():
    from inventario.fuentes import _fechas
    r = _fechas(pd.Series(["2026-08-21", "21-08-2026", "03/04/2026", 46255, "46255", ""]))
    assert list(r[:5]) == [pd.Timestamp("2026-08-21"), pd.Timestamp("2026-08-21"), pd.Timestamp("2026-04-03"),
                           pd.Timestamp("2026-08-21"), pd.Timestamp("2026-08-21")]
    assert pd.isna(r.iloc[5])


# ---------- Lenguaje simple ----------
def test_ritmo_y_motivos():
    from inventario import lenguaje
    assert lenguaje.ritmo(3.2) == "≈3 al mes"
    assert lenguaje.ritmo(0.5) == "≈1 cada 2 meses"
    assert lenguaje.ritmo(0.05) == "menos de 1 al año"
    assert lenguaje.ritmo(0) == "Sin tasa"
    assert lenguaje.motivo_simple("Bajo el nivel objetivo S. Conviene desde Argentina: US$ 5,10 FOB contra US$ 7,40 desde España") == \
        "Se vende y queda poco. Conviene desde Argentina: US$ 5,10 FOB contra US$ 7,40 desde España"
    assert lenguaje.motivo_simple("Reponer lo vendido desde el embarque anterior") == "Reponer lo vendido"


def test_movimientos_con_nombres_legibles():
    from inventario.fuentes import _normalizar
    df = pd.DataFrame({"Fecha": ["21-08-2026", 46255], "Código": ["CN-0016 · CARTAS CRISTOLOGICAS", "CN-0016"],
                       "Tipo": ["Venta (factura)", "Pedido hecho (viene en camino)"], "Cantidad": ["2", 3],
                       "Documento": ["", ""], "Cliente": ["", ""]})
    m = _normalizar("Movimientos", df)
    assert list(m["id"]) == ["CN-0016", "CN-0016"]
    assert list(m["tipo"]) == ["venta", "pedido_en_camino"]
    assert list(m["cantidad"]) == [2, 3]


def test_pedido_en_camino_suma_a_transito_hasta_que_llega():
    mov = _mov([
        ("2026-01-01", "x", "inventario_inicial", 1),
        ("2026-02-01", "x", "pedido_en_camino", 5),
        ("2026-02-10", "x", "importacion", 3),
    ])
    ex = stock.existencias(mov, pd.DataFrame(columns=["id", "cantidad"]), pd.Timestamp("2026-03-01")).set_index("id")
    assert ex.loc["x", "bodega"] == 4
    assert ex.loc["x", "transito"] == 2


# ---------- Pestaña Inventario: deducir movimientos de los cambios ----------
from inventario.planilla import derivar, detectar_cambios  # noqa: E402


def _d(b, c, t=0):
    return {"bodega": b, "consignacion": c, "en_camino": t}


@pytest.mark.parametrize("antes,despues,esperado", [
    (_d(10, 0), _d(8, 0), [("venta", 2)]),
    (_d(10, 0), _d(7, 3), [("consignacion_salida", 3)]),
    (_d(7, 3), _d(9, 1), [("consignacion_devolucion", 2)]),
    (_d(7, 3), _d(7, 1), [("consignacion_liquidada", 2)]),
    (_d(7, 3), _d(8, 0), [("consignacion_devolucion", 1), ("consignacion_liquidada", 2)]),
    (_d(2, 0), _d(12, 0), [("importacion", 10)]),
    (_d(5, 0), _d(5, 0, 4), []),                       # solo cambia «en camino»: no es demanda
    (_d(10, 0), _d(6, 2), [("consignacion_salida", 2), ("venta", 2)]),
])
def test_derivar(antes, despues, esperado):
    assert derivar(antes, despues) == esperado


def test_detectar_cambios_solo_registra_lo_que_cambio():
    hoy = pd.Timestamp("2026-10-01")
    inv = pd.DataFrame([{"id": "a", "bodega": 3, "consignacion": 0, "en_camino": 0},
                        {"id": "b", "bodega": 5, "consignacion": 1, "en_camino": 0},
                        {"id": "c", "bodega": 2, "consignacion": 0, "en_camino": 0}])
    hist = pd.DataFrame([{"fecha": pd.Timestamp("2026-09-01"), "id": "a", "bodega": 3, "consignacion": 0, "en_camino": 0},
                         {"fecha": pd.Timestamp("2026-09-01"), "id": "b", "bodega": 6, "consignacion": 1, "en_camino": 0}])
    fotos, movs = detectar_cambios(inv, hist, pd.DataFrame(columns=["id", "bodega", "consignacion", "transito"]), hoy)
    assert set(fotos["id"]) == {"b", "c"}                      # «a» no cambió
    assert movs[movs["id"] == "b"][["tipo", "cantidad"]].values.tolist() == [["venta", 1]]
    assert movs[movs["id"] == "c"]["tipo"].tolist() == ["inventario_inicial"]  # libro nuevo: conteo


# ---------- Pedido por embarque y dónde comprar ----------
def _titulo(id_, origen, sugerido, precio, compra_en="", categoria="A", tasa=0.0, unidades=0):
    return {"id": id_, "isbn": "", "titulo": id_, "origen": origen, "compra_en": compra_en, "precio_lista": precio,
            "sugerido": sugerido, "politica": "Reponer" if categoria == "A" else "Reponer lo vendido",
            "categoria_gestion": categoria, "tasa_mensual": tasa, "unidades_ventana": unidades}


COSTOS = pd.DataFrame([
    {"origen": "España", "edicion": "", "fob_sobre_precio_neto": 0.45, "tipo_cambio": 1000},
    {"origen": "Argentina", "edicion": "Argentina", "fob_sobre_precio_neto": 0.40, "tipo_cambio": 1000},
    {"origen": "Argentina", "edicion": "España", "fob_sobre_precio_neto": 0.30, "tipo_cambio": 1000},  # español vía Argentina, más barato
])


def test_libro_en_ambas_va_al_mas_barato_si_la_combinacion_cubre_todo():
    from inventario import pedido
    t = pd.DataFrame([
        _titulo("esp", "España", 10, 119000),              # solo España
        _titulo("arg", "Argentina", 20, 119000),           # solo Argentina
        _titulo("x", "España", 5, 119000, "España o Argentina"),  # en España 45 c/u, vía Argentina 30 c/u
    ])
    lineas, resumen = pedido.sugerir(t, COSTOS, Parametros(), pd.Timestamp("2026-10-01"))
    combos = resumen.attrs["combinaciones"]
    assert [c["nombre"] for c in combos] == ["Dividir: desde España y desde Argentina (2 envíos)"]   # la única que cubre todo
    assert lineas.set_index("id").loc["x", "origen"] == "Argentina"
    assert resumen.attrs["ahorro_usd"] == pytest.approx(5 * 15, abs=0.1)
    assert "castigo_usd" not in combos[0]


def test_el_costo_fijo_puede_juntar_todo_en_un_solo_pais():
    from inventario import pedido
    t = pd.DataFrame([_titulo("esp", "España", 16, 119000), _titulo("x", "España", 5, 119000, "España o Argentina")])
    p = Parametros()
    _, sin_envio = pedido.sugerir(t, COSTOS, p, pd.Timestamp("2026-10-01"))
    assert next(c for c in sin_envio.attrs["combinaciones"] if c["elegida"])["envia"] == ["España", "Argentina"]
    _, con_envio = pedido.sugerir(t, COSTOS, p, pd.Timestamp("2026-10-01"), envios={"España": 100, "Argentina": 100})
    combos = con_envio.attrs["combinaciones"]
    elegida = next(c for c in combos if c["elegida"])
    assert elegida["envia"] == ["España"]
    for c in combos:   # el total es siempre libros + envíos + impuestos: la planilla lo recalcula con fórmulas
        assert c["total_usd"] == pytest.approx(c["libros_usd"] + c["envio_usd"] + c["impuestos_usd"], abs=0.02)


def test_el_pedido_chico_se_pide_y_la_tarjeta_da_fecha_libros_y_fob():
    from inventario import pedido, lenguaje
    t = pd.DataFrame([_titulo("arg", "Argentina", 2, 119000)])                   # 80 US$ FOB
    lineas, resumen = pedido.sugerir(t, COSTOS, Parametros(), pd.Timestamp("2026-10-01"))
    arg = next(o for o in resumen.to_dict("records") if o["origen"] == "Argentina")
    assert arg["estado"] == "Pedir en el embarque" and list(lineas["id"]) == ["arg"]
    assert not any(k.startswith(("minimo", "falta")) for k in arg)
    tarjeta = lenguaje.estado_pedido(arg)
    assert tarjeta["titulo"].startswith("Embarque desde Argentina: próximo pedido el ")
    assert tarjeta["detalle"] == ("2 libros por pedir, unos US$ 80 FOB. Peso estimado: 0,3 kg. Envío: unos US$ 20 (estimado por peso). "
                                  "Impuestos: unos US$ 24. Total aproximado: US$ 124.")
    vacia = lenguaje.estado_pedido(arg | {"unidades": 0, "total_usd": 0})
    assert vacia["tono"] == "nada" and "no hay libros que pedir" in vacia["detalle"]


def test_la_hoja_de_pedido_no_compara_contra_ningun_monto():
    from inventario import pedido, lenguaje
    t = pd.DataFrame([_titulo("arg", "Argentina", 2, 119000)])
    lineas, resumen = pedido.sugerir(t, COSTOS, Parametros(), pd.Timestamp("2026-10-01"), {"España": 100, "Argentina": 100})
    h = lenguaje.hoja_pedido(lineas, resumen.attrs["combinaciones"], resumen.attrs["envios"], pd.Timestamp("2026-10-01"), por_origen=resumen)
    assert ["Origen", "Próximo pedido", "Libros por pedir", "Peso estimado (kg)", "Envío (US$)", "De dónde sale", "US$ FOB", "€ FOB (España)",
            "Impuestos (US$)", "Total aprox. (US$)"] in h["filas"]
    assert ["CONVIENE"] == [f[0] for f in h["filas"] if f and f[0] == "CONVIENE"]        # el comparador sigue
    # «Libros por pedir» lleva formato de número: la celda pudo tener antes una fecha y la planilla conserva ese formato
    fila = next(i for i, f in enumerate(h["filas"]) if f and f[0] == "Argentina" and len(f) == 10)
    assert h["filas"][fila][2] == 2 and any(r0 <= fila < r1 and c0 <= 2 < c1 and "yy" not in pat for r0, r1, c0, c1, pat in h["formatos"][2:])


def test_proximo_embarque_es_la_ultima_importacion_mas_t():
    from inventario import pedido
    catalogo = _catalogo([{"id": "a", "titulo": "a", "origen": "Argentina", "precio_lista": 1}])
    mov = _mov([("2026-01-15", "a", "importacion", 3)])
    from inventario.config import Origen
    p = Parametros(origenes=[Origen("España", 6, 39), Origen("Argentina", 12, 5.5)])
    e = pedido.proximos_embarques(mov, catalogo, p, pd.Timestamp("2026-10-01"))
    ultima, proximo = e["Argentina"]
    assert ultima == pd.Timestamp("2026-01-15") and proximo.year == 2027 and proximo.month == 1
    assert e["España"][0] is None and e["España"][1] == pd.Timestamp("2026-10-01")  # sin importaciones: vencido


def test_argentina_embarca_en_febrero_mayo_agosto_y_noviembre():
    from inventario import pedido
    catalogo = _catalogo([{"id": "a", "titulo": "a", "origen": "Argentina", "precio_lista": 1}])
    casos = (  # última llegada, fecha de cálculo, próximo pedido
        ("2026-03-03", "2026-10-15", "2026-11-01"),    # no es la última llegada más T
        ("2026-03-03", "2026-11-01", "2026-11-01"),    # noviembre en curso y todavía no llega: toca ahora
        ("2026-11-10", "2026-11-15", "2027-02-01"),    # el de noviembre ya llegó
        ("2027-05-20", "2027-06-01", "2027-08-01"),    # agosto: el que viaja con los calendarios
        ("2027-08-10", "2027-08-15", "2027-11-01"),
    )
    for llegada, corte, esperado in casos:
        mov = _mov([(llegada, "a", "importacion", 3)])
        proximo = pedido.proximos_embarques(mov, catalogo, Parametros(), pd.Timestamp(corte))["Argentina"][1]
        assert proximo == pd.Timestamp(esperado), (llegada, corte)
        assert proximo.month in (2, 5, 8, 11) and proximo.day == 1
    # Sin ninguna importación registrada también cae en uno de esos meses
    assert pedido.proximos_embarques(_mov([]), catalogo, Parametros(), pd.Timestamp("2026-09-15"))["Argentina"][1] == pd.Timestamp("2026-11-01")


def test_espana_pide_cada_6_meses_desde_la_ultima_llegada():
    from inventario import pedido
    catalogo = _catalogo([{"id": "e", "titulo": "e", "origen": "España", "precio_lista": 1}])
    e = pedido.proximos_embarques(_mov([("2026-06-01", "e", "importacion", 3)]), catalogo, Parametros(), pd.Timestamp("2026-11-01"))
    assert e["España"][0] == pd.Timestamp("2026-06-01") and e["España"][1] == pd.Timestamp("2026-12-01")


def test_t_y_l_de_la_politica_vigente_con_observado_como_comparacion():
    from inventario import importaciones
    p = cargar_parametros()
    assert (p.intervalo_meses("España"), p.intervalo_meses("Argentina")) == (6, 3)
    assert p.origen("España").plazo_dias == 39 and p.origen("Argentina").plazo_dias == 5.5
    assert p.origen("Argentina").meses_embarque == [2, 5, 8, 11] and p.nivel_servicio == 0.90 and p.alfa_suavizado == 0.15
    tres = importaciones.efectivos(_embarques("Argentina", ["2026-01-10", "2026-04-10", "2026-07-10"]), p)["Argentina"]
    assert tres["texto_T"] == "Política: cada 3 meses (febrero, mayo, agosto y noviembre). Observado: cada 3 meses (3 embarques)"


def test_los_calendarios_se_piden_a_argentina():
    """El pedido anual de calendarios viaja con el embarque de agosto desde Argentina."""
    from inventario.fuentes import catalogo_desde_sitio
    cat = catalogo_desde_sitio(Path(__file__).resolve().parent.parent / "src" / "libros")
    estacionales = cat[cat["clase_manual"] == "Estacional"]
    assert len(estacionales) and set(estacionales["origen"]) == {"Argentina"}


def test_costo_de_envio_se_lee_con_el_encabezado_desde_origen():
    from inventario.fuentes import FuenteSheets

    class Hoja:
        def get_all_values(self, **k):
            return [["x"], ["", "Desde España", "Desde Argentina"], ["Costo de cada envío (US$)", 180, 120]]

    f = FuenteSheets.__new__(FuenteSheets)
    f.hoja = lambda nombre: Hoja()
    assert dict(zip(*(lambda e: (e["origen"], e["costo_usd"]))(f._leer_envios()))) == {"España": 180, "Argentina": 120}


def test_los_libros_vienen_desde_el_origen_no_van_hacia_el():
    """Son importaciones: «Embarque desde España», nunca «Embarque a España». Busca en el código, el panel, los textos y Sveltia."""
    from inventario.pedido import nombre_combinacion
    assert nombre_combinacion(["España"]) == "Todo desde España"
    assert nombre_combinacion(["España", "Argentina"]) == "Dividir: desde España y desde Argentina (2 envíos)"
    raiz = Path(__file__).resolve().parent.parent
    mal = re.compile(r"(embarques?|env[ií]os?|pedidos?|todo) a (españa|argentina|las editoriales|\{)|llega a (españa|argentina)"
                     r"|conviene (españa|argentina|\{o\})|en \{otra\} sale", re.I)
    malos = []
    for carpeta in ("inventario", "panel", "docs", "admin", "src/_includes", "src/paginas", "src/_data"):
        for f in (raiz / carpeta).rglob("*"):
            if f.is_file() and f.suffix in (".py", ".js", ".html", ".md", ".yml", ".njk", ".json") and f.name not in ("sveltia-cms.js", "datos.json"):
                malos += [f"{f.name}:{n}" for n, l in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1) if mal.search(l)]
    assert not malos, malos


# ---------- Costo de envío: cotización anotada o estimado por peso ----------
COSTOS_EUR = COSTOS.assign(tipo_cambio_eur=1100, costo_sobre_precio_neto=0.9)


def test_la_tarifa_argentina_entrega_lo_mismo_que_el_excel():
    """«Tarifas CAL - 2026 proposal aprobada global.xlsx», hoja AR TDExport, bloque Paquetes, Zona 1."""
    from inventario.pedido import tarifa_envio
    envio = cargar_parametros().origen("Argentina").envio
    assert envio["moneda"] == "USD" and len(envio["tarifa"]) == 600
    for kg, excel in ((5, 29.81), (10, 45.51), (30, 79.11), (50, 115.39), (0.5, 15.76), (300, 615.34)):
        assert tarifa_envio(envio, kg) == excel
    assert tarifa_envio(envio, 5.01) == 31.30           # se redondea hacia arriba al siguiente 0,5 kg
    assert tarifa_envio(envio, 0.1) == 15.76
    assert tarifa_envio(envio, 301) == 615.34 + 2 * 1.0  # sobre la tabla, el incremento de la hoja
    assert tarifa_envio(envio, 0) == 0


def test_la_tarifa_espanola_es_fijo_mas_kilos_en_euros():
    from inventario.pedido import tarifa_envio
    envio = cargar_parametros().origen("España").envio
    assert envio["moneda"] == "EUR" and tarifa_envio(envio, 10) == pytest.approx(55.6 + 79.6)


def test_el_flete_no_se_suma_dos_veces():
    """«Libros» es el valor FOB, aunque «Configuración» tenga un costo en bodega que ya trae el flete histórico."""
    from inventario import pedido
    t = pd.DataFrame([_titulo("esp", "España", 10, 119000), _titulo("arg", "Argentina", 10, 119000)])
    lineas, r = pedido.sugerir(t, COSTOS_EUR, Parametros(), pd.Timestamp("2026-10-01"))
    c = r.attrs["combinaciones"][0]
    fob = 10 * 100 * 0.45 + 10 * 100 * 0.40                     # neto de US$ 100 por el factor FOB, no por 0,9
    assert c["libros_usd"] == pytest.approx(fob)
    assert lineas["subtotal_usd"].sum() == pytest.approx(fob)
    assert c["total_usd"] == pytest.approx(fob + c["envio_usd"] + c["impuestos_usd"], abs=0.02)


def test_sin_cotizacion_el_envio_se_estima_por_peso():
    from inventario import pedido
    t = pd.DataFrame([_titulo("esp", "España", 10, 119000), _titulo("arg", "Argentina", 34, 119000)])
    for envios in (None, {}, {"España": 0, "Argentina": ""}):
        _, r = pedido.sugerir(t, COSTOS_EUR, Parametros(), pd.Timestamp("2026-10-01"), envios)
        assert r.attrs["envios_pesos"] == {"España": 4.3, "Argentina": 5.0}          # 10 × 0,43 y 34 × 0,148 = 5,03
        assert r.attrs["envios_tarifas"]["Argentina"] == 31.30                        # 5,03 kg → tramo de 5,5 kg
        assert r.attrs["envios"]["Argentina"] == pytest.approx(31.30 * 1.3, abs=0.01) # la tarifa más sus adicionales
        assert r.attrs["envios"]["España"] == pytest.approx((55.6 + 7.96 * 4.3) * 1100 / 1000, abs=0.01)
        assert r.attrs["envios_fuente"] == {"España": "estimado por peso", "Argentina": "estimado por peso"}
        assert r.attrs["combinaciones"][0]["envio_usd"] == pytest.approx(r.attrs["envios"]["España"] + 31.30 * 1.3, abs=0.02)


def test_impuestos_desde_argentina_salen_del_flete_de_aduana_no_del_facturado():
    from inventario.pedido import impuestos_envio
    aduana = {"iva": 0.19, "seguro": 0.02, "arancel": 0, "tasas": 0, "flete_fijo": 40, "flete_por_kg": 5}
    i = impuestos_envio(aduana, 10, 100, envio_usd=25)        # CIF = 100 + (40 + 5 × 10) + 2
    assert i == {"arancel": 0.0, "iva": pytest.approx(36.48), "tasas": 0.0, "total": pytest.approx(36.48)}


def test_impuestos_desde_espana_salen_del_envio_con_arancel_y_tasas():
    from inventario.pedido import impuestos_envio
    aduana = {"iva": 0.19, "seguro": 0.02, "arancel": 0.06, "tasas": 0.01}
    i = impuestos_envio(aduana, 10, 100, envio_usd=50)        # CIF = 152; arancel 6 %; IVA sobre CIF + arancel
    assert i["arancel"] == pytest.approx(9.12) and i["iva"] == pytest.approx(30.61, abs=0.01) and i["tasas"] == pytest.approx(1.52)
    assert i["total"] == pytest.approx(41.25, abs=0.01)


def test_los_impuestos_no_cambian_con_la_cotizacion_y_entran_al_total():
    from inventario import pedido
    t = pd.DataFrame([_titulo("esp", "España", 10, 119000)])
    _, sin = pedido.sugerir(t, COSTOS_EUR, Parametros(), pd.Timestamp("2026-10-01"))
    _, con = pedido.sugerir(t, COSTOS_EUR, Parametros(), pd.Timestamp("2026-10-01"), {"España": 999})
    a, b = sin.attrs["combinaciones"][0], con.attrs["combinaciones"][0]
    assert a["impuestos_usd"] > 0 and a["impuestos_usd"] == b["impuestos_usd"]
    assert b["total_usd"] == pytest.approx(b["libros_usd"] + 999 + b["impuestos_usd"], abs=0.02)
    fila = con.set_index("origen").loc["España"]
    assert fila["total_aprox_usd"] == pytest.approx(fila["total_usd"] + 999 + fila["impuestos_usd"], abs=0.02)


def test_la_cotizacion_anotada_reemplaza_al_estimado():
    from inventario import pedido
    t = pd.DataFrame([_titulo("esp", "España", 10, 119000), _titulo("arg", "Argentina", 10, 119000)])
    _, r = pedido.sugerir(t, COSTOS_EUR, Parametros(), pd.Timestamp("2026-10-01"), {"España": 100, "Argentina": 0})
    assert r.attrs["envios"]["España"] == 100
    assert r.attrs["envios"]["Argentina"] == pytest.approx(tarifa_arg(1.48) * 1.3, abs=0.01)
    assert r.attrs["envios_fuente"] == {"España": "cotización anotada", "Argentina": "estimado por peso"}
    fila = r.set_index("origen").loc["España"]
    assert fila["envio_usd"] == 100 and fila["envio_fuente"] == "cotización anotada"


def tarifa_arg(kg):
    from inventario.pedido import tarifa_envio
    return tarifa_envio(cargar_parametros().origen("Argentina").envio, kg)


def test_el_peso_de_la_ficha_manda_sobre_el_promedio():
    from inventario import pedido
    t = pd.DataFrame([_titulo("a", "Argentina", 10, 119000) | {"peso_kg": 1.0}, _titulo("b", "Argentina", 10, 119000)])
    _, r = pedido.sugerir(t, COSTOS_EUR, Parametros(), pd.Timestamp("2026-10-01"))
    assert r.attrs["envios_pesos"]["Argentina"] == pytest.approx(10 * 1.0 + 10 * 0.148, abs=0.05)


def test_el_catalogo_lee_el_peso(tmp_path):
    from inventario.fuentes import catalogo_desde_sitio
    (tmp_path / "a.md").write_text("---\nid_catalogo: X\nisbn: '1'\ntitulo: A\npeso_kg: 0.75\n---\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("---\nid_catalogo: Y\nisbn: '2'\ntitulo: B\n---\n", encoding="utf-8")
    c = catalogo_desde_sitio(tmp_path).set_index("id")
    assert c.loc["X", "peso_kg"] == 0.75 and pd.isna(c.loc["Y", "peso_kg"])


def test_avisa_si_el_envio_estimado_supera_50_kg_o_3000_fob():
    from inventario import pedido, lenguaje
    pesado = pd.DataFrame([_titulo("a", "Argentina", 400, 11900)])                # 59 kg, FOB bajo
    caro = pd.DataFrame([_titulo("a", "Argentina", 10, 11900000)])                # poco peso, FOB alto
    normal = pd.DataFrame([_titulo("a", "Argentina", 10, 119000)])
    aviso = lambda t, e=None: pedido.sugerir(t, COSTOS, Parametros(), pd.Timestamp("2026-10-01"), e)[1].set_index("origen").loc["Argentina", "aviso_envio"]
    assert "supera 50 kg o US$ 3.000 FOB" in aviso(pesado) and "supera" in aviso(caro) and aviso(normal) == ""
    assert aviso(pesado, {"Argentina": 500}) == ""                                # con cotización ya no es un estimado
    _, r = pedido.sugerir(pesado, COSTOS, Parametros(), pd.Timestamp("2026-10-01"))
    assert "supera 50 kg" in lenguaje.estado_pedido(r.set_index("origen", drop=False).loc["Argentina"].to_dict())["detalle"]


# ---------- B: lo vendido desde el embarque anterior del origen ----------
def _sin_transito():
    return pd.DataFrame(columns=["id", "cantidad"])


def test_b_cuenta_desde_la_ultima_llegada_del_origen_no_desde_el_inicio():
    catalogo = _catalogo([{"id": "b1", "titulo": "b1", "origen": "España", "precio_lista": 1000},
                          {"id": "b2", "titulo": "b2", "origen": "España", "precio_lista": 1000},
                          {"id": "otro", "titulo": "otro", "origen": "España", "precio_lista": 1000},
                          {"id": "arg", "titulo": "arg", "origen": "Argentina", "precio_lista": 1000}])
    mov = _mov([("2024-12-01", "b1", "inventario_inicial", 9), ("2024-12-01", "b2", "inventario_inicial", 2),
                ("2024-12-01", "arg", "inventario_inicial", 3),
                ("2025-03-10", "b1", "venta", 4),                     # antes de la última llegada de España: ya se repuso
                ("2026-07-10", "b2", "venta", 2),                     # después
                ("2026-06-01", "otro", "importacion", 5),             # la última llegada de España es de OTRO título
                ("2026-03-10", "arg", "venta", 3)])                   # Argentina no tiene llegadas: desde el inicio de la ventana
    t = calcular(catalogo, mov, _sin_transito(), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31")).titulos.set_index("id")
    assert t.loc["b1", "politica"] == "Reponer lo vendido" and t.loc["b1", "sugerido"] == 0
    assert t.loc["b2", "sugerido"] == 2
    assert t.loc["arg", "sugerido"] == 3


def test_corregir_inventario_no_cuenta_como_llegada():
    catalogo = _catalogo([{"id": "b", "titulo": "b", "origen": "España", "precio_lista": 1000},
                          {"id": "otro", "titulo": "otro", "origen": "España", "precio_lista": 1000}])
    mov = _mov([("2024-12-01", "b", "inventario_inicial", 9), ("2026-06-01", "otro", "importacion", 5),
                ("2026-07-10", "b", "venta", 2)])
    corregido = pd.concat([mov, _mov([("2026-08-20", "b", "importacion", 3)]).assign(documento="Cambio en Inventario")], ignore_index=True)
    t = calcular(catalogo, corregido, _sin_transito(), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31")).titulos.set_index("id")
    assert t.loc["b", "vendido_desde_importacion"] == 2   # el conteo del 20-08 no es un embarque: lo vendido el 10-07 sigue contando
    from inventario import pedido
    solo_cambio = _mov([("2026-08-20", "b", "importacion", 3)]).assign(documento="Cambio en Inventario")
    assert pedido.proximos_embarques(solo_cambio, catalogo, Parametros(), pd.Timestamp("2026-08-31"))["España"][0] is None


def test_b_usa_la_llegada_del_propio_titulo_si_es_mas_reciente():
    catalogo = _catalogo([{"id": "x", "titulo": "x", "origen": "España", "precio_lista": 1000, "compra_en": "Argentina"},
                          {"id": "e", "titulo": "e", "origen": "España", "precio_lista": 1000}])
    mov = _mov([("2024-12-01", "x", "inventario_inicial", 9), ("2026-01-10", "e", "importacion", 5),
                ("2026-02-10", "x", "venta", 2), ("2026-05-10", "x", "importacion", 4), ("2026-07-10", "x", "venta", 1)])
    t = calcular(catalogo, mov, _sin_transito(), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31")).titulos.set_index("id")
    assert t.loc["x", "vendido_desde_importacion"] == 1


# ---------- Temporada: una ficha nueva cada año ----------
def _calendarios(reemplaza="CN-0299", con_anterior=True):
    filas = [{"id": "CN-0900", "titulo": "ANGELES 2027", "origen": "Argentina", "precio_lista": 1000, "clase_manual": "Estacional",
              "reemplaza": reemplaza}]
    if con_anterior:
        filas.append({"id": "CN-0299", "titulo": "ANGELES 2026", "origen": "Argentina", "precio_lista": 1000,
                      "clase_manual": "Estacional", "reemplaza": ""})
    return _catalogo(filas)


VENTA_CALENDARIO = [("2026-01-05", "CN-0299", "venta", 40), ("2026-03-05", "CN-0299", "venta", 10)]


def test_ficha_nueva_de_temporada_usa_la_venta_de_la_que_reemplaza():
    r = calcular(_calendarios(), _mov(VENTA_CALENDARIO), _sin_transito(), pd.DataFrame(), Parametros(), pd.Timestamp("2026-07-15"))
    t = r.titulos.set_index("id")
    assert t.loc["CN-0900", "temporada_unidades"] == 50 and t.loc["CN-0900", "sugerido"] == 50
    assert "50 vendidos la última temporada, con CN-0299" in t.loc["CN-0900", "alertas"]
    # La ficha anterior deja de pedirse: el pedido no se duplica
    assert t.loc["CN-0299", "sugerido"] == 0 and "reemplazada por CN-0900" in t.loc["CN-0299", "alertas"]
    assert list(r.pedido["id"]) == ["CN-0900"]


def test_el_reemplazo_sirve_aunque_la_ficha_anterior_ya_no_este_en_el_catalogo():
    t = calcular(_calendarios(con_anterior=False), _mov(VENTA_CALENDARIO), _sin_transito(), pd.DataFrame(), Parametros(),
                 pd.Timestamp("2026-07-15")).titulos.set_index("id")
    assert t.loc["CN-0900", "sugerido"] == 50


def test_ficha_de_temporada_sin_historia_ni_reemplazo_lo_avisa():
    from inventario import lenguaje
    r = calcular(_calendarios(reemplaza="", con_anterior=False), _mov([("2026-01-05", "z", "venta", 1)]), _sin_transito(),
                 pd.DataFrame(), Parametros(), pd.Timestamp("2026-07-15"))
    t = r.titulos.set_index("id").loc["CN-0900"]
    assert "Temporada sin historia" in t["alertas"] and t["sugerido"] == 0 and bool(t["temporada_sin_historia"])
    s = lenguaje.esta_semana(r.titulos, r.pedido_resumen, r.pedido, r.fecha_corte, [])
    assert s["temporada"][0]["sin_historia"] is True


def test_reemplazo_con_un_codigo_sin_ventas_lo_avisa():
    t = calcular(_calendarios(reemplaza="CN-7777", con_anterior=False), _mov(VENTA_CALENDARIO), _sin_transito(), pd.DataFrame(),
                 Parametros(), pd.Timestamp("2026-07-15")).titulos.set_index("id").loc["CN-0900"]
    assert "CN-7777" in t["alertas"] and "Revisa el código" in t["alertas"] and t["sugerido"] == 0


def test_el_catalogo_lee_el_campo_reemplaza(tmp_path):
    from inventario.fuentes import catalogo_desde_sitio
    (tmp_path / "a.md").write_text("---\nid_catalogo: CN-0900\nisbn: '1'\ntitulo: A\ninventario_reemplaza: 'cn-0299 · ANGELES 2026'\n---\n", encoding="utf-8")
    assert catalogo_desde_sitio(tmp_path).iloc[0]["reemplaza"] == "CN-0299"


# ---------- Ventas históricas en la pestaña «Ventas» ----------
def test_las_filas_fuera_del_calculo_no_generan_movimientos():
    from inventario import ventas
    v = _ventas([("2025-03-01", "a", 2, "", "Librería", "Vendido", ventas.HISTORICO),
                 ("2023-03-01", "a", 90, "", "Librería", "Vendido", ventas.ANTERIOR),
                 ("2023-04-01", "a", 5, "", "Librería", "Vendido", ventas.SIN_FICHA)])
    m = ventas.a_movimientos(v)
    assert list(m["cantidad"]) == [2] and list(m["tipo"]) == ["venta"]
    assert list(ventas.a_movimientos(v, solo_descontadas=True)["cantidad"]) == [2]
    v = v[v["descontado"] == ""]
    assert ventas.validas(v).empty                               # ninguna queda pendiente: no se descuenta del stock


def test_una_fila_sin_ficha_no_es_un_error_de_la_hoja():
    from inventario import ventas
    v = _ventas([("2023-04-01", "", 5, "", "Librería", "Vendido", ventas.SIN_FICHA)])
    assert ventas.errores(v, {"a"}) == []
    assert ventas.errores(v.assign(descontado=""), {"a"})         # sin la marca, sí falta el libro


def test_la_revision_no_reclama_por_las_filas_historicas():
    from inventario import revision, ventas
    v = pd.DataFrame({"fecha": pd.to_datetime(["2025-03-01", "2025-03-01", "2023-01-01"]), "documento": ["F 1", "F 1", "F 2"],
                      "id": ["a", "a", ""], "cantidad": [1, 1, 4], "descuento": ["", "", ""],
                      "descontado": [ventas.HISTORICO, ventas.HISTORICO, ventas.SIN_FICHA], "fila_planilla": [2, 3, 4]})
    assert revision.ventas(v, {"a"}, pd.Timestamp("2026-11-01")) == []


def test_total_cobrado_usa_el_neto_facturado_si_lo_hay():
    from inventario.__main__ import hoja_ventas
    cab = hoja_ventas(";")[0]
    assert cab[12] == "Neto facturado $" and 'IF(M2:M<>"";ROUND(M2:M*119/100*' in cab[10]
    assert not re.search(r"\d\.\d", cab[10])                       # en una planilla en español, 1.19 es un error de fórmula


# ---------- Sin mínimo de embarque en ninguna parte del repositorio ----------
def test_no_queda_referencia_al_monto_minimo_de_embarque():
    """Busca «700» y «mínimo» en todo lo que escribe el proyecto. Solo se aceptan usos que no tienen que ver con embarques."""
    raiz = Path(__file__).resolve().parent.parent
    permitidos_700 = re.compile(r'font-weight:\s*700|width="700"|700px')
    permitidos_minimo = re.compile(
        r"mínimo arrepentimiento|menor arrepentimiento|m[ií]nimo de 2[01] meses|m[ií]nimo 2[01] meses|mínimo la ventana|Datos mínimos|Stock mínimo|"
        r"MINIMO_EMBARQUES|ACELERACION_MINIMO|minimo_meses|\bminimo\b.*(float|unidades|recientes)|ultimos >= minimo|`minimo` unidades|min-",
        re.I)
    fuera = {"node_modules", "_site", ".git", ".venv", "salida", "__pycache__", "libros", "datos_ejemplo", "portadas", ".claude"}
    malos = []
    for f in raiz.rglob("*"):
        if (not f.is_file() or fuera & set(f.relative_to(raiz).parts) or f.name in ("package-lock.json", "sveltia-cms.js", "indice_ciudadnueva.json", "datos.json")
                or f.suffix not in (".py", ".yml", ".yaml", ".md", ".js", ".mjs", ".html", ".css", ".njk", ".json", ".txt") or f.name == "test_modelo.py"):
            continue
        for n, linea in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if re.search(r"(?<![\d.,#-])700(?![\d.,])", linea) and not permitidos_700.search(linea):
                malos.append(f"{f.name}:{n}: {linea.strip()[:90]}")
            if re.search(r"m[ií]nimo|minimum", linea, re.I) and not permitidos_minimo.search(linea):
                malos.append(f"{f.name}:{n}: {linea.strip()[:90]}")
    assert not malos, "\n".join(malos)


# ---------- Pestaña «Ventas» ----------
def _ventas(filas):
    df = pd.DataFrame(filas, columns=["fecha", "id", "cantidad", "descuento", "canal", "estado", "descontado"])
    df["fecha"] = pd.to_datetime(df["fecha"])
    df["documento"] = df["notas"] = ""
    df["fila_planilla"] = range(2, len(df) + 2)
    return df


def test_descuento_acepta_numero_porcentaje_y_fraccion():
    from inventario.ventas import descuento
    assert descuento("10") == descuento("10%") == descuento(0.1) == pytest.approx(0.1)
    assert descuento("") == 0 and descuento(None) == 0


def test_tipos_de_venta_y_canal():
    from inventario import ventas
    v = _ventas([("2026-10-01", "a", 2, "", "Local", "", ""),
                 ("2026-10-01", "a", 1, "", "Consignación (factura)", "Vendido", ""),
                 ("2026-10-01", "a", 3, "", "Web / WhatsApp", "No había stock", ""),
                 ("2026-10-01", "a", 1, "", "Local", "Devolución", ""),
                 ("", "a", 1, "", "", "", "")])                                  # incompleta: se ignora
    m = ventas.a_movimientos(v)
    assert m["tipo"].tolist() == ["venta", "consignacion_liquidada", "venta_perdida", "devolucion_cliente"]
    assert m["cliente"].tolist()[2] == "Web / WhatsApp"


def test_aplicar_descuenta_una_vez_y_reconoce_lo_bajado_a_mano():
    from inventario import ventas
    hoy = pd.Timestamp("2026-10-05")
    v = _ventas([("2026-10-05", "a", 2, 15, "Web / WhatsApp", "Vendido", ""),
                 ("2026-10-05", "b", 1, "", "Local", "", ""),                   # Roberto ya bajó la bodega de «b»
                 ("2026-10-05", "c", 2, "", "Consignación (factura)", "Vendido", ""),
                 ("2026-10-05", "d", 3, "", "Web / WhatsApp", "No había stock", ""),
                 ("2026-10-05", "a", 9, "", "Local", "", "Descontado el 01-10-2026")])  # ya procesada
    cant = pd.DataFrame([{"id": "a", "bodega": 4, "consignacion": 0, "en_camino": 0},
                         {"id": "b", "bodega": 3, "consignacion": 0, "en_camino": 0},
                         {"id": "c", "bodega": 1, "consignacion": 4, "en_camino": 0},
                         {"id": "d", "bodega": 0, "consignacion": 0, "en_camino": 0}])
    derivados = pd.DataFrame([{"fecha": hoy, "id": "b", "tipo": "venta", "cantidad": 1, "documento": "Cambio en Inventario", "cliente": ""}])
    pend = ventas.validas(v)[ventas.validas(v)["descontado"] == ""]
    nuevas, der, marcas, cambiados = ventas.aplicar(pend, cant, derivados, hoy)
    n = nuevas.set_index("id")
    assert n.loc["a", "bodega"] == 2 and n.loc["b", "bodega"] == 3
    assert n.loc["c", "consignacion"] == 2 and n.loc["c", "bodega"] == 1
    assert n.loc["d", "bodega"] == 0
    assert der.empty                                                          # la baja de «b» la explica la venta
    assert cambiados == {"a", "c"}
    assert marcas[3].startswith("Ya estaba descontado") and "no mueve stock" in marcas[5]
    assert 6 not in marcas


def test_venta_mayor_que_el_stock_queda_en_cero_y_avisa():
    from inventario import ventas
    v = _ventas([("2026-10-05", "a", 5, "", "Local", "", "")])
    cant = pd.DataFrame([{"id": "a", "bodega": 2, "consignacion": 0, "en_camino": 0}])
    nuevas, _, marcas, _ = ventas.aplicar(v, cant, pd.DataFrame(columns=["fecha", "id", "tipo", "cantidad"]), pd.Timestamp("2026-10-05"))
    assert nuevas.set_index("id").loc["a", "bodega"] == 0 and "Revisar" in marcas[2]


def test_hoja_pedido_formulas_con_separador_de_la_planilla():
    from inventario import lenguaje
    combos = [{"nombre": "Todo desde España", "envia": ["España"], "elegida": True, "valida": True, "libros_ahora": 3,
               "libros_usd": 100.0, "envio_usd": 0.0, "total_usd": 100.0},
              {"nombre": "Dividir: desde España y desde Argentina (2 envíos)", "envia": ["España", "Argentina"], "elegida": False,
               "valida": True, "libros_ahora": 3, "libros_usd": 90.0, "envio_usd": 0.0, "total_usd": 90.0}]
    combos[0]["estimados"] = {"España": 62.1}
    combos[1]["estimados"] = {"España": 58.0, "Argentina": 31.3}
    h = lenguaje.hoja_pedido(pd.DataFrame(), combos, {"España": 50, "Argentina": 31.3}, "2026-10-05", sep=";",
                             anotados={"España": 50, "Argentina": 0}, estimados={"España": 62.1, "Argentina": 31.3},
                             pesos={"España": 4.3, "Argentina": 5.0}, tarifas={"España": 62.1, "Argentina": 24.1},
                             impuestos={"España": {"iva": 20, "arancel": 0, "tasas": 1, "total": 21}})
    filas = h["filas"]
    assert filas[4][1:3] == ["Desde España", "Desde Argentina"]
    assert filas[5][:3] == [lenguaje.ETIQUETA_ENVIO, 50, ""]              # sin cotización, la celda amarilla queda vacía
    assert filas[6][:3] == ["Peso estimado (kg)", 4.3, 5.0]
    assert filas[7][:3] == [lenguaje.ETIQUETA_ESTIMADO, 62.1, 31.3]
    assert filas[8][1] == "=IF(N(B6)>0;B6;B8)"
    assert filas[9][1] == '=IF(N(B6)>0;"cotización anotada";"estimado por peso")'
    assert filas[10][:3] == ["Del estimado: tarifa (US$)", 62.1, 24.1] and filas[11][:3] == ["Del estimado: adicionales (US$)", 0, 7.2]
    assert filas[12][:3] == ["Impuestos: IVA (US$, aprox.)", 20, 0] and filas[14][:3] == ["Impuestos: tasas (US$, aprox.)", 1, 0]
    assert filas[17][3] == "=IF(N($B$6)>0;$B$6;G18)" and filas[17][5] == "=C18+D18+E18" and filas[17][6:8] == [62.1, ""]
    assert filas[18][3] == "=IF(N($B$6)>0;$B$6;G19)+IF(N($C$6)>0;$C$6;H19)" and filas[18][6:8] == [58.0, 31.3]
    conviene = next(f for f in filas if f[0] == "CONVIENE")[1]
    assert ";" in conviene and "," not in conviene
    assert h["editables"] == [(5, 1), (5, 2)]
    assert lenguaje.formula('=IF(A1="a, b",1,2)', ";") == '=IF(A1="a, b";1;2)'


# ---------- Datos del panel cifrados ----------
def test_cifrado_ida_y_vuelta_y_contrasena_incorrecta():
    from inventario import cifrado
    paquete = cifrado.cifrar({"hola": "ñandú", "n": 3}, "clave larga de prueba")
    assert "ñandú" not in str(paquete)
    assert cifrado.descifrar(paquete, "clave larga de prueba") == {"hola": "ñandú", "n": 3}
    with pytest.raises(Exception):
        cifrado.descifrar(paquete, "otra")


def test_secciones_de_esta_semana_no_confunden_titulos_de_libros():
    from inventario import lenguaje
    assert lenguaje.es_titulo_seccion("3. QUÉ CONTAR ESTA SEMANA (9)")
    assert lenguaje.es_titulo_seccion("CÓMO ANOTAR")
    assert not lenguaje.es_titulo_seccion("VIDA DE MARIA (BP. 8)")
    assert not lenguaje.es_titulo_seccion("1 - 2 REYES, 1 - 2 CRONICA")


def test_avisos_de_caducidad():
    from datetime import date
    from inventario.modelo import avisos_caducidad
    hoy = pd.Timestamp("2026-10-01")
    costos = pd.DataFrame([
        {"origen": "España", "edicion": "", "tc_desde": pd.Timestamp("2026-02-01"), "factores_desde": pd.Timestamp("2026-01-01")},   # TC de 8 meses
        {"origen": "Argentina", "edicion": "España", "tc_desde": pd.Timestamp("2026-09-01"), "factores_desde": pd.Timestamp("2025-06-01")},  # factores de 16
        {"origen": "Argentina", "edicion": "Argentina", "tc_desde": pd.NaT, "factores_desde": pd.Timestamp("2026-05-01")},
    ])
    a = avisos_caducidad(costos, hoy, date(2025, 8, 26))
    assert "Tipo de cambio de España sin actualizar hace 8 meses" in a
    assert "Factores de costo de Argentina (edición España) sin revisar hace 16 meses" in a
    assert "Tipo de cambio de Argentina sin fecha de vigencia" in a
    assert "Lista de precios del sitio vigente desde 26-08-2025" in a
    assert not any("Factores de costo de España" in x for x in a)               # 9 meses: bajo el umbral de 12
    assert avisos_caducidad(pd.DataFrame(), hoy, date(2026, 8, 26)) == []


# ---------- Pestaña «Importaciones» ----------
def _imp(filas):
    """filas: (fecha_pedido, fecha_llegada, país, libro, cantidad, sumado)."""
    df = pd.DataFrame(filas, columns=["fecha_pedido", "fecha_llegada", "pais", "id", "cantidad", "sumado"])
    for c in ("fecha_pedido", "fecha_llegada"):
        df[c] = pd.to_datetime(df[c].replace("", None))
    df["documento"] = df["notas"] = ""
    df["fob_usd"] = float("nan")
    df["fila_planilla"] = range(2, len(df) + 2)
    return df


def test_llegada_suma_al_stock_una_vez_con_cuadratura():
    from inventario import importaciones
    hoy = pd.Timestamp("2026-10-05")
    i = _imp([("2026-09-28", "2026-10-05", "España", "a", 5, ""),
              ("2026-09-28", "2026-10-05", "España", "b", 4, ""),                 # Roberto ya subió la bodega de «b»
              ("2026-06-01", "2026-06-08", "España", "a", 9, "Sumado el 08-06-2026")])  # ya sumada antes
    cant = pd.DataFrame([{"id": "a", "bodega": 1, "consignacion": 0, "en_camino": 5},
                         {"id": "b", "bodega": 6, "consignacion": 0, "en_camino": 0}])
    derivados = pd.DataFrame([{"fecha": hoy, "id": "b", "tipo": "importacion", "cantidad": 4, "documento": "", "cliente": ""}])
    pend = importaciones.llegadas(i)[importaciones.llegadas(i)["sumado"] == ""]
    nuevas, der, marcas, cambiados = importaciones.aplicar(pend, cant, derivados, hoy)
    n = nuevas.set_index("id")
    assert n.loc["a", "bodega"] == 6 and n.loc["b", "bodega"] == 6
    assert der.empty and cambiados == {"a"}
    assert marcas[2].startswith("Sumado el") and marcas[3].startswith("Ya estaba sumado") and 4 not in marcas
    m = importaciones.a_movimientos(i)
    assert m["tipo"].eq("importacion").all() and m["fecha"].tolist()[0] == pd.Timestamp("2026-10-05")


def test_filas_sin_llegada_cuentan_como_pedido_en_camino():
    from inventario import importaciones
    i = _imp([("2026-09-20", "", "España", "a", 3, ""), ("2026-09-25", "", "Argentina", "a", 2, ""),
              ("2026-06-01", "2026-06-08", "España", "b", 4, "Sumado")])
    viene = importaciones.en_camino(i)
    assert viene.to_dict() == {"a": 5}                 # «b» no tiene filas abiertas: queda lo que anote Roberto


def _embarques(pais, llegadas, plazo=7):
    return _imp([(str((pd.Timestamp(f) - pd.Timedelta(days=plazo)).date()), f, pais, "x", 2, "Sumado") for f in llegadas])


def test_t_y_l_observados_con_2_3_y_5_embarques_solo_comparan():
    from inventario import importaciones
    from inventario.config import Origen
    p = Parametros(origenes=[Origen("España", 8.5, 7), Origen("Argentina", 12, 5.5)])
    dos = importaciones.efectivos(_embarques("España", ["2026-01-10", "2026-04-10"]), p)["España"]
    assert dos["T"] == 8.5 and dos["texto_T"] == "Política: cada 8,5 meses"            # con 2 embarques no se muestra
    tres = importaciones.efectivos(_embarques("España", ["2026-01-10", "2026-04-10", "2026-07-10"], plazo=9), p)["España"]
    assert tres["T"] == 8.5 and tres["L"] == pytest.approx(7 / 30)                     # el cálculo usa la política
    assert tres["texto_T"] == "Política: cada 8,5 meses. Observado: cada 3 meses (3 embarques)"
    assert tres["texto_L"] == "plazo 7 días. Observado: 9 días (3 embarques)"
    assert tres["medido"]["T_meses"] == pytest.approx(90.5 / 30.44, abs=0.01)           # mediana de 90 y 91 días
    # Con 6 embarques, T observado usa solo los últimos 5 (4 intervalos de unos 60 días; el primero, de 200, queda fuera)
    seis = _embarques("Argentina", ["2025-01-01", "2025-07-20", "2025-09-18", "2025-11-17", "2026-01-16", "2026-03-17"])
    m = importaciones.medir(seis, "Argentina")
    assert m["embarques_T"] == 5 and m["T_meses"] == pytest.approx(60 / 30.44, abs=0.01)
    arg = importaciones.efectivos(seis, p)["Argentina"]
    assert arg["T"] == 12 and "Observado: cada 2 meses (5 embarques)" in arg["texto_T"]


def test_proximo_embarque_usa_la_ultima_llegada_real():
    from inventario import pedido
    catalogo = _catalogo([{"id": "a", "titulo": "a", "origen": "España", "precio_lista": 1}])
    mov = _mov([("2025-12-01", "a", "importacion", 3)])
    e = pedido.proximos_embarques(mov, catalogo, Parametros(), pd.Timestamp("2026-10-01"),
                                  ultimas_llegadas={"España": pd.Timestamp("2026-06-01")}, intervalos={"España": 3.0})
    assert e["España"][0] == pd.Timestamp("2026-06-01") and e["España"][1] == pd.Timestamp("2026-08-31")



# ---------- Aviso de aceleración ----------
def test_aceleracion_avisa_si_los_ultimos_3_meses_van_al_doble():
    acelera = np.array([0, 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 2, 1, 2], dtype=float)   # 5 en 3 meses vs 5 en 18
    assert demanda.acelera(acelera)
    pareja = np.array([1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 1, 0], dtype=float)    # 2 en 3 meses: menos de 3
    assert not demanda.acelera(pareja)
    alta_pero_igual = np.array([2] * 21, dtype=float)                                                  # mismo ritmo: no acelera
    assert not demanda.acelera(alta_pero_igual)


def test_aviso_de_aceleracion_en_el_calculo():
    catalogo = _catalogo([{"id": "x", "titulo": "x", "origen": "España", "precio_lista": 10000}])
    filas = [("2024-12-01", "x", "inventario_inicial", 40)]
    filas += [(f"{m}-10", "x", "venta", 1) for m in ("2025-01", "2025-05", "2025-09", "2026-01")]
    filas += [(f"{m}-10", "x", "venta", 2) for m in ("2026-06", "2026-07", "2026-08")]
    r = calcular(catalogo, _mov(filas), pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31"))
    t = r.titulos.set_index("id")
    assert bool(t.loc["x", "acelera"]) and "Se vende más rápido que antes" in t.loc["x", "alertas"]
    assert t.loc["x", "nivel_objetivo"] == demanda.nivel_objetivo(t.loc["x", "tasa_mensual"], 6, 39 / 30, 0.90,
                                                                  [1, 1, 1, 1, 2, 2, 2])   # S no cambia


# ---------- Sin clase para los acontecimientos ----------
from inventario import lenguaje  # noqa: E402


def test_una_marca_antigua_de_acontecimiento_se_ignora_y_manda_la_venta():
    """Solo «Estacional» se marca a mano; cualquier otra marca se ignora y el título se clasifica por sus meses con venta."""
    catalogo = _catalogo([{"id": "co", "titulo": "Evento", "origen": "España", "precio_lista": 20000, "clase_manual": "Coyuntural"}])
    filas = [("2024-12-01", "co", "inventario_inicial", 40)] + [(f"{m}-10", "co", "venta", 2) for m in ("2025-09", "2025-10", "2026-03", "2026-08")]
    r = calcular(catalogo, _mov(filas), pd.DataFrame(columns=["id", "cantidad"]), pd.DataFrame(), Parametros(), pd.Timestamp("2026-08-31"))
    t = r.titulos.set_index("id").loc["co"]
    assert t["clase"] == "Recurrente" and t["categoria_gestion"] == "A" and t["politica"] == "Reponer" and t["nivel_objetivo"] > 0
    semana = lenguaje.esta_semana(r.titulos, r.pedido_resumen, r.pedido, r.fecha_corte, r.errores)
    assert "eventos" not in semana


# ---------- Disponibilidad en el sitio ----------
def test_disponibilidad_solo_estado_sin_cantidades():
    from types import SimpleNamespace
    from inventario.__main__ import datos_disponibilidad
    t = pd.DataFrame([
        {"id": "a", "bodega": 3, "transito": 0, "categoria_gestion": "A"},
        {"id": "b", "bodega": 0, "transito": 4, "categoria_gestion": "B"},
        {"id": "c", "bodega": 0, "transito": 0, "categoria_gestion": "A"},
        {"id": "d", "bodega": 0, "transito": 2, "categoria_gestion": "D"},
        {"id": "s", "bodega": 0, "transito": 0, "categoria_gestion": "Sin categoría"},
    ])
    d = datos_disponibilidad(SimpleNamespace(titulos=t, fecha_corte=pd.Timestamp("2026-10-13")))
    assert d["fecha"] == "2026-10-13"
    assert d["libros"] == {"a": {"estado": "disponible"}, "b": {"estado": "agotado", "llega": True},
                           "c": {"estado": "agotado", "llega": False}, "d": {"estado": "bajo_pedido"}, "s": {"estado": "bajo_pedido"}}
    for v in d["libros"].values():                       # nunca cantidades ni la categoría
        assert set(v) <= {"estado", "llega"} and not any(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v.values())


# ---------- Catálogo desde el sitio: formatos de Sveltia y del catálogo original ----------
def test_catalogo_lee_el_formato_de_sveltia(tmp_path):
    from inventario.fuentes import catalogo_desde_sitio

    (tmp_path / "a.md").write_text('---\nid_catalogo: "CN-0001"\nisbn: "9788497150033"\ntitulo: "CARTAS \\"X\\""\n'
                                   'origen_editorial: "Ciudad Nueva España"\nprecio_iva: 70900\n---\n', encoding="utf-8")
    (tmp_path / "b.md").write_text("---\ntitulo: LIBRO NUEVO\nautor: ''\nisbn: '9789505864089'\nprecio_iva: 0\n"
                                   "origen_editorial: Ciudad Nueva Argentina\nid_catalogo: ''\n---\nSinopsis: con dos puntos.\n",
                                   encoding="utf-8")
    c = catalogo_desde_sitio(tmp_path).set_index("id")
    assert list(c.index) == ["CN-0001", "9789505864089"]          # sin ID interno: el ISBN, nunca «''»
    assert c.loc["CN-0001", "titulo"] == 'CARTAS "X"' and c.loc["CN-0001", "precio_lista"] == 70900
    assert c.loc["9789505864089", "isbn"] == "9789505864089" and c.loc["9789505864089", "autor"] == ""
    assert c.loc["9789505864089", "origen"] == "Argentina"


def test_filas_de_libros_eliminados_sin_stock_se_borran():
    from inventario.planilla import filas_sobrantes
    inv = pd.DataFrame({"id": ["CN-0001", "CN-0505", "'", "CN-0777", "CN-0888"],
                        "bodega": [0, 0, 0, 3, 0], "consignacion": [0, 0, 0, 0, 0], "en_camino": [0, 0, 0, 0, 0],
                        "notas": ["", "", "", "", "ojo"], "fila_planilla": [2, 3, 4, 5, 6]})
    # CN-0001 sigue en el catálogo; CN-0777 tiene stock y CN-0888 una nota: se quedan (los avisa la revisión)
    assert filas_sobrantes(inv, {"CN-0001"}) == [3, 4]

