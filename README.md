# Examen tercer parcial: auditoría del dashboard financiero

Proyecto base corregido: aislamiento entre empresas, serie financiera, idempotencia
y respuestas fuera de orden en el dashboard.

## 1. Ejecución

**Requisitos:** Python 3.10 o superior (usé **Python 3.12.16**) y Git. No hace falta
base de datos, Docker ni variables de ambiente: los datos viven en memoria
(`app/store.py`).

> En mi Mac, `python3` es 3.15 y algunas dependencias todavía no tienen paquete
> para esa versión, así que creé el ambiente con `python3.12`. Si `python3 --version`
> da 3.10–3.13, el comando de abajo funciona tal cual.

```bash
git clone https://github.com/epinki07/examen-parcial-3.git
cd examen-parcial-3
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -r requirements.txt
```

Iniciar la aplicación:

```bash
uvicorn app.main:app --reload
```

- Dashboard: <http://127.0.0.1:8000> (si el puerto está ocupado: `--port 8001`).
- GraphiQL: <http://127.0.0.1:8000/graphql>. En el panel *Headers* agregar
  `{ "Authorization": "Bearer admin-empresa-a" }`. Hay ejemplos en `operaciones.graphql`.

Sesiones de demostración (son identificadores ficticios del almacén en memoria,
no secretos):

| Token | Permisos | Empresa |
|---|---|---|
| `admin-empresa-a` | accounts.read, transactions.read, transactions.write | A |
| `consulta-empresa-a` | accounts.read, transactions.read | A |
| `admin-empresa-b` | los tres | B |
| `sin-lectura-empresa-a` | ninguno | A |

Pruebas:

```bash
pytest
```

Resultado esperado: **15 passed**, 0 fallidas, 0 omitidas. El aviso de deprecación de
Starlette/HTTPX no cuenta como falla.

El servidor conserva los movimientos creados con **Ejecutar doble envío** hasta que
se reinicia.

## 2. Diagnóstico inicial (TODO 0)

Primero ejecuté `pytest` sin cambiar nada: **4 passed, 8 failed, 3 skipped**, igual
que el enunciado. Después reproduje cada síntoma con peticiones GraphQL directas
y con el dashboard.

| # | Síntoma reproducido | Evidencia | Hipótesis inicial |
|---|---|---|---|
| 1 | Saldo y días incorrectos | Banco del 1 al 7 de nov devolvió `openingBalance 1000.00`, `closingBalance 11249.00` y solo 4 puntos (01, 02, 03 y 04) | `build_financial_series` no suma lo anterior a `fromDate` al saldo inicial, incluye el movimiento inactivo de 9,999 y solo agrupa los días con movimientos |
| 2 | Empresa A ve una cuenta de Empresa B | Con `admin-empresa-a`, `account-b-private` devolvió `accountName "Cuenta privada B"` y saldo `7500.00` | `get_account_for_session` solo revisa que la cuenta exista, no la empresa ni si está activa |
| 3 | Misma llave, dos movimientos | Dos `createTransaction` con la llave `k1` devolvieron `tx-100` y `tx-101` | `Store.create_transaction` ignora `idempotency_key` |
| 4 | La respuesta lenta pisa a la reciente | Pedí 1–7 nov con 1.2 s y luego 4–7 nov sin retraso: la etiqueta mostró `2026-11-04 — 2026-11-07` y al llegar la lenta volvió a `2026-11-01 — 2026-11-07` | `loadSeries` pinta cualquier respuesta que llegue, sin saber si sigue siendo la última |

**Orden de trabajo:** 1) aislamiento (es un problema de seguridad y además
`build_financial_series` y `create_transaction` dependen de esa función);
2) serie financiera; 3) idempotencia; 4) dashboard; 5) pruebas propias; 6) README.
Las hipótesis se confirmaron: no tuve que corregir ninguna.

## 3. Diagnóstico y decisiones por TODO

### TODO 1: Aislamiento entre empresas (`app/services.py`)

- **Causa:** `get_account_for_session` solo rechazaba cuentas inexistentes.
- **Solución:** después de `require_permission(session, "accounts.read")`, una sola
  condición rechaza la cuenta inexistente, inactiva o de otra empresa con el mismo
  `ValidationError("Cuenta no disponible")`. La empresa sale siempre de la sesión.
  Como `create_transaction` también pasa por esta función, la regla protege tanto
  consultas como mutaciones.
- **Alternativa descartada:** mensajes distintos ("cuenta inactiva", "no pertenece
  a tu empresa"). Ayudan a depurar, pero revelan que la cuenta existe y permiten
  enumerar identificadores ajenos.
- **Evidencia:** `test_foreign_account_is_not_visible`,
  `test_inactive_account_is_not_available`, `test_company_owner_can_read_its_account`
  y mi prueba `test_company_a_cannot_write_into_company_b_account` (la mutación
  hacia B falla y no agrega ninguna fila).

### TODO 2: Serie financiera (`app/services.py`)

- **Causa:** tres defectos: (a) `openingBalance` era solo el saldo base; (b) no se
  filtraba `is_active`; (c) la serie recorría `sorted(by_day)`, es decir, solo
  los días con movimientos.
- **Solución:**
  1. Se descartan los movimientos inactivos antes de calcular.
  2. Movimiento con fecha `< fromDate`: suma (ingreso) o resta (egreso) al saldo inicial.
  3. Movimiento entre `fromDate` y `toDate` (inclusivo): va al día que le toca.
  4. Movimiento posterior a `toDate`: se ignora.
  5. Recorro cada día de `fromDate` a `toDate` con `timedelta(days=1)`. Si un día no
     tiene movimientos, `defaultdict` le da `0.00` de ingresos y de egresos.
  6. `net = income - expense` y `balance += net`. `closingBalance` es el último
     saldo. Todo en `Decimal`, sin importes escritos en el código.
- **Alternativa descartada:** rellenar los días faltantes después de ordenar
  `by_day`. Funciona, pero es más fácil equivocarse con los extremos; generar el
  rango completo garantiza que cada día aparezca exactamente una vez.
- **Evidencia:** las 4 pruebas visibles de la serie (Banco completo, período
  parcial, Caja negativa, Ahorro en cero) y mi `test_single_day_on_inactive_date_...`,
  que revisa un período de un día que solo tiene el movimiento inactivo, con un
  ingreso al día siguiente que no debe entrar, y la invariante
  `apertura + Σnet = cierre`.

### TODO 3: Idempotencia (`app/store.py`)

- **Causa:** `create_transaction` siempre insertaba.
- **Solución:** dentro del mismo `with self._lock`, busco un movimiento con la misma
  llave **en la misma empresa**:
  - si cuenta, fecha, tipo e importe (comparado como `Decimal`, así `"40"` es igual
    a `"40.00"`) coinciden, devuelvo ese movimiento y no inserto nada;
  - si algo es distinto, lanzo `ValidationError("La llave de idempotencia ya se usó con otros datos")`
    (importada de `app.errors` para que GraphQL conserve el mensaje);
  - si no existe, inserto. Buscar e insertar quedan en la misma sección crítica,
    así dos envíos simultáneos no pueden pasar los dos la búsqueda.
  - La validación de cuenta, permiso, tipo e importe ocurre antes, en `services.py`,
    así que el importe ya llega normalizado.
- **Alcance de la llave: por empresa.** La empresa se obtiene de la cuenta. Si la
  llave fuera única en todo el almacén, Empresa B podría recibir el error de
  "otros datos" al reutilizar por casualidad una llave de A, y eso le revelaría
  que esa llave existe en otra empresa. Por empresa, cada una tiene su propio
  espacio de llaves.
- **Alternativa descartada:** comparar el importe como texto (`"40"` ≠ `"40.00"`
  rechazaría un reintento legítimo) o usar un `dict` aparte de llaves (sería más
  rápido, pero es otra estructura que hay que mantener sincronizada y `reset()`
  tendría que limpiarla; con estos volúmenes el recorrido lineal basta).
- **Evidencia:** `test_repeating_the_same_key_returns_the_same_transaction`,
  `test_reusing_a_key_with_different_data_is_rejected` y mi
  `test_same_key_with_equivalent_amount_is_same_operation_and_new_key_creates_row`.
  En el dashboard, **Ejecutar doble envío** devolvió `firstId: tx-100`,
  `secondId: tx-100`, `sameId: true`, y el saldo final subió una sola vez
  (de $1,450.00 a $1,460.00).

### TODO 4: Respuestas fuera de orden (`dashboard/app.js`)

- **Causa:** `loadSeries` hacía `renderSeries` con cualquier respuesta, aunque ya
  hubiera una petición más reciente; además, el `catch` limpiaba el dashboard
  ante cualquier error.
- **Solución: AbortController + número de secuencia.**
  - Cada llamada a `loadSeries` cancela la anterior (`seriesController.abort()`),
    crea un `AbortController` nuevo y pasa su `signal` a `fetch` (agregué un
    tercer parámetro opcional a `graphql`).
  - Cada llamada guarda `requestId = ++seriesSequence`. Solo pinta si al responder
    `requestId === seriesSequence`.
  - En el `catch`, un `AbortError` o una respuesta que ya no es la última se ignora:
    no muestra error ni borra el resultado nuevo.
  - `delayMs` se conserva.
- **Qué pasa con la petición anterior:** el navegador la cancela y el `fetch`
  rechaza con `AbortError`, que se ignora. El servidor puede terminar de
  calcularla (es una consulta de solo lectura, no pasa nada), pero el navegador
  descarta la respuesta. El número de secuencia es un segundo candado por si la
  respuesta ya estaba resuelta cuando se llamó a `abort()`.
- **Alternativa descartada:** deshabilitar **Actualizar** mientras hay una petición.
  Evita el problema, pero obliga al usuario a esperar la consulta lenta que ya no
  le interesa.
- **Evidencia (navegador):** con el `app.js` original, la etiqueta mostró
  `2026-11-04 — 2026-11-07` y, 1.2 s después, regresó a `2026-11-01 — 2026-11-07`.
  Con la corrección se queda en `2026-11-04 — 2026-11-07` (saldo inicial
  $1,400.00, 4 filas). En la pestaña Network la primera petición aparece como
  `ERR_ABORTED` y la segunda como `200 OK`; el estado dice "Actualizado: Banco."
  sin error.

### TODO 5: Pruebas propias (`tests/test_student.py`)

1. **Financiera:** `test_single_day_on_inactive_date_ignores_inactive_and_later_movements`.
   Período de un día (3 de nov), que solo tiene el movimiento inactivo de 9,999, con
   un ingreso el día 4 que no debe entrar. Comprueba la apertura 1,400.00, un solo
   punto en cero y la invariante `apertura + Σnet = cierre`.
2. **Seguridad:** `test_company_a_cannot_write_into_company_b_account`. Ana tiene
   `transactions.write`, pero no puede crear movimientos en la cuenta de B: recibe
   "Cuenta no disponible", no ve el nombre y el número de filas no cambia. También
   revisa que `sin-lectura-empresa-a` reciba "Permiso insuficiente".
3. **Idempotencia:** `test_same_key_with_equivalent_amount_is_same_operation_and_new_key_creates_row`.
   `"40"` y `"40.00"` con la misma llave son un reintento (mismo id); los mismos datos
   con otra llave crean otra fila; el saldo refleja dos egresos de 40, no tres.

## 4. Resultados

- **pytest:** `15 passed, 1 warning` (el aviso es la deprecación de Starlette/HTTPX).
- **Banco, 1 al 7 de noviembre:** saldo inicial **1,200.00** (1,000 base + 200 del
  31 de octubre); saldo final **1,450.00**.
- **Día sin movimientos:** por ejemplo, el 2026-11-05 aparece con ingresos 0.00,
  egresos 0.00 y net 0.00, y su saldo repite el del día anterior (1,450.00). Así la
  gráfica tiene un punto por día y no hay huecos en el saldo acumulado.
- **Llave repetida:** el doble envío del dashboard devolvió `tx-100` las dos veces
  (`sameId: true`). En las pruebas, el reintento devuelve el mismo id y la llave
  con otros datos se rechaza con "otros datos".

## 5. Decisión arquitectónica: aviso de números rojos

**Propuesta: una combinación.** Una cola o pub/sub para la comunicación interna y
**SSE** para llevar el aviso al navegador.

**Flujo:**

1. `createTransaction` guarda el movimiento y, en la misma transacción de base de
   datos, un evento `TransactionCreated` en una tabla *outbox* (con esto no se
   pierde el evento si el proceso se cae justo después de guardar).
2. Un proceso publica los eventos del outbox en una **cola** (RabbitMQ, SQS, Redis
   Streams).
3. Un **worker** consume el evento, recalcula el saldo de la cuenta y, si cruza de
   ≥ 0 a < 0, publica `AccountWentNegative {eventId, accountId, companyId, balance}`
   en un canal **pub/sub** por empresa.
4. El servidor web está suscrito a ese canal y lo envía por **SSE**
   (`text/event-stream`) solo a las conexiones de esa empresa con permiso
   `accounts.read`.
5. El navegador muestra la alerta y refresca la serie.

**Comunicación interna y transporte al navegador:** la cola o el pub/sub conecta
procesos del servidor: persiste, reintenta y reparte trabajo entre workers. SSE es
solo el último tramo hacia el navegador. Elijo SSE en vez de WebSocket porque el
flujo es de una sola dirección (servidor → navegador), funciona sobre HTTP normal,
se reconecta solo y manda `Last-Event-ID`. Polling serviría como respaldo, pero
consulta aunque no haya cambios y el aviso llega con retraso.

**Si el consumidor está desconectado:**
- Si el worker está caído, los mensajes se quedan en la cola hasta que vuelva (la
  cola es durable y el mensaje se confirma con *ack* solo después de procesarlo).
- Si el navegador está desconectado, la alerta se guarda también en una tabla de
  notificaciones. Al reconectar, el `EventSource` manda `Last-Event-ID` y el
  servidor reenvía lo pendiente; al abrir el dashboard también se consultan las
  alertas no leídas. El pub/sub solo no basta, porque descarta lo que nadie escucha.

**Evento duplicado:** las colas entregan *al menos una vez*, así que cada evento
lleva un `eventId` único. El worker guarda los `eventId` procesados (tabla con
restricción única, insertada en la misma transacción que el efecto) y omite los
repetidos. Además, la alerta solo se genera en la **transición** de ≥ 0 a < 0, no
cada vez que se lee un saldo negativo. En el navegador, se ignora un `eventId` que
ya se mostró. Es la misma idea que `idempotencyKey` en el TODO 3.

## 6. Uso responsable de IA

- **En qué la usé:** usé Claude (Claude Code) para leer el proyecto, reproducir los
  síntomas, proponer las correcciones de los TODO 1 a 4, escribir el borrador de
  las pruebas propias y redactar este README.
- **Qué revisé o corregí:** revisé que la idempotencia comparara el importe como
  `Decimal` y no como texto, que el error fuera `ValidationError` de `app.errors`
  (con `ValueError` GraphQL oculta el mensaje) y que la búsqueda y la inserción
  quedaran en el mismo `with self._lock`. Elegí que la llave fuera por empresa en
  lugar de global para no filtrar información entre empresas. En el dashboard
  verifiqué que el `catch` no limpiara el resultado nuevo al cancelar la petición
  vieja.
- **Cómo comprobé las invariantes:** ejecuté `pytest` antes (4/8/3) y después
  (15/0/0) sin tocar `tests/test_visible.py`; mi prueba financiera revisa
  `apertura + Σnet = cierre` en un período distinto al de las pruebas visibles; el
  TODO 4 lo comprobé en el navegador con el `app.js` original (falla) y con el
  corregido (pasa), revisando la pestaña Network; y el doble envío lo revisé en el
  dashboard (mismo id, el saldo sube una sola vez).
