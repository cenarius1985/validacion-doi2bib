# -*- coding: utf-8 -*-
"""Vistas: subida de .bib, progreso en vivo, resultados y descargas; Ajustes
del Modelo LLM (configuración en caliente)."""
import json
import logging
import shutil
import threading

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from .forms import SubirBibForm
from .models import Lote, Referencia
from .services import llm, pipeline

LOTES_POR_PAGINA = 10
log = logging.getLogger("referencias.ajustes")


def _lanzar_en_hilo(lote_id):
    threading.Thread(target=pipeline.ejecutar_lote, args=(lote_id,),
                     daemon=True).start()


def index(request):
    error = None
    if request.method == "POST":
        form = SubirBibForm(request.POST, request.FILES)
        if form.is_valid():
            texto = request.FILES["archivo"].read().decode("utf-8", "replace")
            nombre = (form.cleaned_data.get("nombre") or ""
                      ).strip() or request.FILES["archivo"].name
            lote = pipeline.crear_lote_desde_texto(
                nombre, texto,
                tabs=form.cleaned_data["tabs"],
                usar_bonsai=form.cleaned_data.get("usar_bonsai", False),
                buscar_por_nombre=form.cleaned_data.get("buscar_por_nombre", False))
            _lanzar_en_hilo(lote.pk)
            return redirect("referencias:lote", lote_id=lote.pk)
        error = form.errors.as_text()
    else:
        form = SubirBibForm()
    lotes = Paginator(Lote.objects.all(), LOTES_POR_PAGINA)
    pagina = lotes.get_page(request.GET.get("page"))
    return render(request, "referencias/index.html",
                  {"form": form, "pagina": pagina, "lotes": pagina.object_list,
                   "error": error, "llm": llm.publica(llm.config()),
                   # "En curso" en la base pero sin corrida viva (reinicio)
                   "interrumpidos": {l.pk for l in pagina.object_list
                                     if pipeline.interrumpido(l)}})


def evidencia(request, lote_id):
    """F4-2: export JSON de evidencia por referencia (qué decidió el
    sistema, con qué fuente y cuándo) para auditoría externa."""
    lote = get_object_or_404(Lote, pk=lote_id)
    refs = lote.referencias.order_by("orden")
    return JsonResponse({
        "lote": lote.pk,
        "nombre": lote.nombre,
        "generado": timezone.localtime().isoformat(),
        "referencias": [{
            "orden": r.orden, "clave": r.clave, "estado": r.estado,
            "doi": r.doi, "doi_propuesto": r.doi_propuesto,
            "titulo": r.titulo, "similitud": r.similitud,
            "veredicto_bonsai": r.veredicto_bonsai,
            "detalle": r.detalle,
            "verificada": r.verificada.isoformat() if r.verificada else None,
        } for r in refs],
    })


def eliminar_lote(request, lote_id):
    """Elimina un lote (con sus referencias, informe y corregido) para no
    acumular; se bloquea si hay una corrida viva (un `en_curso` huérfano de
    un reinicio sí se puede borrar)."""
    lote = get_object_or_404(Lote, pk=lote_id)
    if request.method == "POST":
        if lote.estado == "en_curso" and pipeline.corriendo(lote):
            messages.error(request,
                           "El lote %s está en curso: espera a que termine "
                           "o recarga antes de eliminarlo." % lote.nombre)
            return redirect("referencias:lote", lote_id=lote.pk)
        shutil.rmtree(pipeline.ruta_reportes(lote), ignore_errors=True)
        if lote.archivo:
            lote.archivo.delete(save=False)
        nombre = lote.nombre
        lote.delete()
        messages.success(request, "Lote «%s» eliminado." % nombre)
    return redirect(reverse("referencias:index"))


def lote(request, lote_id):
    lote = get_object_or_404(Lote, pk=lote_id)
    filtro = request.GET.get("estado", "")
    refs = lote.referencias.order_by("orden")
    if filtro:
        refs = refs.filter(estado=filtro)
    return render(request, "referencias/lote.html",
                  {"lote": lote, "refs": refs, "filtro": filtro,
                   "estados": [e[0] for e in Referencia.ESTADOS],
                   "interrumpido": pipeline.interrumpido(lote)})


def estado(request, lote_id):
    """JSON de progreso para el polling de la plantilla. Un `en_curso` sin
    corrida viva se reporta como `interrumpido` para que la página ofrezca
    Reanudar en vez de sondear para siempre."""
    lote = get_object_or_404(Lote, pk=lote_id)
    return JsonResponse({
        "estado": ("interrumpido" if pipeline.interrumpido(lote)
                   else lote.estado),
        "total": lote.total,
        "procesadas": lote.referencias.exclude(estado="PENDIENTE").count(),
        "por_estado": lote.resumen_estados(),
    })


def reprocesar(request, lote_id):
    """Reanuda un lote finalizado, con error o interrumpido por un reinicio:
    lo ya verificado (OK/WARN/HALLADO) no se repite."""
    lote = get_object_or_404(Lote, pk=lote_id)
    if request.method == "POST":
        interrumpido = pipeline.interrumpido(lote)
        if interrumpido or lote.estado in ("finalizado", "error"):
            pipeline.preparar_reproceso(
                lote, nota=("INTERRUMPIDO: el servidor se reinició con el lote "
                            "en curso; se reanuda lo pendiente (lo ya verificado "
                            "no se repite)" if interrumpido else None))
            _lanzar_en_hilo(lote.pk)
        elif lote.estado == "en_curso":
            messages.error(request, "El lote %s sigue en curso: espera a que "
                           "termine." % lote.nombre)
    return redirect("referencias:lote", lote_id=lote.pk)


def referencia(request, ref_id):
    ref = get_object_or_404(Referencia.objects.select_related("lote"), pk=ref_id)
    return render(request, "referencias/referencia.html", {"ref": ref})


def _servir(request, lote, nombre):
    """Descarga de informe/corregido: si aún no existe (el lote no terminó,
    o quedó interrumpido), vuelve a la página del lote con un aviso en vez
    de un 404."""
    ruta = pipeline.ruta_reportes(lote) / nombre
    if not ruta.exists():
        if pipeline.interrumpido(lote):
            aviso = ("«%s» no se generó: el lote quedó interrumpido por un "
                     "reinicio del servidor. Pulsa Reanudar para terminarlo."
                     % nombre)
        else:
            aviso = ("«%s» todavía no está generado: se escribe cuando el "
                     "lote termina (estado actual: %s)."
                     % (nombre, lote.get_estado_display().lower()))
        messages.error(request, aviso)
        return redirect("referencias:lote", lote_id=lote.pk)
    return FileResponse(open(ruta, "rb"), as_attachment=True,
                        filename="%s-%s" % (lote.pk, nombre))


def informe(request, lote_id):
    return _servir(request, get_object_or_404(Lote, pk=lote_id),
                   "doi_check_report.md")


def corregido(request, lote_id):
    return _servir(request, get_object_or_404(Lote, pk=lote_id), "corregido.bib")


# ------------------------------------------------------- ajustes del Modelo LLM

def ajustes(request):
    """Ajustes → Modelo LLM: configuración efectiva (sin la clave) y presets."""
    return render(request, "referencias/ajustes.html",
                  {"cfg": llm.publica(llm.config()),
                   "proveedores": llm.PROVEEDORES})


@require_GET
def llm_config_json(request):
    """Config efectiva del LLM, sin la clave: la leen Ajustes, el
    coordinador y `manage.py llm`."""
    return JsonResponse(llm.publica(llm.config()))


@sensitive_post_parameters("api_key")
@require_POST
def llm_guardar(request):
    """Guarda el override desde el formulario (parcial). La clave vacía no
    toca la guardada; `quitar_clave` la devuelve al .env."""
    post = request.POST
    api_key = post.get("api_key")
    if post.get("quitar_clave"):
        api_key = ""
    try:
        cfg = llm.guardar(
            base_url=post.get("base_url"),
            model=post.get("model"),
            # Checkbox: presente = marcado; ausente = desmarcado. Si el
            # formulario no trae el campo (p. ej. «Quitar clave»), se conserva.
            enabled=(post.get("enabled") == "on" if "enabled" in post else None),
            api_key=api_key or None)
    except llm.LLMConfigError as exc:
        messages.error(request, "No se guardó el Modelo LLM: %s" % exc)
    else:
        p = llm.publica(cfg)
        messages.success(request, "Modelo LLM guardado: %s en %s (%s). Ya rige "
                         "para los lotes nuevos, sin reiniciar."
                         % (p["model"], p["host"],
                            "activo" if p["enabled"] else "apagado"))
    return redirect("referencias:ajustes")


@require_POST
def llm_restablecer(request):
    """Borra el override: vuelve a la configuración del .env."""
    p = llm.publica(llm.restablecer())
    messages.success(request, "Modelo LLM restablecido al .env: %s en %s."
                     % (p["model"], p["host"]))
    return redirect("referencias:ajustes")


def _texto(d, clave, tope):
    """Campo de texto recortado del cuerpo JSON; None si no vino o no es texto."""
    v = d.get(clave)
    return v.strip()[:tope] if isinstance(v, str) else None


def _params_prueba(request):
    """Config escrita en Ajustes (sin guardar) para catálogo y prueba."""
    d = _cuerpo_json(request)
    return {"base_url": _texto(d, "base_url", llm.MAX_URL) or None,
            "model": _texto(d, "model", llm.MAX_MODELO) or None,
            "api_key": _texto(d, "api_key", llm.MAX_CLAVE)}


def _cuerpo_json(request):
    try:
        d = json.loads(request.body or b"{}")
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _json_error(exc):
    # Error inesperado → JSON (no la página de depuración: el cuerpo de la
    # petición puede traer una clave API recién escrita).
    log.error("fallo en Ajustes del LLM", exc_info=True)
    return JsonResponse({"ok": False, "detail": "error interno: %s: %s"
                         % (type(exc).__name__, exc)}, status=500)


@require_POST
def llm_modelos_json(request):
    """Catálogo del endpoint. POST (no GET con query) para que una clave de
    prueba nunca termine en la URL: las URLs sí quedan en access logs."""
    try:
        p = _params_prueba(request)
        modelos = llm.listar_modelos(base_url=p["base_url"], api_key=p["api_key"])
    except llm.LLMConfigError as exc:
        return JsonResponse({"ok": False, "detail": str(exc)}, status=502)
    except Exception as exc:  # noqa: BLE001
        return _json_error(exc)
    return JsonResponse({"ok": True, "modelos": modelos})


@require_POST
def llm_verificar_json(request):
    """Prueba real (chat completion mínimo) de lo escrito en Ajustes, sin
    guardarlo; con el cuerpo vacío, de la configuración vigente."""
    try:
        return JsonResponse(llm.verificar(**_params_prueba(request)))
    except Exception as exc:  # noqa: BLE001
        return _json_error(exc)
