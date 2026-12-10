# Contrato B: Bot de WhatsApp 345 <-> Mesa

Estado al 9-dic-2026: **en producción** (Heroku v60). El restaurante de ensayo
"345 Pruebas" tiene el catálogo cargado y una clave; el restaurante real de 345
todavía no tiene catálogo ni clave. Ver la sección 8.

Mesa pasa a ser el único lugar donde viven los precios de venta y las
cotizaciones. El bot deja de llevar precios en su guion y en su Apps Script:
los lee de Mesa, y cada cotización que envía queda registrada en Mesa.

Fuente de los requisitos del bot: `bot_whatsapp/docs/integracion-mesa-requisitos.md`
(revisión del 26-nov, Apps Script v34, bot v12.14).

## 1. Qué se modeló

El cálculo de una cotización de asado cabía en `Quote` sin tocar su aritmética
(precio por persona, impoconsumo incluido, propina fuera del total, cargos como
líneas adicionales). Faltaba el catálogo que el bot debe leer y los datos de
origen. Lo nuevo:

| Pieza | Dónde | Para qué |
|---|---|---|
| `Package` | `quotes` | El paquete cerrado: código, nombre, qué incluye, precio por persona, mínimo de personas cobradas, descuento por niño |
| `QuoteRules` | `quotes` | Reglas de la casa: mínimo por persona en eventos del restaurante, forma de pago por defecto |
| `MenuItem.code` | `quotes` | Código estable. **Solo los ítems con código salen por la API**; la carta completa no |
| `MenuItem.on_request` | `quotes` | Se nombra pero no se cotiza: sin precio, no precio cero |
| `MenuItem.open_price` | `quotes` | El precio de lista es un punto de partida (flete fuera de la zona) |
| `Quote.source` | `quotes` | `manual` o `bot` |
| `ApiKey` | `integrations` | Clave por restaurante, guardada como hash |
| `BotQuote` | `integrations` | Lo que trae una cotización del bot: cliente en WhatsApp, lugar, niños, PDF, total declarado y total de Mesa, diferencias, y la petición completa |

De dónde sale cada número:

- **Precio que lee el bot:** `Package.price_per_guest` y `MenuItem.price`,
  precios de cotización con impuesto incluido. Nunca `Product.sale_price`, que
  es el del POS y se refresca con cada carga de ventas.
- **Barra de asado y carta son dos listas.** La barra del asado (Club 8.000) no
  es el precio de carta (11.000). En Mesa son dos `MenuItem` distintos; la
  carga inicial no toca el de la carta y, si el nombre choca, crea el del
  asado como "Mojito (asado)".
- **Costo:** solo dentro de Mesa, de `MenuItem.unit_cost` (que lee
  `Product.effective_cost`). La API **nunca devuelve costos ni márgenes**.
- **Sin costo es desconocido:** una cotización de paquete no tiene líneas de
  comida costeadas, así que Mesa la muestra con margen "sin costear", nunca
  100 %, y no cuenta como "bajo el mínimo".

Reglas que **siguen en el guion del bot** y Mesa no publica: municipios del
flete base, cuántos meseros o bartenders, anticipo mínimo, umbrales de
presupuesto (salen de los precios), alias con que se reconoce cada bebida.

## 2. Autenticación

- Una clave por restaurante y consumidor. Formato
  `mesa_<prefijo de 8>_<secreto>`; Mesa guarda **solo el SHA-256** y el prefijo.
  El secreto son 256 bits aleatorios, así que un hash rápido basta; se compara
  en tiempo constante.
- Se emite con `python manage.py create_api_key --restaurant <slug>`: la
  imprime **una sola vez** por la salida estándar, para llevarla directo a una
  credencial de n8n sin pasar por un chat ni un documento. No se puede volver a
  ver; si se pierde, se emite otra.
- Viaja en `Authorization: Bearer <clave>`. Nunca en la URL ni en el cuerpo, ni
  escrita dentro de un nodo de n8n (los respaldos copian el texto de los nodos).
- El restaurante sale de la clave, nunca de un campo de la petición.
- Revocar: fecha de revocación en el admin (`/admin/`), o `ApiKey.revoke()`.

| Código | Cuándo |
|---|---|
| `401` | Sin clave, clave inválida o revocada |
| `404` | El folio no es una cotización del bot de este restaurante |
| `405` | Método no admitido |
| `409` | El folio es de una cotización hecha a mano en Mesa |
| `422` | Cuerpo ilegible; trae `errores` por campo |

No hay límite de peticiones (`429`) todavía.

## 3. `GET /api/v1/catalogo`

```http
GET /api/v1/catalogo HTTP/1.1
Authorization: Bearer mesa_ab12cd34_...
If-None-Match: "3217d3db8323"
```

```json
{
  "version": "3217d3db8323",
  "restaurante": "Tres Cuatro Cinco",
  "moneda": "COP",
  "impuesto": {"nombre": "Impoconsumo", "tasa": 0.08, "incluido_en_precios": true},
  "propina": {"se_cobra": false, "texto": "voluntaria"},
  "forma_pago": "A definir",
  "eventos": {"minimo_por_persona": 150000},
  "paquetes": [
    {"codigo": "clasico", "tipo": "asado", "nombre": "Asado Clásico",
     "precio_por_persona": 130000, "incluye": "Una entrada (picada), ...",
     "minimo_personas": 12, "descuento_nino": 30000}
  ],
  "servicios": [
    {"codigo": "flete", "nombre": "Traslado de parrilla (Bogotá y municipios vecinos)",
     "precio": 550000, "solo_a_pedido": false, "precio_editable": true},
    {"codigo": "mesero", "nombre": "Mesero o bartender adicional",
     "precio": 300000, "solo_a_pedido": false, "precio_editable": false}
  ],
  "barra": [
    {"codigo": "club-colombia", "nombre": "Cerveza Club Colombia", "precio": 8000,
     "solo_a_pedido": false, "con_alcohol": true},
    {"codigo": "san-pellegrino", "nombre": "San Pellegrino", "precio": null,
     "solo_a_pedido": true, "con_alcohol": false}
  ],
  "adicionales": []
}
```

- `version` es una huella del contenido: cambia cuando cambia un precio y solo
  entonces. Va también como `ETag`; con `If-None-Match` igual responde `304`
  sin cuerpo. El bot guarda la última respuesta buena y cotiza con ella si Mesa
  no contesta.
- La barra es una lista abierta: sale toda bebida con código, así que crece al
  agregar ítems en Mesa sin tocar el contrato.
- `precio: null` con `solo_a_pedido: true`: el bot puede nombrarlo, no
  cotizarlo; consulta al equipo.
- `precio_editable: true`: el equipo puede cotizarlo a otro valor (flete fuera
  de la zona) sin que Mesa lo marque como diferencia.
- `adicionales`: cualquier otro ítem con código (vajilla, postre) cuando Miguel
  le ponga precio.
- Precios en pesos enteros, con impuesto incluido.

## 4. `PUT /api/v1/cotizaciones/<folio>`

Registra una cotización que el bot ya envió. **Idempotente por folio:** la
primera vez la crea (`201`); repetir el mismo folio la actualiza y responde
`200`, así un reintento nunca duplica.

### Asado

```json
{
  "tipo": "asado",
  "cliente": {"nombre": "Laura Gómez", "telefono": "+573001234567",
              "identificador": "CO.48213"},
  "fecha_evento": "2026-12-13",
  "lugar": "Chía, finca El Recreo",
  "personas": 15,
  "ninos": 3,
  "personas_cobradas": 15,
  "paquete": "clasico",
  "precio_por_persona": 130000,
  "precio_especial": false,
  "lineas": [
    {"codigo": "flete", "cantidad": 1, "precio_unitario": 550000},
    {"codigo": "mesero", "cantidad": 1, "precio_unitario": 300000},
    {"codigo": "club-colombia", "cantidad": 24, "precio_unitario": 8000}
  ],
  "total": 2902000,
  "forma_pago": "A definir",
  "pdf_url": "https://drive.google.com/file/d/.../view",
  "reemplaza_a": "CA-1041",
  "version_catalogo": "3217d3db8323",
  "enviada_en": "2026-11-24T16:40:05-05:00",
  "prueba": false
}
```

```json
{
  "folio": "CA-1042",
  "creada": true,
  "prueba": false,
  "origen": "bot",
  "url": "https://<mesa>/quotes/387/",
  "total_declarado": 2902000,
  "total_mesa": 2902000,
  "coincide": true,
  "diferencias": [],
  "avisos": []
}
```

Obligatorios: `tipo`, `personas`, `total`, y `paquete` (o, si Mesa no lo
conoce, `precio_por_persona`). Todo lo demás es opcional.

- **Mesa vuelve a calcular** con sus precios y guarda los dos totales. Si no
  coinciden **registra de todos modos** y responde `coincide: false` con el
  detalle, por ejemplo `{"campo": "precio_por_persona", "enviado": 140000,
  "mesa": 130000}`. El cliente ya recibió ese número: rechazarla dejaría una
  cotización real sin registro. En Mesa sale marcada "total distinto".
- `diferencias` es dinero que no cuadra. `avisos` es información que no rompe
  el cuadre: `precio_especial`, `codigo_desconocido`, `paquete_desconocido`,
  `platos_sin_enlazar`.
- `precio_especial: true` con un precio distinto al de lista: es un precio que
  aprobó el equipo, así que es el precio; queda como aviso, no como diferencia.
- El cliente se identifica por `cliente.identificador_whatsapp` (`+57...` o
  `CO.xxxxx`; `identificador` a secas también vale). `telefono` puede venir en
  `null`: uno de cada tres clientes no lo tiene.
- Lo que el bot no pueda desglosar viaja como una línea sin `codigo`, con
  `nombre` y un `precio_unitario` que puede ser negativo. El `total` es siempre
  el del PDF.
- El descuento de niños se resta también de un precio especial.
- `reemplaza_a`: el folio anterior del mismo cliente, cuando el bot lo sepa
  (emite folio nuevo cada vez que cambia el total).
- Una línea con `codigo` que Mesa no conoce se acepta si trae `nombre` y
  `precio_unitario`; queda como línea sin costo. Sin ellos, `422`.
- En Mesa queda como `Quote` de origen bot, `venue = grill`, precio por
  persona, sin propina, con líneas adicionales para el mínimo ("Minimo de 12
  personas", por la diferencia), los niños (cantidad por descuento negativo),
  y cada cargo. El ejemplo: 15 x 130.000 - 3 x 30.000 + 550.000 + 300.000 +
  24 x 8.000 = 2.902.000.
- `prueba: true` valida y calcula, responde igual, y **no guarda nada**. Sirve
  con cualquier folio, también `CA-PRUEBA`.
- La petición completa se conserva tal como llegó, así que cualquier otro
  campo que mande el bot (presupuesto del cliente, conversación de Chatwoot,
  si el PDF se entregó) no se pierde aunque no tenga columna.

### Evento en el restaurante

Mismo endpoint y misma idempotencia. El bot arma el menú con su propio armador
(corregido el 26-nov) y Mesa lo registra: **el contrato no expone ni depende
del `compose()` de Mesa.**

```json
{
  "tipo": "evento",
  "cliente": {"nombre": "Andrés Ruiz", "identificador": "+573109876543"},
  "fecha_evento": "2026-12-18",
  "horario": "19:30",
  "ocasion": "Cena de fin de año",
  "personas": 20,
  "formato": "sentados",
  "alcohol": true,
  "presupuesto_por_persona": 180000,
  "precio_por_persona": 180000,
  "menu_fijo": false,
  "bebidas_pp": 2,
  "menu": [
    {"seccion": "Entradas", "nombre": "Croquetas de lomo ahumado", "cantidad": 5},
    {"seccion": "Fuertes", "nombre": "Ribeye", "cantidad": 20}
  ],
  "lineas": [
    {"nombre": "Apertura en lunes", "cantidad": 1, "precio_unitario": 800000}
  ],
  "total": 4400000,
  "pdf_url": "https://drive.google.com/file/d/.../view"
}
```

- Obligatorios: `tipo`, `personas`, `precio_por_persona`, `total`.
- Queda con `venue = in_house`, precio por persona, y cada renglón de `menu`
  como línea de comida con su cantidad.
- Mesa no vuelve a armar el menú ni discute el precio. Comprueba `total =
  precio_por_persona x personas + lineas` y que el precio no baje del mínimo
  publicado; por debajo es una diferencia, salvo `menu_fijo` (lo dictó el
  equipo), `precio_aprobado_equipo` o `precio_especial`.
- `menu[].precio_unitario` puede venir en `null` (el Apps Script no da precio
  por plato): la línea toma el precio del ítem de Mesa si enlaza, y cero si no.
  No afecta el total, que sale del precio por persona.
- `lineas` son cargos por encima del precio por persona: ahí va el costo
  adicional de un evento en lunes, con el valor que defina el equipo.
- Cada renglón se enlaza **por nombre** con un `MenuItem` de Mesa y de ahí toma
  su costo. Los platos del bot salen de su copia del catálogo del 11-nov, no de
  Mesa, así que algunos no enlazarán: vuelven en el aviso `platos_sin_enlazar`
  y la cotización queda con margen "sin costear". No se comparó todavía la
  carta del bot con la de Mesa; ese aviso es la forma de medirlo.
- `formato`, `horario`, `alcohol`, `menu_fijo`, `bebidas_pp` y los demás se
  conservan con la petición.

### `GET /api/v1/cotizaciones/<folio>`

Devuelve la misma respuesta del `PUT` para una cotización del bot ya
registrada. `404` si el folio no existe, es de otro restaurante o es una
cotización hecha a mano.

## 5. Numeración

**Construido, paso 1 (transición):** el bot conserva su contador (CA-1001 en
adelante) y registra por `PUT` con su folio. La numeración manual de Mesa
(`_next_number`) **ignora las cotizaciones de origen bot**, así que sigue
CA-119, CA-120... Sin eso, la primera cotización del bot habría mandado la
siguiente manual a CA-10xx, encima del contador del bot.

**Paso 2: bloque reservado.** Miguel lo eligió el 9-dic ("Bloque reservado").
**En producción desde el release v61** (US62, PR 206) y **sin activar**: hasta que se corra `start_folio_sequence` todo sigue como en el
paso 1. El lado del bot lo cambia la conversación principal del bot.

```http
POST /api/v1/folios/bloque
{"cantidad": 50}
```

```json
{"desde": "CA-1200", "hasta": "CA-1249"}
```

- Mesa lleva la única secuencia: un contador por restaurante, con bloqueo de
  fila. Una cotización manual toma el siguiente número; un bloque aparta N
  consecutivos de una vez. Ni una manual ni otro bloque los vuelven a usar.
- Se activa una vez, a mano: `python manage.py start_folio_sequence
  --restaurant <slug> --bot-last <último folio del bot> [--dry-run]`. El
  contador arranca por encima de ese número y de todo folio que Mesa ya tenga,
  el que sea mayor. Desde ahí las manuales dejan de ir en CA-12x y siguen la
  secuencia común: eso lo ve Miguel en sus cotizaciones a mano.
- Antes de activarla, `POST /api/v1/folios/bloque` responde `409`.
- El `PUT` acepta cualquier folio de un bloque apartado y los folios viejos del
  bot. Un folio fuera de todo bloque y posterior al salto se rechaza.
- Sin idempotencia: si la respuesta se pierde, ese bloque queda como hueco.
- `GET /api/v1/folios/faltantes`: folios del bot que no llegaron a registrarse.
  Por cada bloque, los números sin registrar; y aparte, los huecos de la serie
  propia del bot de antes de activar (sin contar folios de cotizaciones
  manuales). Es la forma que tiene el bot de detectar una cotización perdida.

```json
{
  "secuencia_unica": true,
  "inicio_secuencia": "CA-1166",
  "bloques": [
    {"desde": "CA-1167", "hasta": "CA-1216",
     "sin_registrar": ["CA-1170"], "cantidad_sin_registrar": 1}
  ],
  "serie_propia_del_bot": {"desde": "CA-1001", "hasta": "CA-1166",
                           "sin_registrar": ["CA-1034"], "cantidad_sin_registrar": 1}
}
```
- Bloques de 50; el bot pide el siguiente cuando le quedan menos de 30.
  `cantidad` con tope de 100, para que un error no gaste mil folios.
- Cada bloque empieza por encima de todo lo emitido antes, manual o bot: el
  contador de Mesa solo sube. El bot igual rechaza un bloque que empiece en o
  por debajo del último folio que ya entregó, como defensa propia.
- **Serie de contingencia `CA-C<n>`, como último recurso** (Miguel: "Necesitamos
  siempre enviar PDF"). Si el bloque se agota con Mesa caída, el Apps Script
  numera `CA-C1`, `CA-C2`... y el PDF sale igual. El `PUT` acepta esos folios
  cuando Mesa vuelve; ya los acepta hoy (el formato de folio admite letras) y no
  chocan con la numeración manual, que solo cuenta folios numéricos. El informe
  de faltantes no los cuenta: no son consecutivos de Mesa.

## 6. Cómo se cargan y se cambian los precios

- Carga inicial: `python manage.py load_bot_catalog --restaurant <slug>
  [--dry-run]`, desde `quotes/data/bot_catalog_345.json`. Los valores de ese
  archivo salen del inventario del bot del 26-nov y **Miguel los revisa antes
  de cargarlos en producción**. Se puede correr de nuevo: todo se busca por
  código y nada se duplica.
- Cambiar un precio después: hoy, en el admin de Django (`Packages`, o el ítem
  en la página de menú de cotizaciones). Una página propia para paquetes queda
  como historia siguiente.
- Los ítems de la barra no tienen producto enlazado todavía, así que no tienen
  costo; se enlazan en la página de menú como cualquier otro.

## 7. Lo que no entra en esta versión

- Página en Mesa para emitir y revocar claves y para editar paquetes (hoy:
  comando y admin).
- Estado de la cotización (enviada, confirmada, perdida) y pantalla de
  seguimiento.
- Composición de cada paquete, para que una cotización de asado tenga costo y
  margen.
- Un solo armador de eventos: el del bot quedó corregido, el `compose()` de
  Mesa sigue con la lógica anterior. Es decisión de Miguel y, si va en Mesa,
  trabajo de "Proyecto mesa".
- Regla de meseros y bartenders: sigue en el guion del bot.
- Límite de peticiones.

## 8. Qué falta para producción

Hecho el 9-dic, con el sí de Miguel en cada paso:

- PR 202 fusionado y desplegado (release v59, respaldo b009, migraciones
  `quotes 0011` e `integrations 0001`).
- PR 203 fusionado y desplegado (release v60, respaldo b010, sin migraciones):
  lee los nombres de campo que usa el bot.
- Restaurante **"345 Pruebas"** (`345-pruebas`) creado en producción, con el
  catálogo de `quotes/data/bot_catalog_345.json` cargado.
- Clave de ensayo emitida para él. Está **solo** en
  `bot_whatsapp/.secrets/mesa_clave_prueba.txt` (permisos 600); Mesa guarda su
  hash. No está en ningún chat ni documento.
- Ensayo real en producción con esa clave: catálogo leído (`304` con el mismo
  `ETag`), `CA-PRUEBA` con `prueba: true` sin guardar, guardado (`201`),
  repetido (`200`) y leído de vuelta, con el total de Mesa igual al del bot.
  `CA-PRUEBA` queda guardada en "345 Pruebas"; el bot la puede sobrescribir.

Pendiente, cada punto con su propio sí de Miguel:

1. Revisar los precios de `quotes/data/bot_catalog_345.json` y cargarlos en el
   restaurante real (`tres-cuatro-cinco`).
2. Emitir la clave real de 345 cuando el bot esté probado sobre copias.
3. El día que el bot cambie a bloques, activar la secuencia con el último
   folio del bot: primero en `345-pruebas`, luego en `tres-cuatro-cinco`.

US62 desplegado el 9-dic (release v61, respaldo b011, migración
`quotes 0012`). Verificado en producción con la clave de ensayo: el bloque
responde `409` (secuencia sin activar) y el informe de faltantes responde.

Secuencia **activada en "345 Pruebas"** el 9-dic, con el sí de Miguel, desde
**CA-9001** (`--bot-last 9000`). Arranca tan arriba a propósito: así los folios
de ensayo se reconocen a simple vista y ningún bloque de prueba puede quedar
por debajo del contador real del bot. No toca a 345 real, que sigue sin
activar. Verificado en producción: bloque de 1 (`CA-9001`), registrado (`201`),
un folio fuera de bloque rechazado (`422`), `CA-C1` aceptado, y el informe de
faltantes pasó de 1 a 0. Quedan en "345 Pruebas" las cotizaciones `CA-PRUEBA`
y `CA-9001`, ambas de ensayo.
