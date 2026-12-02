# Arquitectura — Validador DOI2BIB

**Última actualización:** 2026-12-02 · Complementos:
[`LLM-CONFIGURABLE.md`](LLM-CONFIGURABLE.md) ·
[`REGLAS-NEGOCIO.md`](REGLAS-NEGOCIO.md) ·
[`RUNBOOK-VALIDACION.md`](RUNBOOK-VALIDACION.md) ·
[`RUNBOOK-RETROACTIVO.md`](RUNBOOK-RETROACTIVO.md)

## 1. Vista de contenedores (rama `main`, todo-en-uno)

```
┌──────────────────── host ─────────────────────────────────────┐
│  :8090 ──► ┌──────────────────────┐      ┌────────────────┐  │
│            │ web                  │      │ bonsai         │  │
│  :4688 ──► │ Django 5.2 + SQLite  │◄────►│ fork PrismML   │  │
│  (debug)   │ Playwright/Chromium  │ red  │ llama.cpp CPU  │  │
│            │ 10 pestañas headless │ comp.│ GGUF ternario  │  │
│            │ Ajustes → Modelo LLM │      │ 2 GB (vol.)    │  │
│            └──────┬───────────────┘      └────────────────┘  │
│  volúmenes: datos (SQLite + llm_settings.json) · media · bonsai_models │
└───────────────────────────────────────────────────────────────┘
        │ solo salidas HTTP de consulta bibliográfica
        │ (+ llamadas al LLM si es de nube: títulos/autores/DOIs de casos dudosos)
        ▼
  doi2bib.org · api.crossref.org · api.openalex.org · doi.org
  google.com · duckduckgo.com · bing.com
  [opcional] api.z.ai · api.deepseek.com · api.openai.com · api.openrouter.ai
```

- **`main`**: el LLM por defecto vive en el stack (`./bonsai/Dockerfile`,
  binario del fork PrismML porque el llama.cpp estándar no ejecuta GGUF
  ternarios, ggml type 142). `BONSAI_BASE_URL=http://bonsai:8080/v1`.
- **`main-externo`**: variante sin `bonsai`; apunta a
  `host.docker.internal:4687` (compose `ollamaLocal`).
- **LLM externo sin cambiar de rama**: si `BONSAI_BASE_URL` del `.env` no
  apunta al `bonsai` del stack (una nube con clave o un servidor del host),
  `docker compose up -d --build web` levanta solo la web —por eso `web` no
  declara `depends_on: bonsai`— y Ajustes puede cambiarlo en caliente
  ([`LLM-CONFIGURABLE.md`](LLM-CONFIGURABLE.md)).
- Arranque: `python coordinador.py` (levanta, espera, abre navegador y
  verifica el LLM: espera al Bonsai o prueba el externo con una llamada
  real) o `docker compose up -d --build`. `entrypoint.sh` del web ejecuta
  makemigrations+migrate y `runserver` (herramienta local, no exponer).

## 2. Módulos (Django app `referencias`)

| Módulo | Responsabilidad |
|---|---|
| `models.py` | `Lote` (archivo, estado, tabs, flags, log) y `Referencia` (clave, tipo, doi, titulo/autor/anio/journal, `cuerpo` BibTeX original, `doi2bib_bibtex` de la autoridad, `doi_propuesto`, `candidatos` JSON, `veredicto_bonsai` JSON, `similitud`, estado). 11 estados: PENDIENTE, OK, WARN, MISMATCH, BROKEN, SIN_DOI, HALLADO, DUPLICADO, ELIMINAR, MANUAL, RATE_LIMIT, ERROR (más RATE_LIMIT/ERROR = 12). |
| `services/bib.py` | Parser de `.bib` (balanceo de llaves, claves malformadas), **normalizador** (`norm`: HTML, acentos LaTeX `\'i`/`\"{o}`, guiones unicode U+2010-U+2015, apóstrofes, NFKD, latex residual), `apellidos` (partículas + sufijos Jr/III), `parecido_titulo` (tolerante a subtítulos), `solapamiento_palabras` (bidireccional), `comparar` (OK/WARN/MISMATCH + `borde`), `coincide_busqueda` (aceptación determinista + flag `cercano` + `mismo_doi`). Constantes: `SIM_ACEPTA=0.90`, `BONSAI_SIM_MIN=0.60`, `SIM_SOLAPA_MIN=0.45`, `SOLAPA_FUERTE=0.80`, `SOLAPA_CORTO=0.60`, `SOLAPA_LARGO=0.55`. |
| `services/doi2bib.py` | Cliente headless de doi2bib.org (`ClienteDoi2Bib.consultar(doi)` → bibtex/not_found/rate_limit/error), reintentos con backoff, `RateLimitGlobal` (intervalo global + pausa ante 429). |
| `services/buscador.py` | Fase B y segunda fuente: Google→DDG→Bing (headless, extracción de DOIs por regex), `crossref_candidatos` (búsqueda bibliográfica), `crossref_obtener(doi)` (registro oficial), `openalex_obtener(doi)` (fuente independiente, F3-1), `metadatos_pagina` (página real vía doi.org, meta `citation_*`, reintentos, detección de challenge), `es_no_articulo` (F2-2), `confirmacion_independiente` (F2-1), salud de motores (`FALLOS_WEB`/`resumen_salud`, F3-3). |
| `services/bonsai.py` | Cliente del LLM (API OpenAI-compatible; nombre histórico —el primer modelo fue el Bonsai local—): `disponible` (ping a `/models` con la clave; False sin tocar la red si está apagado), `rankear_candidatos` (orden por similitud), `adjudicar_borde` (¿mismo trabajo? con evidencia pre-calculada y regla explícita; 3 veredictos; **nunca genera datos**). `max_tokens` 900 para el análisis. Endpoint, modelo, clave y activo los provee `services/llm.py`. |
| `services/llm.py` | **Modelo LLM configurable en caliente**: `config()` efectiva (override en `data/llm_settings.json` → `.env`; relección por mtime), `guardar`/`restablecer`, `publica()` (nunca lleva la clave), `listar_modelos`, `verificar` (chat completion real), `chat` (`Authorization: Bearer` si hay clave, `thinking` desactivado solo en GLM/Z.ai, un reintento ante 429/5xx), presets `PROVEEDORES`, escritura atómica del override. |
| `services/pipeline.py` | Orquestador `_correr`: fase A (DOI con cascada) → fase B (búsqueda por nombre, guard de no-artículos, arXiv al final, LLM, doble confirmación) → cierre por nombre (`_reintentar_por_nombre`) → `_marcar_eliminables` → `deduplicar` → `generar_corregido` (repara y adopta clave de autoridad) → `generar_informe` (secciones + métricas F4-1 + salud F3-3). Al empezar registra en el log qué LLM corre el lote (modelo, host y si viene de Ajustes o del `.env`). También `crear_lote_desde_texto` (dedupe temprano) y `preparar_reproceso`. **Corrida viva**: `ejecutar_lote` registra el lote en el proceso y `_correr` deja un latido en disco (`media/reportes/<id>/.en_curso`); `corriendo`/`interrumpido` distinguen un `en_curso` real de uno huérfano de un reinicio. |
| `views.py` / `urls.py` | Subida con nombre de proyecto, progreso (`estado.json`), tabla filtrable por estado, informe/corregido/evidencia.json descargables, reprocesar y eliminar (POST; bloqueado solo si hay una corrida viva). Lote interrumpido por un reinicio del proceso → «Reanudar». Ajustes del Modelo LLM: `/ajustes/` + `llm.json`, `guardar`, `restablecer`, `modelos.json`, `verificar.json` (POST con CSRF; clave solo por cuerpo). Paginación 10/página. |
| `templates/` | `index` (form + lotes paginados + eliminar + LLM vigente), `lote` (chips de estado, tabla, descargas, autorefresco JS), `referencia` (detalle de una entrada), `ajustes` (Modelo LLM: presets, clave, catálogo, prueba), `base` (estilos). |
| `management/commands/` | `validar.py`: modo CLI sin UI. `llm.py`: config efectiva, `--probar` (llamada real) y `--catalogo`. |
| `coordinador.py` (raíz) | Orquestador de arranque: detecta Docker (intenta lanzar Docker Desktop en Windows), `compose up -d --build` (todo, o solo `web` si el LLM es externo), espera la web, abre navegador, verifica el LLM (espera al Bonsai del stack o prueba el externo desde dentro del contenedor), `--detener`. |
| `tests/` | `golden_test.py`: 19 casos de regresión con incidentes reales (F3-4); corre sin Django ni red. `test_llm.py`: 36 casos del Modelo LLM (override, clave, cliente, sondeos); sin red, requiere Django + requests. `test_lote_interrumpido.py`: 12 casos del latido, el lote interrumpido por reinicio y su reanudación; sin red ni base de datos. |
| `./bonsai/Dockerfile` | Ubuntu 24.04 + binario PrismML de llama.cpp + entrypoint que descarga el GGUF de HuggingFace (con `BONSAI_MODELS_BIND` para HF bloqueado). |

## 3. Flujo de decisión (resumen)

```
.bib → parseo + dedupe temprano
   ├─ FASE A (DOI propio): doi2bib →[no]→ Crossref →[no]→ página real
   │     └─ comparador: exacto → OK/repara · cercano → LLM · contradice → MISMATCH
   ├─ FASE B (sin DOI/roto/MISMATCH): web+Crossref → candidatos →
   │     rankeo LLM → verificación (saltando no-artículos y el DOI
   │     en disputa) → HALLADO / MANUAL
   ├─ CIERRE: MANUAL/MISMATCH con DOI → búsqueda fresca por NOMBRE
   │     (arXiv al final, 8 candidatos, LLM + doble confirmación)
   ├─ ELIMINAR: sin verificable → fuera de corregido (salvo lista blanca)
   ├─ DEDUPE: mismo DOI final (minúsculas) → sobrevive el mejor
   └─ SALIDAS: informe .md (+métricas+salud) · corregido.bib · evidencia.json
```

La descripción pormenorizada de cada decisión está en
[`RUNBOOK-VALIDACION.md` §3](RUNBOOK-VALIDACION.md); las reglas exactas
con umbrales en [`REGLAS-NEGOCIO.md`](REGLAS-NEGOCIO.md).

## 4. Datos y trazabilidad

- El `.bib` original se guarda íntegro en `media/bibs/` y **nunca** se
  modifica; `corregido.bib` es la propuesta (informe + reportes en
  `media/reportes/<lote>/`).
- Cada `Referencia` conserva: cuerpo original, BibTeX de la autoridad
  usado, candidatos y sus fuentes, veredicto del LLM completo (campo
  `veredicto_bonsai`, nombre histórico; con `doble` = fuente de la doble
  confirmación), similitud y timestamp. El log del `Lote` anota qué modelo
  lo corrió.
- `evidencia.json` exporta todo lo anterior por lote (F4-2).

## 5. Configuración relevante

| Constante | Valor | Dónde |
|---|---|---|
| Umbral de aceptación de título | 0.90 | `bib.SIM_ACEPTA` |
| Mínimo para consultar a Bonsai | 0.60 | `bib.BONSAI_SIM_MIN` |
| Solapamiento (vía solapamiento) | ≥0.45 con ambos lados ≥0.80 | `bib.SIM_SOLAPA_MIN`, `SOLAPA_FUERTE` |
| Guardia de contención | corto ≥0.60, largo ≥0.55 | `bib.SOLAPA_CORTO/LARGO` |
| Pestañas doi2bib / intervalo / pausa 429 | 10 / 1.0 s / 60 s | `DOI2BIB_TABS`, `MIN_INTERVALO`, `PAUSA_RATE_LIMIT` |
| Candidatos verificados (normal / cierre) | 4 / 8 | `CANDIDATOS_A_VERIFICAR` |
| Concurrencia LLM / timeout | 4 / 180 s | `BONSAI_CONCURRENCIA`, `BONSAI_TIMEOUT` (operativos) |
| LLM: endpoint / modelo / clave / activo | `http://bonsai:8080/v1` / `ternary-bonsai-8b` / — / sí | `BONSAI_BASE_URL`, `BONSAI_MODEL`, `LLM_API_KEY`, `BONSAI_ENABLED`; override en caliente desde Ajustes (`services/llm.py`) |
| Reintento del LLM ante 429/5xx | 1, esperando `Retry-After` (máx. 30 s) | `llm._completar` |
| Lista blanca de eliminación | (env, vacío) | `CLAVES_PROTEGIDAS` |

## 6. Seguridad y límites

Herramienta de uso **local**: `DEBUG=1` y `ALLOWED_HOSTS=["*"]` por
defecto — no exponer a internet sin endurecer (`DJANGO_DEBUG=0`,
`DJANGO_SECRET_KEY` propio, proxy con auth). Sin cuentas ni telemetría.
Las salidas de red son las consultas bibliográficas y, **solo si el LLM
configurado es de nube**, las llamadas al proveedor (títulos, autores,
años y DOIs candidatos de los casos dudosos; nunca el `.bib` completo).
La clave API vive en el `.env` y, si se guarda en Ajustes, en
`data/llm_settings.json`: ninguno se versiona ni lo sirve la web, y
`publica()` la sustituye por `has_api_key`. Calidad asegurada por
`tests/golden_test.py` (19 casos), `tests/test_llm.py` (36) y
`tests/test_lote_interrumpido.py` (12), métricas del informe y evidencia
exportable.
