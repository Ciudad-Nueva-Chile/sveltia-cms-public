"""Cálculo completo: de las tablas de entrada a los resultados por título, el pedido por
embarque, las categorías de gestión, el conteo cíclico y el resumen."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from . import categorias as cat_mod
from . import demanda, pedido, politica, stock
from . import ventas as ventas_mod
from . import importaciones as importaciones_mod
from .config import (MESES_VENTA_UNICA_ANTIGUA, CATEGORIAS, CONTEOS_POR_ANIO, CORTE_ADI, CORTE_CV2, DIAS_CONSIGNACION_ANTIGUA,
                     HISTORIA_MESES, INICIO_DEMANDA, MESES_FACTORES, MESES_LISTA_PRECIOS, MESES_TIPO_CAMBIO, Parametros,
                     ACELERACION_FACTOR, ACELERACION_MESES_PREVIOS, ACELERACION_MESES_RECIENTES, ACELERACION_MINIMO_UNIDADES,
                     MESES_VENTA_RECIENTE)


@dataclass
class Resultado:
    titulos: pd.DataFrame
    pedido: pd.DataFrame
    pedido_resumen: pd.DataFrame
    resumen: pd.DataFrame
    series: pd.DataFrame
    errores: list[str]
    fecha_corte: pd.Timestamp
    ventas: dict = field(default_factory=dict)          # indicadores de la pestaña «Ventas»
    perdidas: list = field(default_factory=list)        # pedidos sin stock recientes
    categorias: pd.DataFrame = field(default_factory=pd.DataFrame)   # por categoría
    matriz: dict = field(default_factory=dict)          # categoría × clase → títulos
    conteo: dict = field(default_factory=dict)          # qué contar esta semana y frecuencias
    caducidad: list = field(default_factory=list)       # datos externos por actualizar
    tl: dict = field(default_factory=dict)              # T y L por país: los que se usan y los medidos


AVISO_ACELERACION = "Se vende más rápido que antes: revisa si conviene pedir más que el nivel objetivo"


def _meses_entre(desde, hasta: pd.Timestamp) -> float:
    if desde is None or pd.isna(desde):
        return math.nan
    return (hasta - desde).days / 30.44


def _meses_desde(fecha, hasta: pd.Timestamp) -> int:
    """Meses de calendario cumplidos entre dos fechas (del 1 de junio al 1 de octubre son 4)."""
    d = pd.Timestamp(fecha)
    return (hasta.year - d.year) * 12 + (hasta.month - d.month) - (1 if hasta.day < d.day else 0)


def avisos_caducidad(costos: pd.DataFrame, fecha_corte: pd.Timestamp, fecha_lista=None) -> list[str]:
    """«Datos por actualizar»: tipo de cambio, factores de costo y lista de precios que envejecieron o no tienen fecha."""
    avisos = []
    for f in (costos.to_dict("records") if costos is not None and len(costos) else []):
        edicion = str(f.get("edicion", "") or "").strip()
        nombre = f["origen"] + (f" (edición {edicion})" if edicion and edicion.lower() != "todas" and edicion != f["origen"] else "")
        for col, dato, limite, verbo in (("tc_desde", f"Tipo de cambio de {nombre}", MESES_TIPO_CAMBIO, "actualizar"),
                                         ("factores_desde", f"Factores de costo de {nombre}", MESES_FACTORES, "revisar")):
            desde = f.get(col)
            if desde is None or pd.isna(desde) or desde == "":
                aviso = f"{dato} sin fecha de vigencia"
            elif _meses_desde(desde, fecha_corte) > limite:
                aviso = f"{dato} sin {verbo} hace {_meses_desde(desde, fecha_corte)} meses"
            else:
                continue
            if aviso not in avisos:
                avisos.append(aviso)
    if fecha_lista is None:
        avisos.append("Lista de precios del sitio sin fecha de vigencia")
    elif _meses_desde(fecha_lista, fecha_corte) > MESES_LISTA_PRECIOS:
        avisos.append(f"Lista de precios del sitio vigente desde {pd.Timestamp(fecha_lista).strftime('%d-%m-%Y')}")
    return avisos


def conteo_ciclico(t: pd.DataFrame, p: Parametros, fecha_corte: pd.Timestamp) -> dict:
    """Qué contar esta semana, con la frecuencia de conteo por categoría: mensual para A, semestral para B y anual para C y D.

    Los títulos con existencias de cada categoría se reparten en turnos de 52 / conteos_por_anio semanas, en orden de
    código, de modo que cada uno se cuenta con su frecuencia.
    """
    semana = int(fecha_corte.isocalendar().week)
    contar, frecuencias = [], []
    for c in CATEGORIAS:
        f = float(CONTEOS_POR_ANIO.get(c, 0) or 0)
        g = t[(t["categoria_gestion"] == c) & (t["bodega"] > 0)].sort_values("id")
        frecuencias.append({"categoria": c, "titulos": int(len(g)), "conteos_por_anio": f})
        if not f or g.empty:
            continue
        turnos = max(1, round(52 / f))
        for i, r in enumerate(g.itertuples()):
            if i % turnos == semana % turnos:
                contar.append({"id": r.id, "titulo": r.titulo, "categoria": c, "bodega": int(r.bodega),
                               "registro": "Permanente" if c == "A" else "Con cada conteo"})
    return {"semana": semana, "contar": contar, "frecuencias": frecuencias}


def calcular(catalogo: pd.DataFrame, movimientos: pd.DataFrame, transito: pd.DataFrame, costos: pd.DataFrame,
             p: Parametros, fecha_corte: pd.Timestamp | None = None, envios: dict | None = None,
             hoja_ventas: pd.DataFrame | None = None, fecha_lista=None,
             importaciones: pd.DataFrame | None = None, avisar_huerfanos: bool = True,
             categorias_previas: dict | None = None) -> Resultado:
    """movimientos ya incluye los de «Ventas»; `hoja_ventas` (la pestaña) se usa para los indicadores de venta.
    `fecha_lista`: fecha de vigencia de la lista de precios del sitio, para el aviso de caducidad.
    `importaciones`: la pestaña «Importaciones», para medir T y L y fechar el próximo embarque (sus llegadas ya vienen
    como movimientos en `movimientos`)."""
    # Con la planilla, los códigos fuera del catálogo en el registro son libros eliminados del sitio (su historia queda):
    # no se avisan; si les quedaba stock, lo avisa la revisión de «Inventario»
    errores = stock.validar(movimientos, catalogo, avisar_huerfanos)
    mov = stock.limpiar(movimientos)
    if fecha_corte is None:
        fecha_corte = mov["fecha"].max() if len(mov) else pd.Timestamp.today().normalize()
    fecha_corte = pd.Timestamp(fecha_corte)

    catalogo = catalogo.drop_duplicates("id", keep="first").copy()
    ids = catalogo["id"].tolist()
    ex = stock.existencias(mov, transito, fecha_corte).set_index("id").reindex(ids)
    ex[["bodega", "consignacion", "transito"]] = ex[["bodega", "consignacion", "transito"]].fillna(0)

    ventana = demanda.meses_ventana(fecha_corte, HISTORIA_MESES)
    inicio_ventana = ventana[0].start_time
    serie = demanda.venta_neta_mensual(mov, ids, fecha_corte, HISTORIA_MESES)
    # Pronóstico (λ con SBA): toda la serie mensual disponible, desde el mes del primer movimiento registrado (o enero de
    # 2025, si es anterior: antes no se cuenta demanda) hasta la fecha de cálculo, con al menos la ventana de clasificación.
    # Con 20 meses de historia o menos es la misma serie.
    inicio_demanda = pd.Timestamp(INICIO_DEMANDA)
    primer_mes = max(mov["fecha"].min(), inicio_demanda).to_period("M") if len(mov) else fecha_corte.to_period("M")
    meses_pronostico = max(HISTORIA_MESES, (fecha_corte.to_period("M") - primer_mes).n + 1)
    serie_pronostico = (serie if meses_pronostico == HISTORIA_MESES
                        else demanda.venta_neta_mensual(mov, ids, fecha_corte, meses_pronostico))

    # Solicitudes del canal web recién anotadas («No había stock» con canal Web / WhatsApp, todavía sin marcar en «Ventas»):
    # un título C o D que solo tiene esas solicitudes sigue en C o D en este cálculo, con el aviso «pasa a B en el próximo
    # cálculo». Desde el cálculo siguiente la solicitud cuenta como venta neta y el título queda en B.
    pendientes = mov.loc[[]]
    if hoja_ventas is not None and len(hoja_ventas):
        v = ventas_mod.validas(hoja_ventas)
        nuevas = v[(v["descontado"] == "") & (v["estado"] == ventas_mod.SIN_STOCK) & (v["canal"] == ventas_mod.CANAL_WEB)]
        candidatas = mov[(mov["tipo"] == "venta_perdida") & (mov["cliente"].astype(str) == ventas_mod.CANAL_WEB)]
        usadas = []
        for f in nuevas.itertuples():
            igual = candidatas[(candidatas["id"] == f.id) & (candidatas["fecha"] == f.fecha) & (candidatas["cantidad"] == f.cantidad)
                               & ~candidatas.index.isin(usadas)]
            if len(igual):
                usadas.append(igual.index[0])
        pendientes = mov.loc[usadas]
    serie_sin_pend = demanda.venta_neta_mensual(mov.drop(pendientes.index), ids, fecha_corte, HISTORIA_MESES)

    en_ventana = mov[(mov["fecha"] >= inicio_ventana) & (mov["fecha"] <= fecha_corte)]
    con_guia = set(en_ventana.loc[en_ventana["tipo"] == "consignacion_salida", "id"])
    vendido = mov[mov["tipo"].isin(stock.TIPOS_VENTA) & (mov["fecha"] <= fecha_corte)].copy()
    vendido["u"] = vendido["cantidad"] * vendido["tipo"].map(stock.TIPOS_VENTA)
    llegadas_reales = stock.llegadas_reales(mov)
    ultima_imp = llegadas_reales[llegadas_reales["fecha"] <= fecha_corte].groupby("id")["fecha"].max()
    tl = importaciones_mod.efectivos(importaciones, p)   # T y L de la política, con lo observado en «Importaciones» como comparación
    temp_ini, temp_fin = politica.ultima_temporada(fecha_corte)
    mes_temporada = politica.es_mes_de_pedido_temporada(fecha_corte)

    # Tamaños de pedido de cada título para el modelo compuesto del nivel objetivo (la demanda registrada desde enero de 2025)
    tamanos = demanda.tamanos_de_pedido(mov[mov["fecha"] >= inicio_demanda], fecha_corte)

    # Próximo embarque y última llegada de cada origen. B repone lo vendido desde esa llegada, el embarque anterior.
    embarques = pedido.proximos_embarques(mov, catalogo, p, fecha_corte, importaciones_mod.ultimas_llegadas(importaciones),
                                          {o: v["T"] for o, v in tl.items()})

    # Fichas de temporada que reemplazan a la del año anterior («Reemplaza a» en Sveltia)
    reemplaza = {f.id: str(getattr(f, "reemplaza", "") or "").strip() for f in catalogo.itertuples(index=False)}
    reemplaza = {k: v for k, v in reemplaza.items() if v and v != k}
    reemplazado_por = {v: k for k, v in reemplaza.items()}

    def anteriores(id_: str) -> list[str]:
        """Las fichas anteriores de un título, de la más reciente a la más antigua (ANGELES 2027 → 2026 → 2025)."""
        cadena = []
        while id_ in reemplaza and reemplaza[id_] not in cadena:
            id_ = reemplaza[id_]
            cadena.append(id_)
        return cadena

    filas = []
    for fila in catalogo.itertuples(index=False):
        s = serie.loc[fila.id].to_numpy(dtype=float)
        clase, k, adi, cv2 = demanda.clasificar(s)
        e = ex.loc[fila.id]
        bodega, transito_i = float(e["bodega"]), float(e["transito"])
        reclasificar = False
        if clase != "Sin venta neta" and bodega > 0:
            clase_sin, _, _, _ = demanda.clasificar(serie_sin_pend.loc[fila.id].to_numpy(dtype=float))
            if clase_sin == "Sin venta neta":
                clase, reclasificar = clase_sin, True
        manual = (getattr(fila, "clase_manual", "") or "").strip()
        if manual in demanda.CLASES_MANUALES:
            clase, reclasificar = manual, False
        previa = str((categorias_previas or {}).get(fila.id, "") or "").strip()
        unica_antigua = clase == "Esporádica" and cat_mod.venta_unica_antigua(s, MESES_VENTA_UNICA_ANTIGUA)
        categoria = cat_mod.categoria(clase, bodega, fila.id in con_guia, unica_antigua, previa.startswith("D"),
                                      float(e["consignacion"]))
        tasa = demanda.pronosticar(serie_pronostico.loc[fila.id].to_numpy(dtype=float), clase, p.alfa_suavizado)
        pol = politica.decidir(categoria, clase, getattr(fila, "politica_manual", ""))
        # S usa el T y el L del país de la edición del libro (origen editorial), aunque el comparador elija el otro país
        pais_t = importaciones_mod.pais(fila.origen)
        T, L = tl[pais_t]["T"], tl[pais_t]["L"]
        S = demanda.nivel_objetivo(tasa, T, L, p.nivel_servicio, tamanos.get(fila.id)) if pol == "Reponer" else 0
        media_h = demanda.demanda_horizonte(tasa, T, L) if pol == "Reponer" else None
        posicion = max(bodega, 0) + transito_i   # un stock negativo es un error de datos (se avisa): no infla el pedido

        # B: lo vendido desde el embarque anterior, es decir, la última llegada del origen donde se compra (o la del propio
        # título si es más reciente). Si no hay ninguna registrada, desde el inicio de la ventana.
        opciones = pedido.opciones_compra(getattr(fila, "compra_en", ""), fila.origen)
        pais_compra = importaciones_mod.pais(opciones[0]) if len(opciones) == 1 else pais_t
        llegadas = [x for x in (embarques.get(pais_compra, (None,))[0], ultima_imp.get(fila.id)) if x is not None]
        desde = max(llegadas) if llegadas else inicio_ventana
        v_id = vendido[vendido["id"] == fila.id]
        vendido_desde = float(v_id.loc[v_id["fecha"] > desde, "u"].sum())
        # Temporada: la venta de la ficha y de las que reemplaza
        anteriores_id = anteriores(fila.id)
        v_titulo = vendido[vendido["id"].isin([fila.id] + anteriores_id)]
        temporada_u = int(v_titulo.loc[(v_titulo["fecha"] >= temp_ini) & (v_titulo["fecha"] <= temp_fin), "u"].sum())
        reemplazada = reemplazado_por.get(fila.id, "")
        temporada_sin_historia = pol == "Temporada" and not reemplazada and not anteriores_id and v_titulo.empty
        if pol == "Reponer":
            sugerido = max(0, S - posicion)
        elif pol == "Reponer lo vendido":
            sugerido = politica.reponer_lo_vendido(vendido_desde, transito_i, bodega)
        elif pol == "Temporada" and mes_temporada and not reemplazada:
            sugerido = max(0, temporada_u - posicion)
        else:
            sugerido = 0

        positivos = s[s > 0]
        ritmo = float(positivos[-1]) if len(positivos) else 0.0     # venta del último mes con venta
        cobertura = (bodega / ritmo) if ritmo > 0 else (math.inf if bodega > 0 else 0.0)
        ultima_salida = e["ultima_salida"]
        alertas = []
        if bodega < 0:
            alertas.append("Stock negativo: revisar movimientos")
        if pol == "Reponer" and bodega <= 0:
            alertas.append("Quiebre, ya viene en tránsito" if transito_i > 0 else "Quiebre")
        elif pol == "Reponer" and sugerido > 0:
            alertas.append("Bajo el nivel objetivo")
        if pol == "Temporada":
            if reemplazada:
                alertas.append(f"Temporada: reemplazada por {reemplazada}, ya no se pide")
            elif temporada_sin_historia:
                alertas.append("Temporada sin historia: ficha nueva sin ventas ni «Reemplaza a». Indica en Sveltia a qué ficha reemplaza, o el pedido sale en 0")
            elif anteriores_id and v_titulo.empty:
                alertas.append(f"Temporada: la ficha que reemplaza ({anteriores_id[0]}) no tiene ventas registradas. Revisa el código en «Reemplaza a»")
            else:
                alertas.append(f"Temporada: pedir entre junio y agosto ({temporada_u} vendidos la última temporada"
                               + (f", con {anteriores_id[0]}" if anteriores_id else "") + ")")
        if reclasificar:
            alertas.append("Título C con solicitud del canal: pasa a B en el próximo cálculo" if categoria == "C"
                           else "Título D con solicitud del canal: se vende de lo que hay y no se repone")
        if categoria == "D" and pol == "No reponer" and bodega <= 0:
            alertas.append("Título D agotado: decide en Sveltia si sigue en el catálogo")
        se_acelera = clase in ("Recurrente", "Esporádica") and demanda.acelera(
            s, ACELERACION_MESES_RECIENTES, ACELERACION_MESES_PREVIOS, ACELERACION_FACTOR, ACELERACION_MINIMO_UNIDADES)
        if se_acelera:
            alertas.append(AVISO_ACELERACION)
        meses_recientes = demanda.meses_con_venta_recientes(s, MESES_VENTA_RECIENTE)
        dias_consig = (fecha_corte - e["consignacion_desde"]).days if not pd.isna(e["consignacion_desde"]) else 0
        if dias_consig >= DIAS_CONSIGNACION_ANTIGUA:
            alertas.append(f"Consignación abierta hace {dias_consig} días")

        meses_sin = _meses_entre(ultima_salida, fecha_corte)
        filas.append({
            "id": fila.id, "isbn": fila.isbn, "titulo": fila.titulo, "origen": fila.origen,
            "compra_en": (getattr(fila, "compra_en", "") if isinstance(getattr(fila, "compra_en", ""), str) else "") or fila.origen,
            "categoria": fila.categoria, "precio_lista": fila.precio_lista, "peso_kg": getattr(fila, "peso_kg", ""),
            "bodega": int(bodega), "consignacion": int(e["consignacion"]), "transito": int(transito_i), "posicion": int(posicion),
            "categoria_gestion": categoria, "clase": clase, "meses_con_venta": k,
            "adi": round(adi, 2) if not math.isnan(adi) else "", "cv2": round(cv2, 2) if not math.isnan(cv2) else "",
            "cuadrante": demanda.cuadrante(adi, cv2, CORTE_ADI, CORTE_CV2),
            "unidades_ventana": int(s.sum()), "tasa_mensual": round(tasa, 3),
            "meses_pronostico": meses_pronostico if clase in demanda.CLASES_CON_TASA else "",
            "intervalo_meses": round(T, 2), "plazo_meses": round(L, 3), "t_y_l": tl[pais_t]["texto_T"] + " · " + tl[pais_t]["texto_L"],
            "nivel_objetivo": int(S),
            "demanda_horizonte": round(media_h, 1) if media_h is not None else "",
            "stock_seguridad": round(S - media_h, 1) if media_h is not None else "",
            "politica": pol, "sugerido": int(sugerido), "vendido_desde_importacion": int(vendido_desde),
            "temporada_unidades": temporada_u, "reemplaza": reemplaza.get(fila.id, ""), "reemplazado_por": reemplazada,
            "temporada_sin_historia": bool(temporada_sin_historia), "reclasificar": reclasificar, "acelera": se_acelera,
            "meses_con_venta_recientes": meses_recientes,
            "cobertura_meses": round(cobertura, 1) if math.isfinite(cobertura) else "∞",
            "ultima_salida": ultima_salida.date().isoformat() if not pd.isna(ultima_salida) else "",
            "meses_sin_salida": round(meses_sin, 1) if not math.isnan(meses_sin) else "",
            "dias_consignacion": int(dias_consig),
            "valor_bodega": int(max(bodega, 0) * fila.precio_lista),
            "alertas": " · ".join(alertas),
        })

    titulos = pd.DataFrame(filas)
    lineas, por_origen = pedido.sugerir(titulos, costos, p, fecha_corte, envios, embarques)
    if len(por_origen):
        por_origen["intervalo_meses"] = por_origen["origen"].map(lambda o: round(tl[o]["T"], 2) if o in tl else None)
        por_origen["t_y_l"] = por_origen["origen"].map(lambda o: tl[o]["texto_T"] + " · " + tl[o]["texto_L"] if o in tl else "")
    categorias = cat_mod.resumen_categorias(titulos)
    matriz = {f"{c}|{k}": int(n) for (c, k), n in titulos.groupby(["categoria_gestion", "clase"]).size().items()}
    conteo = conteo_ciclico(titulos, p, fecha_corte)

    ind, perdidas = {}, []
    if hoja_ventas is not None and len(ventas_mod.validas(hoja_ventas)):
        ind = ventas_mod.indicadores(hoja_ventas, fecha_corte)
        perdidas = ventas_mod.perdidas_recientes(hoja_ventas, catalogo, fecha_corte)
    resumen = _resumen(titulos, categorias, por_origen, conteo, errores, fecha_corte, p, ind)
    serie.columns = [str(c) for c in serie.columns]
    caducidad = avisos_caducidad(costos, fecha_corte, fecha_lista)
    for o, v in tl.items():
        resumen.loc[len(resumen)] = [f"T y L de {o}", v["texto_T"] + " · " + v["texto_L"]]
    return Resultado(titulos, lineas, por_origen, resumen, serie, errores, fecha_corte, ind, perdidas,
                     categorias, matriz, conteo, caducidad,
                     {o: {"texto_T": v["texto_T"], "texto_L": v["texto_L"]} for o, v in tl.items()})


def _resumen(t: pd.DataFrame, categorias: pd.DataFrame, por_origen: pd.DataFrame, conteo: dict, errores: list[str],
             fecha_corte, p: Parametros, ventas: dict | None = None) -> pd.DataFrame:
    filas = [
        ("Fecha de corte", fecha_corte.date().isoformat()),
        ("Ventana de observación (meses)", HISTORIA_MESES),
        ("Títulos en catálogo", len(t)),
        ("Ejemplares en bodega", int(t["bodega"].clip(lower=0).sum())),
        ("Ejemplares en consignación", int(t["consignacion"].sum())),
        ("Valor en bodega a precio de lista", int((t["bodega"].clip(lower=0) * t["precio_lista"]).sum())),
        ("Títulos en cero", int((t["bodega"] <= 0).sum())),
        ("Títulos A / B / C / D / sin categoría",
         " / ".join(str(int((t["categoria_gestion"] == c).sum())) for c in cat_mod.ORDEN)),
        ("Títulos A sin existencias", int(((t["categoria_gestion"] == "A") & (t["bodega"] <= 0)).sum())),
        ("Títulos con quiebre (se reponen y están en cero)", int(t["alertas"].str.contains("Quiebre").sum())),
        ("Nivel objetivo S, suma (A que se reponen)", int(t.loc[t["politica"] == "Reponer", "nivel_objetivo"].sum())),
        ("Stock de seguridad, suma (S − demanda del horizonte)",
         round(float(pd.to_numeric(t.loc[t["politica"] == "Reponer", "stock_seguridad"], errors="coerce").sum()), 1)),
        ("Títulos bajo su nivel objetivo", int(((t["politica"] == "Reponer") & (t["sugerido"] > 0)).sum())),
        ("Nivel de servicio (criterio)", f"{p.nivel_servicio:.0%}"),
    ]
    for r in categorias.itertuples():
        if r.categoria != "Total":
            filas.append((f"Categoría {r.categoria}", f"{r.titulos} títulos, {r.con_existencias} con existencias, "
                                                       f"{r.ejemplares} ejemplares, {r.pct_valor:.1%} del valor"))
    for clase, n in t["clase"].value_counts().items():
        filas.append((f"Clase: {clase}", int(n)))
    for pol, n in t["politica"].value_counts().items():
        filas.append((f"Política: {pol}", int(n)))
    for o in por_origen.itertuples():
        filas.append((f"Embarque desde {o.origen}", f"{o.estado}, próximo el {o.proximo_embarque}: {o.unidades} unidades, "
                                              f"US$ {o.total_usd:,.0f} FOB"))
    if ventas:
        filas += [
            ("Ventas anotadas: unidades (12 meses)", ventas["unidades_vendidas"]),
            ("Ventas anotadas: con descuento", f"{ventas['pct_con_descuento']:.0%}"),
            ("Ventas anotadas: descuento promedio", f"{ventas['descuento_promedio']:.0%}"),
            ("Ventas perdidas por falta de stock (unidades, 12 meses)", ventas["unidades_perdidas"]),
        ]
    for e in errores:
        filas.append(("Revisar datos", e))
    return pd.DataFrame(filas, columns=["indicador", "valor"])
