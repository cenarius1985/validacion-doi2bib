#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests del Modelo LLM configurable (services/llm.py y su cliente bonsai.py).

No tocan la red: las llamadas HTTP van contra un doble de `requests`.
Necesitan Django + requests (dentro del contenedor web ya están).

    python tests/test_llm.py
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from django.test import override_settings  # noqa: E402

from referencias.services import bonsai, llm  # noqa: E402

POST = "referencias.services.llm.requests.post"
GET = "referencias.services.llm.requests.get"

ENTORNO = {
    "BONSAI_BASE_URL": "http://env-default:8080/v1",
    "BONSAI_MODEL": "ternary-bonsai-8b",
    "BONSAI_API_KEY": "",
    "BONSAI_ENABLED": True,
}


def _respuesta(status=200, dato=None, texto="", cabeceras=None):
    """Doble de requests.Response con lo que el módulo llega a usar."""
    r = Mock(spec=requests.Response)
    r.status_code = status
    r.text = texto
    r.url = "http://doble/v1/chat/completions"
    r.headers = cabeceras or {}
    r.json.return_value = dato if dato is not None else {}
    return r


def _chat(contenido, modelo="m", **mensaje):
    return {"model": modelo, "choices": [
        {"message": dict(mensaje, content=contenido), "finish_reason": "stop"}]}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="doi2bib_llm_")
        self.addCleanup(tmp.cleanup)
        self.archivo = Path(tmp.name) / "llm_settings.json"
        ctx = override_settings(
            LLM_SETTINGS_FILE=str(self.archivo), **ENTORNO)
        ctx.enable()
        self.addCleanup(ctx.disable)
        llm.invalidar_cache()
        self.addCleanup(llm.invalidar_cache)


class ConfigEfectiva(Base):
    def test_sin_archivo_usa_el_entorno(self):
        self.assertEqual(llm.config(), {
            "base_url": "http://env-default:8080/v1",
            "model": "ternary-bonsai-8b", "enabled": True,
            "api_key": None, "source": "env"})

    def test_guardar_crea_override_visible_en_caliente(self):
        cfg = llm.guardar(base_url="http://ollama:11434/v1/", model="qwen3:8b")
        self.assertEqual(cfg["source"], "archivo")
        self.assertEqual(cfg["base_url"], "http://ollama:11434/v1")  # sin /
        self.assertEqual(cfg["model"], "qwen3:8b")
        self.assertEqual(llm.config()["model"], "qwen3:8b")  # sin reinicio
        self.assertEqual(
            json.loads(self.archivo.read_text(encoding="utf-8"))["model"],
            "qwen3:8b")
        if os.name == "posix":  # Windows no tiene permisos POSIX
            self.assertEqual(self.archivo.stat().st_mode & 0o777, 0o600)

    def test_parcial_conserva_lo_actual(self):
        llm.guardar("http://a:1/v1", "m1", True)
        cfg = llm.guardar(model="m2")  # solo cambia el modelo
        self.assertEqual((cfg["base_url"], cfg["model"], cfg["enabled"]),
                         ("http://a:1/v1", "m2", True))

    def test_rechaza_lo_invalido_y_no_deja_archivo(self):
        for kwargs in ({"base_url": "vllm:8000"},            # sin esquema
                       {"base_url": "http://a b/v1"},        # con espacios
                       {"base_url": "http://x/" * 60},       # demasiado larga
                       {"model": "   "},                     # vacío
                       {"model": "m" * 200},
                       {"api_key": "k" * 600}):
            with self.assertRaises(llm.LLMConfigError):
                llm.guardar(**kwargs)
        self.assertFalse(self.archivo.exists())

    def test_archivo_corrupto_cae_al_entorno(self):
        self.archivo.write_text("{no json", encoding="utf-8")
        self.assertEqual(llm.config()["source"], "env")

    def test_archivo_sin_esquema_cae_al_entorno(self):
        self.archivo.write_text('{"base_url": "ftp://x", "model": "m"}',
                                encoding="utf-8")
        cfg = llm.config()
        self.assertEqual((cfg["source"], cfg["base_url"]),
                         ("env", "http://env-default:8080/v1"))

    def test_restablecer_vuelve_al_entorno(self):
        llm.guardar("http://a:1/v1", "m1", False)
        cfg = llm.restablecer()
        self.assertEqual(cfg["source"], "env")
        self.assertEqual(cfg["model"], "ternary-bonsai-8b")
        self.assertTrue(cfg["enabled"])
        self.assertFalse(self.archivo.exists())
        llm.restablecer()  # sin archivo: no lanza

    def test_editar_el_archivo_a_mano_se_ve_sin_reiniciar(self):
        llm.config()
        self.archivo.write_text(
            '{"base_url": "http://a:1/v1", "model": "a-mano", "enabled": true}',
            encoding="utf-8")
        self.assertEqual(llm.config()["model"], "a-mano")

    def test_apagado_no_toca_la_red(self):
        llm.guardar(enabled=False)
        with patch("referencias.services.bonsai.requests.get") as get, \
                patch(POST) as post:
            self.assertFalse(bonsai.disponible())
            self.assertIsNone(bonsai._post_chat("s", "u"))
            get.assert_not_called()
            post.assert_not_called()


class Clave(Base):
    def test_se_guarda_y_el_parcial_la_conserva(self):
        cfg = llm.guardar("https://nube.api/v1", "glm-5.3-flash",
                          api_key="sk-secreta")
        self.assertEqual(cfg["api_key"], "sk-secreta")
        self.assertEqual(llm.guardar(model="otro")["api_key"], "sk-secreta")
        # regresión: el guardado parcial reescribía el JSON sin la clave
        self.assertEqual(
            json.loads(self.archivo.read_text(encoding="utf-8"))["api_key"],
            "sk-secreta")

    def test_vacia_borra_y_ausente_no_toca(self):
        llm.guardar("https://nube.api/v1", "m1", api_key="sk-vieja")
        self.assertEqual(llm.guardar(enabled=False)["api_key"], "sk-vieja")
        self.assertIsNone(llm.guardar(api_key="")["api_key"])

    def test_guardar_sin_clave_no_duplica_la_del_entorno(self):
        with override_settings(BONSAI_API_KEY="sk-del-entorno"):
            llm.invalidar_cache()
            cfg = llm.guardar("https://nube.api/v1", "m1")  # sin api_key
            self.assertEqual(cfg["api_key"], "sk-del-entorno")  # sigue vigente
            llm.invalidar_cache()
            # …pero no se copia al archivo: rotar la del .env surte efecto
            self.assertIsNone(
                json.loads(self.archivo.read_text(encoding="utf-8"))["api_key"])
            self.assertEqual(llm.publica()["api_key_source"], "env")

    def test_publica_nunca_lleva_la_clave(self):
        llm.guardar("https://api.z.ai/api/coding/paas/v4", "glm-5.3-flash",
                    api_key="sk-secreta")
        p = llm.publica()
        self.assertNotIn("api_key", p)
        self.assertNotIn("sk-secreta", json.dumps(p))
        self.assertTrue(p["has_api_key"])
        self.assertEqual(p["api_key_source"], "ajustes")
        self.assertEqual(p["proveedor"], "zai-glm")
        self.assertEqual(p["host"], "api.z.ai")
        self.assertEqual(p["env_default"]["model"], "ternary-bonsai-8b")


class Cliente(Base):
    """Lo que usa el pipeline: cabeceras, thinking de GLM y fail-soft."""

    NUBE = {"base_url": "https://api.z.ai/api/coding/paas/v4",
            "model": "glm-5.3-flash", "enabled": True,
            "api_key": "sk-secreta", "source": "env"}
    LOCAL = {"base_url": "http://bonsai:8080/v1", "model": "ternary-bonsai-8b",
             "enabled": True, "api_key": None, "source": "env"}

    def test_nube_envia_bearer(self):
        with patch(POST, return_value=_respuesta(dato=_chat("hola"))) as post:
            texto = llm.chat(self.NUBE, "sistema", "usuario", timeout=5,
                             max_tokens=900)
        self.assertEqual(texto, "hola")
        post.assert_called_once_with(
            "https://api.z.ai/api/coding/paas/v4/chat/completions",
            json={"model": "glm-5.3-flash", "temperature": 0.2,
                  "max_tokens": 900, "stream": False,
                  "thinking": {"type": "disabled"},
                  "messages": [{"role": "system", "content": "sistema"},
                               {"role": "user", "content": "usuario"}]},
            headers={"Authorization": "Bearer sk-secreta"}, timeout=5)

    def test_local_sin_clave_ni_thinking(self):
        with patch(POST, return_value=_respuesta(dato=_chat("x"))) as post:
            llm.chat(self.LOCAL, "s", "u", timeout=5)
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["headers"], {})
        self.assertNotIn("thinking", kwargs["json"])

    def test_content_vacio_cae_a_reasoning_content(self):
        dato = _chat("", reasoning_content="  el texto  ")
        with patch(POST, return_value=_respuesta(dato=dato)):
            self.assertEqual(llm.chat(self.LOCAL, "s", "u", timeout=5),
                             "el texto")

    def test_200_sin_texto_es_error(self):
        with patch(POST, return_value=_respuesta(dato=_chat(None))):
            with self.assertRaises(llm.LLMError):
                llm.chat(self.LOCAL, "s", "u", timeout=5)

    def test_429_reintenta_una_vez(self):
        resp = [_respuesta(429, texto="lento", cabeceras={"Retry-After": "1"}),
                _respuesta(dato=_chat("ya"))]
        with patch(POST, side_effect=resp) as post, \
                patch("referencias.services.llm.time.sleep") as dormir:
            self.assertEqual(llm.chat(self.NUBE, "s", "u", timeout=5), "ya")
        self.assertEqual(post.call_count, 2)
        dormir.assert_called_once_with(1.0)

    def test_429_persistente_es_error(self):
        with patch(POST, return_value=_respuesta(429, texto="cuota")) as post, \
                patch("referencias.services.llm.time.sleep"):
            with self.assertRaises(llm.LLMError) as ctx:
                llm.chat(self.NUBE, "s", "u", timeout=5)
        self.assertEqual(post.call_count, 2)
        self.assertIn("HTTP 429", str(ctx.exception))
        self.assertIn("cuota", str(ctx.exception))

    def test_401_no_reintenta(self):
        with patch(POST, return_value=_respuesta(401, texto="bad key")) as post:
            with self.assertRaises(llm.LLMError) as ctx:
                llm.chat(self.NUBE, "s", "u", timeout=5)
        self.assertEqual(post.call_count, 1)
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn("sk-secreta", str(ctx.exception))

    def test_error_de_red_se_normaliza(self):
        with patch(POST, side_effect=requests.ConnectionError("sin red")):
            with self.assertRaises(llm.LLMError) as ctx:
                llm.chat(self.LOCAL, "s", "u", timeout=5)
        self.assertIn("ConnectionError", str(ctx.exception))

    def test_adjudicar_borde_con_respuesta_realista(self):
        dato = _chat('<think>comparando…</think>\n{"veredicto": "mismo", '
                     '"motivo": "solo cambia el subtitulo"}')
        with patch(POST, return_value=_respuesta(dato=dato)):
            v = bonsai.adjudicar_borde(
                {"titulo": "Three-dimensional MRI of fractures",
                 "autor": "Perez, A"},
                "@article{x, title={Three-Dimensional MRI of Fractures: a review},"
                " author={Perez, A}, year={2020},}", 0.87, [])
        self.assertEqual(v["veredicto"], "mismo")
        self.assertEqual(v["motivo"], "solo cambia el subtitulo")

    def test_veredicto_fuera_de_vocabulario_no_cuenta(self):
        with patch(POST, return_value=_respuesta(
                dato=_chat('{"veredicto": "quizas", "motivo": "x"}'))):
            self.assertIsNone(bonsai.adjudicar_borde(
                {"titulo": "A", "autor": "B"}, "@article{x, title={A}}", 0.7, []))

    def test_rankear_candidatos_ordena_y_completa(self):
        cands = [{"doi": "a"}, {"doi": "b"}, {"doi": "c"}]
        with patch(POST, return_value=_respuesta(
                dato=_chat('{"orden": [1, 0], "motivo": "b primero"}'))):
            ordenados, v = bonsai.rankear_candidatos(
                {"titulo": "T", "autor": "A", "anio": "2020"}, cands)
        self.assertEqual([c["doi"] for c in ordenados], ["b", "a", "c"])
        self.assertEqual(v["motivo"], "b primero")
        self.assertEqual(bonsai.rankear_candidatos({}, []), (None, None))

    def test_fallo_del_endpoint_devuelve_none(self):
        with patch(POST, side_effect=requests.Timeout("lento")):
            self.assertIsNone(bonsai._post_chat("s", "u"))
            self.assertIsNone(bonsai.adjudicar_borde(
                {"titulo": "A", "autor": "B"}, "@article{x, title={A}}", 0.7, []))

    def test_disponible_sondea_models_con_la_clave(self):
        with patch("referencias.services.bonsai.requests.get",
                   return_value=_respuesta(200)) as get:
            llm.guardar(self.NUBE["base_url"], "glm-5.3-flash",
                        api_key="sk-secreta")
            self.assertTrue(bonsai.disponible())
        self.assertEqual(get.call_args.args[0],
                         "https://api.z.ai/api/coding/paas/v4/models")
        self.assertEqual(get.call_args.kwargs["headers"],
                         {"Authorization": "Bearer sk-secreta"})
        with patch("referencias.services.bonsai.requests.get",
                   return_value=_respuesta(401)):
            self.assertFalse(bonsai.disponible())
        with patch("referencias.services.bonsai.requests.get",
                   side_effect=requests.ConnectionError("x")):
            self.assertFalse(bonsai.disponible())


class Sondeos(Base):
    def test_listar_modelos(self):
        llm.guardar("https://api.z.ai/api/coding/paas/v4", "glm-5.3-flash",
                    api_key="sk-secreta")
        with patch(GET, return_value=_respuesta(
                200, {"data": [{"id": "glm-5.3"}, {"id": "glm-5.3-flash"}, {}]})) as get:
            self.assertEqual(llm.listar_modelos(), ["glm-5.3", "glm-5.3-flash"])
        self.assertEqual(get.call_args.args[0],
                         "https://api.z.ai/api/coding/paas/v4/models")

    def test_listar_modelos_401_es_error_de_config(self):
        with patch(GET, return_value=_respuesta(401, texto="unauthorized")):
            with self.assertRaises(llm.LLMConfigError) as ctx:
                llm.listar_modelos(base_url="https://api.z.ai/api/coding/paas/v4",
                                   api_key="mal")
        self.assertIn("HTTP 401", str(ctx.exception))

    def test_verificar_ok(self):
        with patch(POST, return_value=_respuesta(
                200, {"model": "glm-5.3-flash",
                      "choices": [{"message": {"content": "OK"},
                                   "finish_reason": "stop"}]})) as post:
            r = llm.verificar(base_url="https://api.z.ai/api/coding/paas/v4",
                              model="glm-5.3-flash", api_key="sk")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["model"], r["respuesta"]), ("glm-5.3-flash", "OK"))
        self.assertIsInstance(r["elapsed_ms"], int)
        self.assertEqual(post.call_args.kwargs["headers"],
                         {"Authorization": "Bearer sk"})
        self.assertEqual(post.call_args.kwargs["json"]["max_tokens"], 256)

    def test_verificar_fallo(self):
        with patch(POST, return_value=_respuesta(404, texto="model not found")):
            r = llm.verificar(base_url="http://a:1/v1", model="inexistente")
        self.assertFalse(r["ok"])
        self.assertIn("HTTP 404", r["detail"])

    def test_verificar_no_guarda(self):
        with patch(POST, return_value=_respuesta(dato=_chat("OK"))):
            llm.verificar(base_url="http://otro:1/v1", model="m2", api_key="k2")
        self.assertFalse(self.archivo.exists())
        self.assertEqual(llm.config()["base_url"], "http://env-default:8080/v1")

    def test_verificar_url_invalida(self):
        with patch(POST) as post:
            r = llm.verificar(base_url="ftp://x")
        self.assertFalse(r["ok"])
        self.assertIn("http", r["detail"])
        post.assert_not_called()


class Utilidades(unittest.TestCase):
    def test_es_glm(self):
        for url in ("https://api.z.ai/api/coding/paas/v4",
                    "https://open.bigmodel.cn/api/paas/v4",
                    "http://Z.AI/v1"):
            self.assertTrue(llm.es_glm(url), url)
        for url in ("https://z.ai.evil.com/v1", "https://notz.ai/v1",
                    "http://bonsai:8080/v1", "https://api.deepseek.com/v1", ""):
            self.assertFalse(llm.es_glm(url), url)

    def test_host(self):
        self.assertEqual(llm.host("https://api.z.ai/api/coding/paas/v4"), "api.z.ai")
        self.assertEqual(llm.host("http://host.docker.internal:4687/v1"),
                         "host.docker.internal")

    def test_cabeceras(self):
        self.assertEqual(llm.cabeceras(None), {})
        self.assertEqual(llm.cabeceras("  "), {})
        self.assertEqual(llm.cabeceras(" sk "), {"Authorization": "Bearer sk"})

    def test_proveedores_son_consistentes(self):
        ids = [p["id"] for p in llm.PROVEEDORES]
        urls = [p["url"] for p in llm.PROVEEDORES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(urls), len(set(urls)))
        for p in llm.PROVEEDORES:
            self.assertEqual(llm.proveedor_de_url(p["url"] + "/"), p["id"])
        self.assertEqual(llm.proveedor_de_url("http://otro:9/v1"), "custom")
        self.assertEqual(llm.PROVEEDORES[-1]["id"], "custom")  # el select lo espera al final
        # el preset por defecto del stack es el LLM que trae el compose
        stack = next(p for p in llm.PROVEEDORES if p["id"] == "bonsai-stack")
        self.assertEqual(stack["url"], "http://bonsai:8080/v1")
        glm = next(p for p in llm.PROVEEDORES if p["id"] == "zai-glm")
        self.assertEqual(glm["url"], "https://api.z.ai/api/coding/paas/v4")
        self.assertTrue(glm["clave"] and glm["modelo"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
