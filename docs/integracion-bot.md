# Contrato B: Bot de WhatsApp 345 <-> Mesa

Estado: **BORRADOR, pendiente del visto bueno de Miguel.** Nada de esto existe
todavía en código. Fecha: 24-nov-2026.

Mesa pasa a ser el único lugar donde viven los precios de venta y las
cotizaciones. El bot deja de llevar precios en su prompt y en su Apps Script:
los lee de Mesa, y cada cotización que envía queda registrada en Mesa.

## 1. Qué cabe hoy en `quotes` y qué falta

Revisado sobre `main` (`4a2d823`).

| Lo que cotiza el bot | En el modelo actual | Veredicto |
|---|---|---|
| Precio por persona del paquete | `Quote.pricing_mode = per_guest` + `price_per_guest`, `venue = grill` | Cabe |
| Impoconsumo 8 % ya incluido, sin sumarlo | `TAX_RATE`, `Quote.tax_included` | Cabe, misma regla |
| Propina voluntaria, fuera del total | `Quote.charges_tip = False` | Cabe |
| Flete (550.000 o valor a medida) | Línea `add_on` de curso `service`; puede venir de un `MenuItem` de servicio | Cabe |
| Mesero o bartender extra (300.000 c/u) | Igual: línea `add_on` con cantidad | Cabe |
| Barra (cerveza, cocteles por unidad) | Líneas `add_on` enlazadas a `MenuItem` de curso `alcohol`, que ya traen costo | Cabe |
| Descuento de niños (30.000 menos c/u) | Línea `add_on` con precio negativo (la vista ya trata un valor negativo como descuento) | Cabe como línea, pero la regla no está en ningún lado |
| Mínimo de 12 personas cobradas | Solo como línea de ajuste; no hay "personas cobradas" distinto de `guests` | Cabe como línea, la regla no existe |
| **El paquete en sí** (Clásico, Premium, Experiencia: nombre, precio, qué incluye, mínimo, descuento de niños) | No existe. `MenuItem` es un plato o servicio suelto; `compose()` arma menús desde un presupuesto, no vende paquetes cerrados | **Falta modelar** |
| Identificador estable para que el bot pida "flete" o "club-colombia" | `MenuItem` solo es único por nombre; un cambio de nombre rompería al bot | **Falta** un código |
| Origen, teléfono, lugar, enlace al PDF, estado | `Quote` no tiene ninguno | **Faltan** campos |
| Margen de una cotización de paquete | Una cotización sin líneas de comida reporta margen desconocido | Falta (historia posterior: composición del paquete) |

Conclusión: el cálculo de una cotización de asado **cabe sin tocar la
aritmética de `Quote`**. Lo que falta es el catálogo que el bot debe leer
(paquetes y sus reglas), un código estable por ítem, y los datos de origen de
la cotización.

### Modelo propuesto

- `quotes.Package`: `restaurant`, `code` (slug, único por restaurante), `name`,
  `description` (lo que incluye, texto para el cliente), `price_per_guest`,
  `minimum_guests`, `child_discount`, `venue`, `is_active`.
- `MenuItem.code`: slug opcional, único por restaurante cuando existe. **Solo
  los ítems con código se publican al bot**, así la carta completa (unos 180
  ítems) no sale por la API: hoy serían flete, mesero y las siete bebidas de barra.
- `Quote`: `source` (`manual` | `bot`), `client_phone`, `place`, `children`,
  `package` (FK opcional), `external_pdf_url`, `status` (`sent` | `confirmed` |
  `lost`), `declared_total` (lo que el bot le dijo al cliente).
- App nueva `integrations`: `ApiKey` y las vistas de la API. Va en app propia
  para no cruzarse con las migraciones de `tenants` que mueve "Proyecto mesa".

### De dónde salen precio, costo y margen

Aviso de "Proyecto mesa" tras US47 y US48 (fusionadas el 24-nov, posteriores a
la revisión de arriba; hay que traer `main` a la rama antes de escribir código):

- **Precio que lee el bot:** siempre el precio de cotización, `Package.
  price_per_guest` y `MenuItem.price`. Nunca `Product.sale_price`, que es el
  precio del POS y ahora se refresca con cada carga de ventas.
- **Costo (solo dentro de Mesa, nunca en la API):** `MenuItem.unit_cost`, que
  ya lee `Product.effective_cost` (la receta completa si existe; si no, el
  costo de Soft). `Product.cost_price` a secas ya no es el costo real.
- **Sin costo es desconocido, no cero ni 100 %:** `effective_cost`,
  `unit_cost` y ahora también `Product.margin_pct` pueden ser `None`. Una
  cotización del bot sin líneas costeadas se muestra en Mesa con margen
  "desconocido" y no entra en el conteo de cotizaciones bajo el mínimo. El
  código de la API no hace aritmética con un costo sin comprobar antes que
  existe.

### Eventos en el restaurante

Según "ChatBot Whatsapp 345" (26-nov): Miguel descartó los menús fijos de
evento y pidió corregir el armador por presupuesto del bot; ya está corregido y
desplegado allá, y el bot volvió a cotizar eventos. Mínimo de este año: 150.000
por persona. El `compose()` de Mesa sigue con la lógica anterior; este contrato
no lo toca. Lo que queda fijado aquí:

- El contrato B **no expone `compose()`** ni ningún armado por presupuesto, y
  no depende de él: el bot arma el menú con su propio armador y Mesa lo
  registra.
- Registrar una cotización de evento es un caso normal del `PUT` (sección 4),
  no uno transitorio: precio por persona aprobado y menú con cantidades.
- El catálogo publica el mínimo por persona de eventos, para que ese número
  también viva en Mesa. No publica la carta de eventos: el bot sigue con la
  suya mientras haya dos armadores (decisión 6).
- `Package` conserva `venue`, así que un menú fijo cabría como paquete si algún
  día se quisiera; hoy no se usa para eventos.

Sobre los datos del bot hay dos cosas que Mesa no puede resolver sola y quedan
como preguntas (sección 7): los precios vigentes (el Apps Script en disco dice
140.000 / 220.000; lo vigente según el estado del bot es 130.000 / 210.000 /
300.000) y la regla de meseros (el prompt dice en un sitio uno por cada 15
invitados y en otro un bartender por cada 50).

## 2. Autenticación

- Una clave por restaurante y por consumidor (`ApiKey`: restaurante, nombre
  "Bot WhatsApp", prefijo visible, hash, creada, último uso, revocada).
- Formato `mesa_<prefijo de 8>_<secreto de 32 bytes>`. Mesa guarda **solo el
  SHA-256** del valor completo y el prefijo; la clave se muestra una única vez,
  al crearla en `/settings/`. Con un secreto aleatorio de 256 bits un hash
  rápido es suficiente; se compara en tiempo constante.
- Viaja en `Authorization: Bearer <clave>`, nunca en la URL ni en el cuerpo.
  Solo HTTPS.
- El restaurante sale de la clave, **nunca** de un campo de la petición.
- Revocar es marcar `revoked_at`; rotar es crear otra y revocar la anterior.
- La API **nunca devuelve costos ni márgenes**: el bot conversa con clientes y
  lo que no recibe no lo puede filtrar.
- Errores: `401` sin clave o clave inválida o revocada; `403` clave válida sin
  permiso; `422` cuerpo inválido (con `errores` por campo); `409` conflicto de
  folio; `429` exceso de peticiones.

Sin DRF: son tres vistas JSON, del mismo estilo que los endpoints de gráficas
de `analytics/views.py`. Se reconsidera si la API crece.

## 3. `GET /api/v1/catalogo`

Precios y reglas con los que el bot cotiza. Trae `ETag`; el bot guarda la
última respuesta buena y la usa si Mesa no contesta (el bot no puede quedarse
sin cotizar).

```http
GET /api/v1/catalogo HTTP/1.1
Host: <mesa>
Authorization: Bearer mesa_ab12cd34_...
If-None-Match: "c41f9e"
```

```json
{
  "version": "c41f9e",
  "actualizado": "2026-11-24T15:02:11-05:00",
  "restaurante": "Tres Cuatro Cinco",
  "moneda": "COP",
  "impuesto": {"nombre": "Impoconsumo", "tasa": 0.08, "incluido_en_precios": true},
  "propina": {"se_cobra": false, "texto": "voluntaria"},
  "forma_pago": "A definir",
  "eventos": {"minimo_por_persona": 150000},
  "paquetes": [
    {
      "codigo": "clasico",
      "tipo": "asado",
      "nombre": "Clásico",
      "precio_por_persona": 130000,
      "incluye": "Una entrada, un corte, acompañamientos, parrillero.",
      "minimo_personas": 12,
      "descuento_nino": 30000
    },
    {"codigo": "premium", "nombre": "Premium", "precio_por_persona": 210000,
     "incluye": "...", "minimo_personas": 12, "descuento_nino": 30000},
    {"codigo": "experiencia", "nombre": "Experiencia", "precio_por_persona": 300000,
     "incluye": "...", "minimo_personas": 12, "descuento_nino": 30000}
  ],
  "servicios": [
    {"codigo": "flete", "nombre": "Flete Bogotá y municipios vecinos",
     "precio": 550000, "precio_editable": true},
    {"codigo": "mesero", "nombre": "Mesero o bartender adicional",
     "precio": 300000, "precio_editable": false}
  ],
  "barra": [
    {"codigo": "club-colombia", "nombre": "Club Colombia", "precio": 8000},
    {"codigo": "stella", "nombre": "Stella Artois", "precio": 9000},
    {"codigo": "mojito", "nombre": "Mojito", "precio": 25000},
    {"codigo": "coca-cola", "nombre": "Coca-Cola", "precio": 6000,
     "con_alcohol": false},
    {"codigo": "san-pellegrino", "nombre": "San Pellegrino", "precio": null,
     "solo_a_pedido": true, "con_alcohol": false}
  ]
}
```

`304 Not Modified` cuando el `ETag` coincide. `precio_editable` marca lo que
el equipo puede cotizar a otro valor (el flete fuera de la zona).

La barra es una lista abierta: sale todo `MenuItem` de bebidas que tenga
código, así que crece al agregar ítems en Mesa, sin tocar el contrato ni el
bot. `con_alcohol` sale del curso del ítem (`alcohol` o `soft`). Un producto
**solo a pedido** se publica con `precio: null` y `solo_a_pedido: true`: el bot
puede nombrarlo, no cotizarlo, y consulta al equipo. En Mesa es una marca nueva
en el ítem (`MenuItem.on_request`), no un precio en cero, porque un cero se
cotizaría como gratis.

Los valores del ejemplo son los que el bot tiene hoy como vigentes; los reales
serán los que Miguel cargue en Mesa.

## 4. `PUT /api/v1/cotizaciones/<folio>`

Registra una cotización que el bot ya calculó. **Idempotente por folio**: la
primera llamada la crea (`201`), repetirla con el mismo folio la actualiza y
devuelve lo mismo (`200`), así un reintento de n8n nunca duplica. Si el folio
ya pertenece a una cotización hecha a mano en Mesa, responde `409` y no toca
nada.

```http
PUT /api/v1/cotizaciones/CA-1042 HTTP/1.1
Authorization: Bearer mesa_ab12cd34_...
Content-Type: application/json
```

```json
{
  "tipo": "asado",
  "cliente": {"nombre": "Laura Gómez", "telefono": "+573001234567"},
  "fecha_evento": "2026-12-13",
  "lugar": "Chía, finca El Recreo",
  "personas": 15,
  "ninos": 3,
  "personas_cobradas": 15,
  "paquete": "clasico",
  "precio_por_persona": 130000,
  "lineas": [
    {"codigo": "flete", "cantidad": 1, "precio_unitario": 550000},
    {"codigo": "mesero", "cantidad": 1, "precio_unitario": 300000},
    {"codigo": "club-colombia", "cantidad": 24, "precio_unitario": 8000}
  ],
  "total": 2902000,
  "forma_pago": "A definir",
  "pdf_url": "https://drive.google.com/file/d/.../view",
  "version_catalogo": "c41f9e",
  "enviada_en": "2026-11-24T16:40:05-05:00",
  "prueba": false
}
```

```json
{
  "folio": "CA-1042",
  "creada": true,
  "origen": "bot",
  "estado": "enviada",
  "url": "https://<mesa>/quotes/387/",
  "total_declarado": 2902000,
  "total_mesa": 2902000,
  "coincide": true,
  "diferencias": []
}
```

Reglas:

- Mesa **vuelve a calcular** con sus propios precios y guarda los dos totales.
  Si no coinciden, **registra de todos modos** (el cliente ya recibió ese
  número) y devuelve `coincide: false` con el detalle, por ejemplo
  `{"campo": "precio_por_persona", "enviado": 140000, "mesa": 130000}`. Esas
  cotizaciones salen marcadas en la lista de Mesa. Rechazarlas dejaría una
  cotización real sin registro.
- En Mesa queda como `Quote` con `source = bot`, `venue = grill`, precio por
  persona, sin propina, y como líneas adicionales: flete, meseros, barra,
  "Niños" (cantidad x descuento negativo) y, si aplica, "Mínimo de N personas"
  por la diferencia. El ejemplo: 15 x 130.000 - 3 x 30.000 + 550.000 + 300.000
  + 24 x 8.000 = 2.902.000 (impoconsumo contenido: 214.963).
- Una línea con `codigo` desconocido se acepta si trae `nombre` (queda como
  línea escrita a mano, sin costo) y aparece en `diferencias`.
- `tipo: "evento"`: ver "Cotización de evento" más abajo.
- `prueba: true` valida y calcula, responde igual, y **no guarda nada** (mismo
  sentido que el modo prueba del Apps Script).
- `telefono` en formato internacional. Es dato personal: solo lo ve el
  restaurante dueño de la clave.

### Cotización de evento

Mismo endpoint, misma idempotencia. En lugar de `paquete` y `lineas` lleva el
precio por persona que aprobó el equipo y el menú con cantidades:

```json
{
  "tipo": "evento",
  "cliente": {"nombre": "Andrés Ruiz", "telefono": "+573109876543"},
  "fecha_evento": "2026-12-18",
  "horario": "19:30",
  "ocasion": "Cena de fin de año",
  "personas": 20,
  "formato": "sentados",
  "alcohol": true,
  "presupuesto_por_persona": 180000,
  "precio_por_persona": 180000,
  "menu": [
    {"seccion": "Entradas", "nombre": "Croquetas de lomo ahumado (4 und)",
     "cantidad": 5, "precio_unitario": 38000},
    {"seccion": "Fuertes", "nombre": "Ribeye", "cantidad": 20,
     "precio_unitario": 98000}
  ],
  "total": 3600000,
  "pdf_url": "https://drive.google.com/file/d/.../view",
  "enviada_en": "2026-11-26T11:15:00-05:00"
}
```

- Queda como `Quote` con `venue = in_house`, precio por persona, sin propina, y
  cada renglón de `menu` como línea de comida con su cantidad.
- Mesa **no vuelve a armar el menú** ni discute el precio por persona: es un
  precio aprobado por el equipo. Solo comprueba `total = precio_por_persona x
  personas` y que el precio no baje del mínimo publicado; lo que no cuadre va a
  `diferencias` y la cotización se registra igual.
- Campos opcionales que el bot ya maneja y Mesa guarda tal cual: `menu_fijo`
  (el menú lo dictó Miguel, no el armador) y `bebidas_pp` (bebidas por
  persona). Su tipo y sentido exactos se toman del inventario del bot cuando lo
  entregue; el contrato solo se compromete a aceptarlos y conservarlos.
- Admite `lineas`, igual que un asado, para cargos por encima del precio por
  persona: es donde va el **costo adicional de un evento en lunes**, con el
  valor que defina el equipo (`{"nombre": "Apertura en lunes", "cantidad": 1,
  "precio_unitario": ...}`). El total a comprobar pasa a ser precio por
  personas más esas líneas.
- Los platos salen hoy de la copia del catálogo que lleva el bot (del 11-nov),
  no de Mesa: por eso el enlace de abajo es por nombre y puede fallar.
- Cada renglón se enlaza por nombre con un `MenuItem` de Mesa cuando coincide,
  y de ahí toma su costo. Si no coincide queda como línea escrita a mano, sin
  costo, y el margen de esa cotización es "desconocido" (nunca 100 %). Los
  nombres que no enlazaron vuelven en `diferencias`, que es la forma de ver
  cuánto se separan la carta del bot y la de Mesa.

`GET /api/v1/cotizaciones/<folio>` devuelve lo mismo que la respuesta del
`PUT`, más `estado` actualizado, para que el bot sepa si una cotización ya fue
confirmada o perdida.

## 5. Numeración

Hoy `_next_number` en `quotes/views.py` toma el mayor `CA-<n>` del restaurante
y suma uno (empieza en CA-119). El bot lleva su propio contador desde CA-1001.
**Riesgo concreto si no se hace nada:** en cuanto Mesa registre la primera
cotización del bot, la siguiente cotización hecha a mano en Mesa saltaría a
CA-10xx y chocaría con el contador del bot. Hay que resolverlo antes de
registrar la primera.

| Opción | Cómo | A favor | En contra |
|---|---|---|---|
| A. Una sola secuencia que emite Mesa | `POST /api/v1/folios` reserva el siguiente número; el bot arma el PDF con él y luego hace el `PUT` | Un solo contador, un solo lugar; es lo que pide la decisión de fondo | El bot depende de Mesa para numerar: necesita serie de contingencia |
| B. Dos rangos para siempre | Mesa sigue por debajo de 1000, el bot desde 1001; Mesa solo valida que no se repita | No cambia el bot, sin dependencia | Dos contadores; Mesa llega a 1000 algún día; no es "una numeración" |
| C. Prefijo por canal | `CA-` manual, `CB-` bot | Nunca chocan, se ve el origen | Cambia el folio que ve el cliente; siguen siendo dos series |

**Recomendación: A, en dos pasos.**

1. *Transición (con la primera versión del registro):* el bot conserva su
   contador y registra por `PUT`. Mesa cambia `_next_number` por un contador
   propio en el restaurante que **ignora las cotizaciones de origen bot**, así
   las manuales siguen CA-119, CA-120... sin chocar. En la práctica es la
   opción B, sin riesgo para el bot en producción.
2. *Unificación:* se activa `POST /api/v1/folios`. El contador de Mesa salta
   por encima del último folio del bot y desde ahí todos (manuales y bot) salen
   de la misma secuencia, con bloqueo de fila para que dos peticiones
   simultáneas no reciban el mismo número. Si Mesa no responde, el bot usa una
   serie de contingencia `CA-C<n>` y la registra después con el mismo `PUT`.

```http
POST /api/v1/folios HTTP/1.1
Authorization: Bearer mesa_ab12cd34_...
```

```json
{"folio": "CA-1108"}
```

Un folio reservado que no llega a registrarse deja un hueco. Hoy el bot ya los
deja (consume el número antes de crear el PDF), así que no empeora nada.

## 6. Plan de historias

Cada una en su rama con PR, pruebas y `Closes #N`; ninguna llega a producción
sin visto bueno.

1. **Claves de API por restaurante.** App `integrations`, `ApiKey` con hash,
   crear y revocar desde `/settings/`, decorador de autenticación. Pruebas:
   clave válida, inválida, revocada, aislamiento entre restaurantes.
2. **Paquetes y catálogo para el bot.** `Package`, `MenuItem.code`, página para
   editar paquetes, carga inicial de 345, `GET /api/v1/catalogo` con `ETag`.
3. **Registro de cotizaciones del bot.** Campos nuevos de `Quote`, `PUT` y
   `GET` de cotizaciones, recálculo y marca de diferencias, numeración manual
   que ignora al bot, origen/teléfono/PDF visibles en la lista y el detalle.
4. **Clave de prueba y ensayo.** Restaurante "345 Pruebas" en producción con
   su clave, para que el chat del bot lea precios y registre una cotización de
   ensayo sin ensuciar los datos reales. Despliegue.
5. **Numeración única** (`POST /api/v1/folios`), cuando el registro esté
   estable.
6. *Después:* pantalla de seguimiento (enviada, confirmada, perdida);
   composición de cada paquete para que una cotización del bot tenga costo y
   margen; un solo armador de eventos, si Miguel lo decide (decisión 6).

Las historias 2 y 3 tocan `quotes/models.py` (una migración cada una). Para no
pisarse con "Proyecto mesa", conviene avisarle antes de abrir cada PR y
fusionarlos rápido.

## 7. Decisiones que necesita Miguel

Para conectar el bot con Mesa falta: estas decisiones, construir la puerta de
entrada (historias 1 a 4) y conectar el bot sobre una copia. Las cinco primeras
son las que destraban la construcción.

1. **Numeración:** ¿una sola secuencia emitida por Mesa, en dos pasos?
   (recomendado; sección 5)
2. **Precios en Mesa:** ¿los paquetes, el flete, el mesero y la barra pasan a
   cambiarse solo en Mesa, cargados con los valores que el bot usa hoy?
3. **Total que no coincide con el de Mesa:** ¿registrar y marcar
   (recomendado) o rechazar?
4. **PDF:** ¿lo sigue generando el bot por ahora y Mesa guarda el enlace?
   (recomendado)
5. **Ensayo:** ¿un restaurante "345 Pruebas" aparte en producción para la clave
   de prueba? (recomendado)

Sin urgencia, no bloquean:

6. **Regla de meseros:** el prompt del bot dice uno por cada 15 invitados en un
   sitio y un bartender por cada 50 en otro. ¿Cuál publica Mesa, o queda a
   criterio del bot como hoy?
7. **Dos armadores de eventos:** el del bot quedó corregido; el de Mesa
   (`compose()`) sigue con la lógica anterior. ¿Llevar las correcciones a Mesa
   (trabajo de "Proyecto mesa"), que Mesa sea más adelante el único armador, o
   dejarlos separados?
