# -*- coding: utf-8 -*-
from django.urls import path

from . import views

app_name = "referencias"

urlpatterns = [
    path("", views.index, name="index"),
    path("lote/<int:lote_id>/", views.lote, name="lote"),
    path("lote/<int:lote_id>/estado.json", views.estado, name="estado"),
    path("lote/<int:lote_id>/reprocesar", views.reprocesar, name="reprocesar"),
    path("lote/<int:lote_id>/informe", views.informe, name="informe"),
    path("lote/<int:lote_id>/evidencia.json", views.evidencia, name="evidencia"),
    path("lote/<int:lote_id>/corregido.bib", views.corregido, name="corregido"),
    path("lote/<int:lote_id>/eliminar", views.eliminar_lote, name="eliminar"),
    path("referencia/<int:ref_id>/", views.referencia, name="referencia"),
    # Ajustes → Modelo LLM (en caliente). Catálogo y prueba viajan por cuerpo
    # JSON: la clave API nunca debe terminar en la URL.
    path("ajustes/", views.ajustes, name="ajustes"),
    path("ajustes/llm.json", views.llm_config_json, name="llm_config"),
    path("ajustes/llm/guardar", views.llm_guardar, name="llm_guardar"),
    path("ajustes/llm/restablecer", views.llm_restablecer, name="llm_restablecer"),
    path("ajustes/llm/modelos.json", views.llm_modelos_json, name="llm_modelos"),
    path("ajustes/llm/verificar.json", views.llm_verificar_json, name="llm_verificar"),
]
