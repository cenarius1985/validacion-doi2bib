# -*- coding: utf-8 -*-
"""LLM configurable en caliente — módulo «Modelo LLM» de Ajustes.

El LLM que adjudica los casos dudosos (R6 de REGLAS-NEGOCIO.md) es fail-soft
y se configura por entorno: BONSAI_BASE_URL / BONSAI_MODEL / LLM_API_KEY /
BONSAI_ENABLED (nombres históricos: el primer modelo fue el Bonsai local).
Este módulo —mismo patrón que el módulo Ajustes de WISPER-TEXT— permite
CAMBIARLO en caliente, sin rebuild ni reinicio:

  · El override vive en data/llm_settings.json, dentro del volumen `datos`
    (persiste entre reinicios y no lo sirve la web).
  · Sin archivo (o con archivo inválido) manda el .env, como siempre.
  · La lectura es barata: solo se re-stat/parsea el JSON si cambió.

Sirve para cualquier endpoint OpenAI-compatible: el Bonsai del propio stack,
Ollama, LM Studio, vLLM, o una nube con clave (Z.ai GLM plan coding, DeepSeek,
OpenAI, OpenRouter). El contrato que consume services/bonsai.py es
POST /chat/completions, igual que siempre.

La clave API solo vive en el .env y en ese archivo: nunca se loguea ni se
devuelve por la API (publica() la sustituye por has_api_key).
"""
import contextlib
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

import requests
from django.conf import settings

log = logging.getLogger("referencias.llm")

NOMBRE_ARCHIVO = "llm_settings.json"
_HTTP = re.compile(r"^https?://", re.IGNORECASE)
# GLM / Z.ai: la API razona antes de responder (ver chat()).
_HOSTS_GLM = ("z.ai", "bigmodel.cn")
TIMEOUT_SONDA = 10.0    # GET /models: ping de disponible() y catálogo
TIMEOUT_PRUEBA = 30.0   # chat completion mínimo de «Probar conexión»
MAX_URL, MAX_MODELO, MAX_CLAVE = 512, 128, 512

# Con la que el LLM aparece en detalles e informes. Antes era «Bonsai» (el
# único modelo posible); ahora el proveedor es configurable.
ETIQUETA = "LLM"

# Presets de proveedores OpenAI-compatible: nubes (con clave) y locales del
# stack/host. `modelo` es una sugerencia para arrancar; «Ver catálogo» trae
# el resto. Las URLs son las que ve el CONTENEDOR web, no el navegador.
PROVEEDORES = [
    {"id": "zai-glm", "etiqueta": "⚡ Z.ai — GLM (plan coding)",
     "url": "https://api.z.ai/api/coding/paas/v4", "clave": True,
     "modelo": "glm-5.3-flash"},
    {"id": "deepseek", "etiqueta": "🐋 DeepSeek",
     "url": "https://api.deepseek.com/v1", "clave": True,
     "modelo": "deepseek-chat"},
    {"id": "openai", "etiqueta": "🤖 OpenAI — GPT",
     "url": "https://api.openai.com/v1", "clave": True,
     "modelo": "gpt-4o-mini"},
    {"id": "openrouter", "etiqueta": "🌐 OpenRouter — Claude/GPT/Llama…",
     "url": "https://openrouter.ai/api/v1", "clave": True},
    {"id": "bonsai-stack", "etiqueta": "🧠 Bonsai — este stack (CPU)",
     "url": "http://bonsai:8080/v1", "modelo": "ternary-bonsai-8b"},
    {"id": "bonsai-externo", "etiqueta": "🧠 Bonsai externo — :4687",
     "url": "http://host.docker.internal:4687/v1"},
    {"id": "ollama", "etiqueta": "🦙 Ollama local — :11434",
     "url": "http://host.docker.internal:11434/v1"},
    {"id": "lmstudio", "etiqueta": "🖥️ LM Studio — :1234",
     "url": "http://host.docker.internal:1234/v1"},
    {"id": "vllm", "etiqueta": "⚡ vLLM — :8000",
     "url": "http://host.docker.internal:8000/v1"},
    {"id": "custom", "etiqueta": "✏️ Personalizado…", "url": ""},
]


class LLMConfigError(ValueError):
    """Configuración rechazada por inválida (esquema, campos vacíos)."""


class LLMError(RuntimeError):
    """El endpoint no respondió usablemente (HTTP, timeout, JSON, vacío)."""


# ── utilidades ──────────────────────────────────────────────────────────────


def _normalizar(base_url):
    return (base_url or "").strip().rstrip("/")


def host(base_url):
    """Hostname del endpoint, solo para mostrar (nunca lleva la clave)."""
    resto = re.sub(r"^https?://", "", base_url or "", flags=re.I)
    return resto.split("/", 1)[0].split("@")[-1].split(":")[0].lower() or "?"


def es_glm(base_url):
    """True para los endpoints de Z.ai / Zhipu (GLM)."""
    h = host(base_url)
    return any(h == d or h.endswith("." + d) for d in _HOSTS_GLM)


def proveedor_de_url(url):
    """Id del preset cuya URL coincide exactamente; si no, `custom`."""
    base = _normalizar(url)
    for p in PROVEEDORES:
        if p["url"] and _normalizar(p["url"]) == base:
            return p["id"]
    return "custom"


def cabeceras(clave):
    """Headers de la llamada: Authorization Bearer solo si hay clave."""
    clave = (clave or "").strip()
    return {"Authorization": "Bearer %s" % clave} if clave else {}


def _archivo():
    return Path(settings.LLM_SETTINGS_FILE)


def invalidar_cache():
    global _cache, _cache_mtime, _cache_path
    _cache, _cache_mtime, _cache_path = None, None, None


def _desde_env(origen="env"):
    return {
        "base_url": _normalizar(settings.BONSAI_BASE_URL),
        "model": (settings.BONSAI_MODEL or "").strip(),
        "enabled": bool(settings.BONSAI_ENABLED),
        "api_key": (settings.BONSAI_API_KEY or "").strip() or None,
        "source": origen,
    }


# ── lectura (con relección si cambió el archivo) ────────────────────────────

_cache = None
_cache_mtime = None
_cache_path = None


def config():
    """Config efectiva del LLM: override de archivo si existe, si no el .env.

    Devuelve {base_url, model, enabled, api_key, source} con source =
    "archivo" (Ajustes) | "env". Nunca lanza: un archivo corrupto se ignora
    con aviso (fail-soft). El stat es barato y se hace en cada llamada; el
    JSON solo se parsea cuando (ruta, mtime) cambian respecto a lo cacheado.
    """
    global _cache, _cache_mtime, _cache_path
    archivo = _archivo()
    mtime = None
    try:
        if archivo.is_file():
            st = archivo.stat()
            mtime = (st.st_mtime_ns, st.st_size)
    except OSError:
        mtime = None

    if archivo == _cache_path and mtime == _cache_mtime and _cache is not None:
        return dict(_cache)

    if mtime is None:
        _cache = _desde_env()
    else:
        try:
            datos = json.loads(archivo.read_text(encoding="utf-8"))
            base = _normalizar(datos.get("base_url")) \
                or _normalizar(settings.BONSAI_BASE_URL)
            if not _HTTP.match(base):
                raise ValueError("base_url sin esquema http(s)")
            _cache = {
                "base_url": base,
                "model": (datos.get("model") or "").strip()
                or (settings.BONSAI_MODEL or "").strip(),
                "enabled": bool(datos.get("enabled", settings.BONSAI_ENABLED)),
                # null/"" en el archivo = usar la clave del .env
                "api_key": ((datos.get("api_key") or "").strip()
                            or (settings.BONSAI_API_KEY or "").strip() or None),
                "source": "archivo",
            }
        except Exception as exc:  # noqa: BLE001 — archivo corrupto → .env
            log.warning("%s ilegible (%s); se usa la configuración del .env",
                        NOMBRE_ARCHIVO, exc)
            _cache = _desde_env()
    _cache_path, _cache_mtime = archivo, mtime
    return dict(_cache)


def _clave_archivo():
    """Clave guardada PROPIA del override (None si no hay archivo o no trae)."""
    try:
        datos = json.loads(_archivo().read_text(encoding="utf-8"))
        return (datos.get("api_key") or "").strip() or None
    except (OSError, ValueError):
        return None


def publica(cfg=None):
    """Vista segura de la configuración: NUNCA lleva la clave."""
    cfg = cfg or config()
    origen = None
    if cfg.get("api_key"):
        origen = "ajustes" if (cfg["source"] == "archivo"
                              and _clave_archivo()) else "env"
    return {
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "enabled": bool(cfg["enabled"]),
        "source": cfg["source"],
        "host": host(cfg["base_url"]),
        "proveedor": proveedor_de_url(cfg["base_url"]),
        "has_api_key": bool(cfg.get("api_key")),
        # de dónde sale la clave vigente: "ajustes" | "env" | null
        "api_key_source": origen,
        "env_default": {"base_url": _normalizar(settings.BONSAI_BASE_URL),
                        "model": (settings.BONSAI_MODEL or "").strip()},
    }


# ── escritura ───────────────────────────────────────────────────────────────


def _escribir(datos):
    """Escribe el override atómicamente (temp + replace) y con permisos 600:
    contiene la clave API y un hilo del pipeline puede leerlo a la vez."""
    archivo = _archivo()
    archivo.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(archivo.parent),
                               prefix="." + NOMBRE_ARCHIVO + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False, indent=2)
        os.replace(tmp, archivo)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        archivo.chmod(0o600)
    invalidar_cache()


def guardar(base_url=None, model=None, enabled=None, api_key=None):
    """Guarda el override (parcial: lo que viene en None conserva lo actual).

    `api_key`: None (no vino) conserva la guardada en el override — si no
    había, queda null y se sigue usando la del .env, SIN duplicarla en el
    archivo; "" la borra (vuelve al .env); un valor la reemplaza.

    La siguiente llamada al LLM ya usa la configuración nueva. Los timeouts
    y la concurrencia no se tocan: son operativos (.env).
    """
    actual = config()
    nuevo_base = _normalizar(base_url) if base_url is not None else actual["base_url"]
    nuevo_model = model.strip() if model is not None else actual["model"]
    nuevo_enabled = actual["enabled"] if enabled is None else bool(enabled)
    if api_key is None:
        nuevo_key = _clave_archivo()  # nunca copia la del .env al archivo
    else:
        nuevo_key = api_key.strip() or None

    if not _HTTP.match(nuevo_base) or any(c.isspace() for c in nuevo_base):
        raise LLMConfigError(
            "la URL debe empezar con http:// o https:// (recibido: %r)"
            % nuevo_base[:60])
    if not nuevo_model:
        raise LLMConfigError("el modelo no puede quedar vacío")
    for nombre, valor, tope in (("URL", nuevo_base, MAX_URL),
                                ("modelo", nuevo_model, MAX_MODELO)):
        if len(valor) > tope:
            raise LLMConfigError("%s demasiado largo (máx. %d)" % (nombre, tope))
    if nuevo_key and len(nuevo_key) > MAX_CLAVE:
        raise LLMConfigError("clave API demasiado larga (máx. %d)" % MAX_CLAVE)

    _escribir({"base_url": nuevo_base, "model": nuevo_model,
               "enabled": nuevo_enabled, "api_key": nuevo_key})
    log.info("LLM reconfigurado: %s · modelo %s · activo=%s · api_key=%s",
             nuevo_base, nuevo_model, nuevo_enabled,
             "sí" if nuevo_key else "según .env")
    return config()


def restablecer():
    """Borra el override: vuelve a mandar la configuración del .env."""
    with contextlib.suppress(FileNotFoundError, OSError):
        _archivo().unlink()
    invalidar_cache()
    return config()


# ── sondas de Ajustes (catálogo y prueba real) ──────────────────────────────


def _motivo_http(r):
    try:
        cuerpo = r.json().get("error", {}).get("message") or r.text
    except ValueError:
        cuerpo = r.text
    return "HTTP %d de %s: %s" % (r.status_code, host(r.url), cuerpo.strip()[:200])


def _espera_reintento(r, por_defecto=5.0):
    try:
        return min(30.0, max(1.0, float(r.headers.get("Retry-After", ""))))
    except (TypeError, ValueError):
        return por_defecto


def _completar(cfg, messages, timeout, max_tokens, temperatura, intentos=2):
    """Un chat completion contra el endpoint de `cfg` → (texto, respuesta).

    Un solo reintento (esperando Retry-After) ante 429/5xx: las nubes
    limitan la concurrencia por plan y un lote grande dispara 4 a la vez.
    Lanza LLMError si no hay texto utilizable; el llamante decide (fail-soft).
    """
    base = cfg["base_url"]
    cuerpo = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperatura,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if es_glm(base):
        # GLM razona antes de responder: con el razonamiento activo llegó a
        # gastar el 70% de los tokens en pensar y el contenido podía quedar
        # vacío. La evidencia ya viene pre-calculada: no hace falta razonar.
        # (Solo para GLM: un llama-server no conoce el parámetro.)
        cuerpo["thinking"] = {"type": "disabled"}
    cab = cabeceras(cfg.get("api_key"))
    try:
        for intento in range(1, intentos + 1):
            r = requests.post(base + "/chat/completions", json=cuerpo,
                              headers=cab, timeout=timeout)
            if not (r.status_code == 429 or r.status_code >= 500) \
                    or intento == intentos:
                break
            espera = _espera_reintento(r)
            log.warning("LLM devolvió HTTP %d; reintento en %.0f s",
                        r.status_code, espera)
            time.sleep(espera)
        if r.status_code != 200:
            raise LLMError(_motivo_http(r))
        dato = r.json()
        eleccion = dato["choices"][0]
        msg = eleccion.get("message") or {}
        texto = (msg.get("content") or msg.get("reasoning_content") or "").strip()
        if not texto:
            raise LLMError("%s respondió 200 pero sin texto (finish_reason=%s)"
                           % (host(base), eleccion.get("finish_reason")))
        return texto, dato
    except LLMError:
        raise
    except Exception as exc:  # noqa: BLE001 — se normaliza para el llamante
        raise LLMError("%s: %s" % (type(exc).__name__, exc)) from exc


def chat(cfg, system, user, timeout, max_tokens=500, temperatura=0.2):
    """Texto de la respuesta del LLM para un turno system+user. Lanza
    LLMError si el endpoint falla (bonsai.py lo convierte en None)."""
    texto, _ = _completar(
        cfg, [{"role": "system", "content": system},
              {"role": "user", "content": user}],
        timeout, max_tokens, temperatura)
    return texto


def _cfg_desde(base_url, model, api_key):
    """Config de prueba a partir de lo escrito en Ajustes (sin guardar)."""
    vigente = config()
    base = _normalizar(base_url) if base_url else vigente["base_url"]
    if not _HTTP.match(base) or any(c.isspace() for c in base):
        raise LLMConfigError(
            "la URL debe empezar con http:// o https:// (recibido: %r)"
            % base[:60])
    modelo = (model or "").strip() or vigente["model"]
    clave = ((api_key if api_key is not None else vigente.get("api_key") or "")
             .strip() or None)
    return {"base_url": base, "model": modelo, "enabled": True,
            "api_key": clave, "source": vigente["source"]}


def listar_modelos(base_url=None, api_key=None, timeout=TIMEOUT_SONDA):
    """Ids del catálogo del endpoint (GET {base}/models).

    `api_key` explícita (la recién escrita en Ajustes); None usa la vigente.
    POST en la vista, no GET con query: una clave nunca debe terminar en la
    URL (las URLs quedan en access logs; el cuerpo no).
    """
    cfg = _cfg_desde(base_url, None, api_key)
    try:
        r = requests.get(cfg["base_url"] + "/models",
                         headers=cabeceras(cfg["api_key"]), timeout=timeout)
        if r.status_code != 200:
            raise LLMConfigError(_motivo_http(r))
        return [m.get("id") for m in r.json().get("data", []) if m.get("id")]
    except LLMConfigError:
        raise
    except Exception as exc:  # noqa: BLE001 — sonda, no pipeline
        raise LLMConfigError("no se pudo listar modelos de %s: %s: %s"
                             % (host(cfg["base_url"]), type(exc).__name__,
                                exc)) from exc


def verificar(base_url=None, model=None, api_key=None, timeout=TIMEOUT_PRUEBA):
    """Prueba real: un chat completion mínimo contra el endpoint.

    Con argumentos prueba ESA configuración sin guardarla (botón «Probar
    conexión» de Ajustes); sin ellos, la vigente.

    Devuelve {ok, model, respuesta, elapsed_ms, detail}. ok=False con detail
    accionable — es lo que muestra Ajustes.
    """
    t0 = time.perf_counter()
    try:
        cfg = _cfg_desde(base_url, model, api_key)
    except LLMConfigError as exc:
        return {"ok": False, "model": (model or "").strip(), "respuesta": "",
                "elapsed_ms": 0, "detail": str(exc)}
    try:
        # 256 tokens: un modelo que razona necesita margen para el "OK".
        texto, dato = _completar(
            cfg, [{"role": "user", "content": "Responde únicamente: OK"}],
            timeout, max_tokens=256, temperatura=0)
        return {"ok": True, "model": dato.get("model") or cfg["model"],
                "respuesta": texto[:120], "elapsed_ms": _ms(t0), "detail": ""}
    except LLMError as exc:
        return {"ok": False, "model": cfg["model"], "respuesta": "",
                "elapsed_ms": _ms(t0), "detail": str(exc)[:300]}


def _ms(t0):
    return round((time.perf_counter() - t0) * 1000)
