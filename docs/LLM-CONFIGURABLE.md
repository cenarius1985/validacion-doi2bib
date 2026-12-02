# Modelo LLM configurable — Ajustes

> **Estado:** ✅ implementado y verificado — 2026-12-02
> **Origen:** mismo patrón que el módulo *Ajustes → Modelo LLM* de
> WISPER-TEXT (`backend/wispertext/llm_runtime.py`), adaptado a Django.
> **Verificado con:** GLM `glm-5.3-flash` en el endpoint *coding* del plan de
> Z.ai (prueba real, catálogo de 13 modelos y corrida completa de un lote
> sobre una base temporal), más `tests/test_llm.py` (36 casos).

## Objetivo

Que el LLM que **adjudica los casos dudosos** deje de estar atado al Bonsai
local y pueda ser **cualquier proveedor con API OpenAI-compatible**, cambiado
**en caliente** desde la web, sin rebuild ni reinicio:

- nube con clave: Z.ai GLM (plan coding), DeepSeek, OpenAI, OpenRouter;
- local: el Bonsai del propio stack, Bonsai externo, Ollama, LM Studio, vLLM.

## Alcance

| Dentro | Fuera |
|---|---|
| Config efectiva (endpoint, modelo, activo, clave) con override en archivo y fallback al `.env` | Cambiar timeout y concurrencia: son operativos (`BONSAI_TIMEOUT`, `BONSAI_CONCURRENCIA`) |
| Clave API: se guarda, nunca se devuelve ni se loguea | El pipeline de validación: no cambia ninguna regla de decisión (R1–R18) |
| Catálogo del endpoint y prueba real de conexión | El prompt de adjudicación (sigue en `services/bonsai.py`) |
| CLI `manage.py llm` y arranque del coordinador según el LLM | |

## Contenido

### Cómo funciona

```
Ajustes (formulario) ──POST /ajustes/llm/guardar──► data/llm_settings.json
              │                                        │ (volumen `datos`)
              │                        el pipeline lo lee en CADA llamada
              │                                        │
              └─ sin archivo (o corrupto) ─────────► manda el .env
```

- **`services/llm.py`** — config efectiva con override en
  `data/llm_settings.json` (dentro del volumen `datos`: persiste al
  reconstruir el contenedor y no lo sirve la web). Relectura barata por
  (ruta, mtime): solo se parsea el JSON si cambió.
- **`services/bonsai.py`** — cliente del LLM (nombre histórico). `base_url`,
  `model`, `enabled` y `api_key` salen de la config vigente; el pipeline
  sigue llamando a `adjudicar_borde` y `rankear_candidatos` igual que antes.
- **`views.ajustes` y rutas `ajustes/…`** — la página y sus endpoints.
- **`management/commands/llm.py`** — config efectiva, prueba real y catálogo
  por consola.

### Ajustes → Modelo LLM (uso)

1. **Proveedor** (presets): copia su URL y su modelo sugerido. No guarda:
   un proveedor de nube pide la clave antes de aplicarse.
2. **URL del servidor**: la que ve el **contenedor web**, no el navegador.
   Si se edita a mano, el proveedor pasa a «Personalizado».
3. **Clave API**: vacío = no tocar la guardada; escribir otra la reemplaza;
   «Quitar clave» borra la guardada en Ajustes y vuelve a la del `.env`.
4. **Modelo**: del catálogo («Ver catálogo») o escrito a mano.
5. **Probar conexión**: un chat completion real con lo escrito, **sin
   guardarlo**. El mensaje de error es accionable (HTTP 401 clave, HTTP 400
   modelo, HTTP 429 cuota, `ConnectionError` red).
6. **Guardar** — rige para los lotes nuevos al instante.
7. **LLM activo** — desmarcado = modo determinista puro, sin llamadas.
8. **Restablecer al .env** — borra el override (solo aparece si existe).

El selector detecta el proveedor al cargar la página y el inicio muestra el
modelo que usará el próximo lote.

### Proveedores (presets)

| Id | Proveedor | URL | Clave | Modelo sugerido |
|---|---|---|---|---|
| `zai-glm` | ⚡ Z.ai — GLM (plan coding) | `https://api.z.ai/api/coding/paas/v4` | sí | `glm-5.3-flash` |
| `deepseek` | 🐋 DeepSeek | `https://api.deepseek.com/v1` | sí | `deepseek-chat` |
| `openai` | 🤖 OpenAI — GPT | `https://api.openai.com/v1` | sí | `gpt-4o-mini` |
| `openrouter` | 🌐 OpenRouter | `https://openrouter.ai/api/v1` | sí | — |
| `bonsai-stack` | 🧠 Bonsai de este stack | `http://bonsai:8080/v1` | no | `ternary-bonsai-8b` |
| `bonsai-externo` | 🧠 Bonsai externo | `http://host.docker.internal:4687/v1` | no | — |
| `ollama` | 🦙 Ollama local | `http://host.docker.internal:11434/v1` | no | — |
| `lmstudio` | 🖥️ LM Studio | `http://host.docker.internal:1234/v1` | no | — |
| `vllm` | ⚡ vLLM | `http://host.docker.internal:8000/v1` | no | — |
| `custom` | ✏️ Personalizado | (a mano) | — | — |

OJO con Z.ai: el endpoint **coding** (`/api/coding/paas/v4`) cobra a la cuota
del plan coding; el normal (`/api/paas/v4`) cobra por token.

### Configuración por `.env` (arranque)

| Variable | Default | Descripción |
|---|---|---|
| `BONSAI_BASE_URL` | `http://bonsai:8080/v1` | Endpoint OpenAI-compatible (nombre histórico) |
| `BONSAI_MODEL` | `ternary-bonsai-8b` | Modelo con que arranca |
| `LLM_API_KEY` | *(vacía)* | Clave del proveedor; vacía = sin auth |
| `BONSAI_ENABLED` | `true` | `false` = modo determinista puro |
| `BONSAI_TIMEOUT` | `180` s | Timeout por llamada (operativo) |
| `BONSAI_CONCURRENCIA` | `4` | Llamadas simultáneas máximas (operativo) |

Con un LLM **externo** no hace falta el contenedor `bonsai`; levanta solo la
web y ahorra ~3 GB de RAM:

```bash
docker compose up -d --build web      # LLM externo
docker compose up -d --build          # todo-en-uno con Bonsai local
```

`python coordinador.py` elige solo según el `BONSAI_BASE_URL` del `.env`: si
es el `bonsai` del stack levanta todo y espera a que cargue; si es externo
levanta solo la web, detiene el Bonsai local y verifica el LLM con una
llamada real desde dentro del contenedor.

> **Reinicios y lotes en curso.** Cambiar el LLM en Ajustes no reinicia
> nada. Pero cambiar el `.env` sí exige reconstruir la web, y la corrida de
> un lote vive dentro del proceso de la web: **espera a que no haya lotes en
> curso**. Si igual quedó alguno «Interrumpido», pulsa *Reanudar* en el lote
> (no repite lo ya verificado).

### Reglas del cliente (`services/llm.py`)

- **Fail-soft intacto (R15)**: con el LLM apagado ni se sondea ni se llama;
  si el endpoint falla, el veredicto queda vacío y la decisión es
  determinista, igual que siempre.
- **Authorization: Bearer** solo si hay clave (los locales no la piden).
- **GLM/Z.ai**: se envía `thinking: {type: disabled}`. GLM razona antes de
  responder: con el razonamiento activo llegó a gastar ~70 % de los tokens en
  pensar (499 tokens / 5,2 s) y el contenido podía llegar vacío al agotarse
  `max_tokens`; desactivado respondió lo mismo en 272 tokens / 2,6 s. La
  evidencia ya viene pre-calculada: no hace falta razonar. Solo se envía a
  los hosts de Z.ai/Zhipu (un llama-server no conoce el parámetro).
- **`reasoning_content`**: si `content` llega vacío se usa aquel.
- **Un reintento** ante 429/5xx esperando `Retry-After` (máx. 30 s): las
  nubes limitan la concurrencia por plan y un lote dispara 4 a la vez.
- **Escritura atómica** del override (temp + replace) con permisos 600.
- **La clave nunca sale**: `publica()` la sustituye por `has_api_key` y
  `api_key_source`; el POST de catálogo y prueba va por cuerpo JSON (jamás
  en la URL) y `llm_guardar` declara el campo como sensible.

### CLI `manage.py llm`

```bash
docker compose exec web python manage.py llm              # config efectiva (sin la clave)
docker compose exec web python manage.py llm --probar     # chat completion real (exit 1 si falla)
docker compose exec web python manage.py llm --catalogo   # modelos del endpoint
```

### Rutas

| Método | Ruta | Uso |
|---|---|---|
| GET | `/ajustes/` | página |
| GET | `/ajustes/llm.json` | config efectiva (sin la clave) |
| POST | `/ajustes/llm/guardar` | guarda el override parcial (formulario) |
| POST | `/ajustes/llm/restablecer` | borra el override → vuelve al `.env` |
| POST | `/ajustes/llm/modelos.json` | catálogo; prueba lo escrito sin guardarlo |
| POST | `/ajustes/llm/verificar.json` | prueba real; prueba lo escrito sin guardarlo |

Todas las rutas POST exigen token CSRF.

### Privacidad

Con un proveedor de **nube**, lo que se le envía **sale de tu máquina**:
títulos, autores, años y DOIs candidatos de las referencias dudosas (nunca el
`.bib` completo). Con Bonsai u Ollama **locales** nada sale. El LLM sigue
sin poder crear datos: todo DOI aceptado resolvió antes en una fuente de
autoridad.

## Ejemplos

**GLM del plan coding (lo verificado en esta entrega)** — en el `.env`:

```
BONSAI_BASE_URL=https://api.z.ai/api/coding/paas/v4
BONSAI_MODEL=glm-5.3-flash
LLM_API_KEY=<tu clave>
```

Salida de la prueba real desde el contenedor:

```
$ python manage.py llm --probar --catalogo
LLM (.env): https://api.z.ai/api/coding/paas/v4 · modelo glm-5.3-flash · activo · clave: sí (del .env)
Catálogo (13): glm-4.5, glm-4.5-air, glm-4.6, glm-4.7, glm-5, glm-5-turbo, glm-5.1, glm-5.2, glm-5.3, glm-5.3-flash, glm-5.3-flashx, glm-5.3-flashx-legal, glm-5.4
Prueba OK: respondió glm-5.3-flash en 1523 ms — «OK»
```

**Adjudicación real con GLM** (`bonsai.adjudicar_borde`, los mismos casos
dudosos que definió `tests/golden_test.py`):

| Caso | Veredicto | Tiempo |
|---|---|---|
| Cui 2023: subtítulo expandido y mayúsculas | `mismo` | 2,2 s |
| Gonzalez–Woods: la *reseña* del libro | `distinto` | 3,3 s |
| Kanis 2009: solo mayúsculas | `mismo` | 2,1 s |

**Log de un lote** (queda en las notas del informe: qué modelo lo corrió):

```
[14:20:56] llm=activo (modelo glm-5.3-flash vía api.z.ai; configuración del .env)
```

**Volver al Bonsai local**: `BONSAI_BASE_URL=http://bonsai:8080/v1`,
`BONSAI_MODEL=ternary-bonsai-8b`, `LLM_API_KEY=` vacía y
`docker compose up -d --build`. El override de Ajustes manda sobre el `.env`:
pulsa «Restablecer al .env» si habías guardado algo.

## Checklist de verificación

- [x] Sin override manda el `.env`; corrupto o sin esquema `http(s)` cae al `.env`
- [x] Guardado parcial conserva lo actual; URL sin `http(s)` y modelo vacío se rechazan sin dejar archivo
- [x] La clave se guarda, el guardado parcial la conserva y «Quitar» vuelve al `.env`
- [x] Guardar sin clave NO copia la del `.env` al archivo (rotarla surte efecto)
- [x] `publica()` y las páginas nunca llevan la clave
- [x] LLM apagado: ni sondea ni llama
- [x] Nube: `Authorization: Bearer`; local: sin cabecera y sin `thinking`
- [x] GLM: `thinking` desactivado; `content` vacío cae a `reasoning_content`
- [x] 429 reintenta una vez; 401 no reintenta; error de red → `LLMError`
- [x] `adjudicar_borde` y `rankear_candidatos` funcionan con respuestas reales de GLM
- [x] POST sin CSRF → 403
- [x] Ciclo guardar → restablecer por HTTP; URL inválida no guarda
- [x] Corrida completa de un lote (BD temporal): log con el modelo y veredictos de GLM
- [x] `tests/test_llm.py` (36) y `tests/golden_test.py` (19) en verde, también dentro del contenedor

## Diferencias respecto del módulo de WISPER-TEXT

| Aspecto | WISPER-TEXT | Este proyecto |
|---|---|---|
| Frontend | React (Next.js), `PUT/DELETE` JSON | Plantilla Django + JS vanilla; guardar/restablecer son formulario clásico (funcionan sin JS) |
| Guardar sin clave | Copia la clave efectiva (la del `.env`) al archivo | Escribe `null`: sigue usando la del `.env` sin duplicarla |
| Escritura del override | Escritura directa | Atómica (temp + replace) y permisos 600 |
| Errores del endpoint | Fail-soft silencioso | Fail-soft con aviso en el log, un reintento ante 429/5xx |
| Sondeo `disponible()` | — | Usa la clave y respeta `enabled` |

## Riesgos

- **R1 (aceptar un falso)**: no cambia. El LLM solo clasifica con evidencia
  pre-calculada y toda aceptación no exacta exige doble confirmación (R7).
  Un modelo de nube más capaz puede ser *más* propenso a aceptar; las
  métricas F4-1 del informe y `evidencia.json` siguen siendo la auditoría.
- **Cuota del plan**: cada caso dudosamente cercano cuesta una llamada
  (~250–500 tokens con `glm-5.3-flash` sin razonar). Como referencia, en el
  lote real de 248 referencias solo 3 llegaron al LLM.
- **Salida de datos**: ver *Privacidad*. No uses una nube con bibliografía
  no publicada si tu institución lo prohíbe.
- **Clave en disco**: vive en el `.env` y, si se guarda en Ajustes, en
  `data/llm_settings.json`. Ninguno de los dos se versiona ni se sirve.
- **`DEBUG=1`**: los endpoints de Ajustes devuelven JSON ante error interno
  (no la página de depuración) para no volcar el cuerpo de la petición.
