# Ciudad Nueva Chile: sitio e inventario

Repositorio de prueba con dos partes que se publican juntas:

- **El sitio** (`src/`, Eleventy): catálogo, fichas, solicitud de pedido por WhatsApp o correo y una consulta de disponibilidad por libro. El estado de cada libro («Disponible», «Agotado» o «Bajo pedido», nunca cantidades) está programado pero desactivado (`MOSTRAR_DISPONIBILIDAD` en `publicar.yml`). Se edita en `/admin/` con Sveltia CMS.
- **El inventario** (`inventario/`, Python): existencias, categorías de gestión A, B, C y D, clase de demanda, nivel objetivo y pedido por embarque y origen.
  Los datos reales viven en una Google Sheet privada; este repositorio público solo tiene código y **datos de ejemplo sintéticos**.

**Contexto completo** (cómo se conectan sitio, Sveltia, planilla, GitHub y panel, y todas las fórmulas del modelo con
un ejemplo): [`docs/CONTEXTO.md`](docs/CONTEXTO.md). Configuración paso a paso: [`docs/CONFIGURAR.md`](docs/CONFIGURAR.md).

| Dirección | Qué es |
|---|---|
| <https://ciudad-nueva-chile.github.io/sveltia-cms-public/> | El sitio (versión de prueba, no indexada en buscadores) |
| <https://ciudad-nueva-chile.github.io/sveltia-cms-public/admin/> | Sveltia: libros, páginas y ajustes del sitio |
| <https://ciudad-nueva-chile.github.io/sveltia-cms-public/inventario/> | Panel de inventario. Con la planilla conectada pide una contraseña (los datos se publican cifrados); sin ella muestra datos de ejemplo |

## La planilla: una tabla de libros, una de ventas, una de importaciones y el pedido

| Pestaña | Para qué |
|---|---|
| **Inventario** | Un libro por fila: código, ISBN, título, autor, editorial, **se compra en**, categoría, precio de venta, **en bodega**, **en consignación**, **pedido en camino**, última actualización, cómo se vende, qué hacer y **notas**. Roberto solo edita las columnas amarillas; el resto se completa solo y se puede ordenar y filtrar |
| **Ventas** | Una fila por libro vendido: fecha, pedido o boleta, libro (lista desplegable), cantidad, **descuento (%)** si hubo, canal y estado («Vendido», «No había stock» o «Devolución»). ISBN, precio de lista y total cobrado se completan solos con fórmulas. Cada mañana las ventas nuevas se descuentan del stock de «Inventario» y se anota cuándo en «Descontado del stock». Las filas históricas llevan una marca en esa columna y el neto de la factura en «Neto facturado $» |
| **Importaciones** | Una fila por libro y embarque: fecha de pedido, fecha de llegada (vacía = en camino), país de compra, factura o DIN, libro, cantidad, FOB total y notas. La llegada se suma sola a «En bodega» (se anota en «Sumado al stock»); lo que está en camino completa «Pedido en camino». Con estas filas se miden T y L |
| **Esta semana** | Qué pedir y dónde conviene, qué está sin stock, qué pidieron y no había, qué contar esta semana, qué consignaciones cobrar. Solo lectura |
| **Pedido sugerido** | Arriba, **desde dónde conviene comprar**: Roberto anota el costo real de cada envío (celdas amarillas) y la comparación entre «Todo desde España», «Todo desde Argentina» y «Dividir» se recalcula al instante. El flete no se calcula por peso. Abajo, la lista de qué pedir en el próximo embarque |
| Ocultas | Configuración (costos por origen), Registro de movimientos, Historial de fotos, Lista de libros (para la lista desplegable de «Ventas»), Análisis técnico, Indicadores |

En cada cálculo (cada hora de lunes a sábado en horario de oficina, todos los días temprano y con cada cambio publicado) se compara «Inventario» con la foto anterior y deduce qué pasó: si bajó la bodega y subió la
consignación, fue una salida en consignación; si bajó la bodega, una venta; si subió, una llegada. Luego descuenta las
ventas nuevas de «Ventas». Si Roberto ya había bajado la bodega a mano ese día, no se descuenta dos veces: la venta
anotada reemplaza a la baja deducida. Las bajas sin venta anotada se avisan en «Esta semana». La historia pasada se
carga una vez desde las facturas y guías del SII, que son más exactas.

«Ventas» es la fuente de demanda con más detalle: la venta perdida («No había stock») cuenta como demanda aunque no
mueva stock, y el descuento y el canal quedan para analizar ofertas.

La demanda que usa el modelo es la **venta neta** (venta + factura de consignación − devoluciones) más la venta perdida.
La salida en guía no es venta: decide entre las categorías C y D.

El catálogo y los precios salen del sitio (`src/libros`): el precio se cambia en `/admin/`, no en la planilla.

## Qué calcula

| Paso | Método | Archivo |
|---|---|---|
| Existencias | Bodega, consignación y tránsito a partir de los movimientos. La factura de una consignación no vuelve a descontar la bodega; la consignación abierta más antigua se rastrea por orden de salida | `inventario/stock.py` |
| Categorías de gestión | Se recalculan en cada ejecución con los últimos 20 meses. A (clase Recurrente o Estacional), B (clase Esporádica), C (sin venta y con salida en guía, con existencias en bodega o en consignación), B repone lo vendido solo cuando la bodega llega a cero. D (no se repone: con existencias y sin venta ni salida en guía, o con existencias y un solo ejemplar vendido hace 12 meses o más; sigue en D aunque venda y, al agotarse, la Fundación decide si sigue en el catálogo) y «Sin categoría». Adaptan a Flores y Whybark (1987) y reemplazan al ABC por valor | `inventario/clasificacion_abc.py` (nombre histórico) |
| Clase de demanda | Por meses con demanda en la ventana de 20 meses: 0 «Sin venta neta», 1 o 2 «Esporádica», 3 o más «Recurrente». Estacional se marca a mano en el catálogo y manda sobre lo calculado. ADI y CV² (Syntetos, Boylan y Croston, 2005) quedan como indicadores: fuera de la zona suave el método es siempre SBA, de modo que el cuadrante no cambia la clase | `inventario/demanda.py` |
| Pronóstico mensual | SBA (Croston con corrección de sesgo, α = 0,15, supuesto abierto) para Recurrente, sobre toda la historia disponible desde enero de 2025, inicio de la gestión actual (mínimo 20 meses); los movimientos anteriores solo sirven para las existencias. La clasificación usa siempre los últimos 20 meses | `inventario/demanda.py` |
| Nivel objetivo S | Percentil 90 de la venta en T + L con un modelo compuesto: pedidos Poisson con media λ × (T + L) / tamaño medio, y tamaño de cada pedido sorteado de los registrados. λ es el pronóstico SBA, T el intervalo entre embarques del origen (3 meses desde Argentina y 6 desde España) y L el plazo de reposición. El 90 % es un criterio | `inventario/demanda.py` |
| Política por categoría | A Recurrente repone hasta S, A Estacional pide una vez al año antes de la temporada, B repone lo vendido desde el embarque anterior, C y D no se reponen, «Sin categoría» va a pedido. La planilla puede fijarla a mano | `inventario/politica.py` |
| Conteo cíclico | «Qué contar esta semana», con la frecuencia por categoría: A mensual, B cada 6 meses, C y D una vez al año | `inventario/modelo.py` |
| Pedido por embarque y dónde comprar | Pedidos programados por origen: Argentina en febrero, mayo, agosto y noviembre (el de agosto junto con los calendarios) y España cada 6 meses desde su última llegada en «Importaciones». S y el próximo pedido usan siempre los T y L de la política (`config/parametros.yml`); los observados en «Importaciones» (con 3 o más embarques) solo se muestran como comparación. Si un libro está en ambas editoriales («Se compra en»), compara las combinaciones que cubren todo (España, Argentina, ambos) y elige la de menor costo: cada libro va al origen con menor **valor FOB** entre los que se envían, y cada envío suma su **costo**: la cotización que anota Roberto o, sin ella, el estimado por peso (tarifa DHL de la Cámara Argentina del Libro desde Argentina; € 55,6 más € 7,96 por kilo desde España). El estimado de Argentina suma los adicionales a la tarifa, y el comparador muestra aparte el IVA, el arancel y las tasas. El flete se cuenta una sola vez y todos los montos son aproximados. El pedido que toca se pide aunque sea chico, porque el costo del envío ya está en la elección de T | `inventario/pedido.py` |
| Ventas | Convierte cada fila de «Ventas» en un movimiento (venta, factura de consignación, devolución o venta perdida), descuenta del stock solo las nuevas y resume ventas con descuento, descuento promedio y ventas perdidas | `inventario/ventas.py` |

Límites que conviene tener presentes:
- **La demanda observada está censurada:** cuando no hubo stock, la venta perdida solo queda registrada si se anota en
  «Ventas» como «No había stock». Conviene anotar también las consultas de WhatsApp por libros no disponibles.
- Las ventas con descuento se cuentan como demanda normal. Si una oferta dispara las ventas, el pronóstico sube un
  tiempo; el porcentaje queda anotado para separarlas más adelante.
- El modelo supone que los próximos meses se parecen a los de la ventana. Un título que vende mucho por un
  acontecimiento se trata como cualquier otro según sus meses con venta: si la venta se mantiene, es recurrente y tiene
  nivel objetivo; si decae, SBA baja la tasa mes a mes y, con dos meses o menos de venta en la ventana, pasa a esporádico.
  El aviso «Se vende más rápido» marca los aumentos bruscos.
- Las cifras en dólares dependen de la pestaña Configuración de la planilla privada: el dólar se actualiza solo (Banco Central) y los factores de costo se miden con las importaciones que tienen FOB y gastos anotados; sin ellas, quedan los escritos a mano. Nunca se suben al repositorio.
- El flete no se calcula por peso, porque el catálogo no tiene el peso de cada título.
- El nivel de servicio de 90 %, la llegada de pedidos como Poisson, α = 0,15 y las reglas de B y de Estacional son supuestos o criterios y no mediciones. Las dos reglas están marcadas «por confirmar» en `inventario/politica.py`.

## Usarlo en tu computador

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m inventario --panel panel/datos.json     # calcula con datos_ejemplo/ y escribe salida/
python -m inventario --disponibilidad src/_data/disponibilidad.json   # para ver en local el estado de cada libro en el sitio (no se sube)
python -m http.server -d panel 8000               # abre http://localhost:8000
pytest -q                                         # pruebas
```

El sitio: `npm install && npm run serve` (abre http://localhost:8080).

Con la planilla real: ver [docs/CONFIGURAR.md](docs/CONFIGURAR.md).

## Estructura

```
src/                        el sitio (Eleventy): libros, páginas, ajustes, estilos
admin/                      Sveltia CMS: libros, páginas y ajustes del sitio (versión fija en package.json)
config/parametros.yml       decisiones del modelo (se editan a mano; las constantes del método están en inventario/config.py)
inventario/                 el modelo (Python); lenguaje.py tiene todos los textos que ve Roberto
panel/                      panel de inventario: «Esta semana», «Libros» y «Análisis»
herramientas/               generar_ejemplo.py (datos sintéticos), crear_planilla.py (prepara la Google Sheet) y
                            completar_libros.py (completa por ISBN los libros nuevos al publicar)
datos_ejemplo/              datos sintéticos: los títulos y precios son públicos; clientes, cantidades y costos son inventados
tests/                      pruebas del modelo (63)
.github/workflows/          pruebas; publicación diaria y con cada cambio (sitio + /admin + /inventario + cálculo con la planilla)
```

## Privacidad

Este repositorio es público. **Los datos reales nunca se suben**: viven en la planilla privada, el cálculo
semanal escribe los resultados en ella y no imprime cifras en el registro de GitHub Actions (que también es
público). Las credenciales de Google se guardan como secreto del repositorio. El `.gitignore` bloquea las
credenciales, la carpeta `salida/` y `panel/datos.json`.

## Actualizaciones

La lista «Datos por actualizar» de «Esta semana» y del panel avisa cuando el tipo de cambio tiene más de 6 meses, los
factores de costo más de 12 o la lista de precios del sitio más de 12. Lo que depende de quien mantiene el sistema y la
revisión anual están en [`docs/CONFIGURAR.md`](docs/CONFIGURAR.md) («Traspaso» y «Revisión anual»).


Dependabot propone una vez a la semana las versiones nuevas de Sveltia CMS, de las librerías de Python y de las
acciones de GitHub. Cada propuesta pasa por las pruebas antes de aceptarla; si nadie la acepta, todo sigue
funcionando con la versión probada.
