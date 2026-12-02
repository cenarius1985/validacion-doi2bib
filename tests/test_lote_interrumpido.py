#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests de la corrida viva: latido, lote interrumpido por un reinicio del
servidor y su reanudación (services/pipeline.py).

Sin red ni base de datos: la corrida se sustituye por un doble de
`pipeline._correr` y los lotes son instancias sin guardar.

    python tests/test_lote_interrumpido.py
"""
import asyncio
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()  # los modelos exigen el registro de apps cargado

from django.test import override_settings  # noqa: E402

from referencias.models import Lote  # noqa: E402
from referencias.services import pipeline  # noqa: E402

CORRER = "referencias.services.pipeline._correr"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="doi2bib_latido_")
        self.addCleanup(tmp.cleanup)
        ctx = override_settings(MEDIA_ROOT=tmp.name)
        ctx.enable()
        self.addCleanup(ctx.disable)
        pipeline._ACTIVAS.clear()
        self.addCleanup(pipeline._ACTIVAS.clear)

    @staticmethod
    def lote(pk=7, estado="en_curso"):
        return Lote(pk=pk, estado=estado)

    def tocar(self, pk, hace=0.0):
        """Deja un latido del lote `pk` con la antigüedad pedida (s)."""
        ruta = pipeline.ruta_latido(pk)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text("x")
        momento = time.time() - hace
        os.utime(ruta, (momento, momento))
        return ruta

    def doble(self, llamadas, falla=False):
        """Sustituye la corrida: anota el arranque, deja latido y, si se
        pide, falla como fallaría una corrida real."""
        base = self

        async def _correr(lote_id):
            llamadas.append(lote_id)
            # Ya está registrado: la propia corrida se ve "corriendo".
            base.assertTrue(pipeline.corriendo(base.lote(pk=lote_id)))
            base.tocar(lote_id)
            if falla:
                raise RuntimeError("fallo de prueba")

        return patch(CORRER, new=_correr)


class Latido(Base):
    def test_sin_latido_nadie_corre(self):
        self.assertFalse(pipeline.corriendo(self.lote()))

    def test_latido_reciente_esta_corriendo(self):
        self.tocar(7, hace=5)
        self.assertTrue(pipeline.corriendo(self.lote()))

    def test_latido_viejo_ya_no_corre(self):
        self.tocar(7, hace=pipeline.LATIDO_TOLERANCIA_S + 10)
        self.assertFalse(pipeline.corriendo(self.lote()))

    def test_en_este_proceso_corre_sin_latido(self):
        pipeline._ACTIVAS.add(7)
        self.assertTrue(pipeline.corriendo(self.lote()))

    def test_el_latido_de_otro_lote_no_cuenta(self):
        self.tocar(7)
        self.assertFalse(pipeline.corriendo(self.lote(pk=8)))

    def test_la_tarea_de_latido_escribe_y_se_mantiene(self):
        async def un_rato():
            tarea = asyncio.ensure_future(pipeline._latido(7))
            await asyncio.sleep(0.05)
            self.assertTrue(pipeline.ruta_latido(7).exists())
            self.assertTrue(pipeline.corriendo(self.lote()))
            tarea.cancel()

        asyncio.run(un_rato())


class Interrumpido(Base):
    def test_en_curso_sin_corrida_esta_interrumpido(self):
        self.assertTrue(pipeline.interrumpido(self.lote(estado="en_curso")))

    def test_en_curso_con_latido_reciente_no(self):
        self.tocar(7)
        self.assertFalse(pipeline.interrumpido(self.lote(estado="en_curso")))

    def test_los_otros_estados_nunca(self):
        for estado in ("pendiente", "finalizado", "error"):
            self.assertFalse(pipeline.interrumpido(self.lote(estado=estado)))


class EjecutarLote(Base):
    def test_al_terminar_queda_sin_latido_y_desregistrado(self):
        llamadas = []
        with self.doble(llamadas):
            pipeline.ejecutar_lote(7)
        self.assertEqual(llamadas, [7])
        self.assertFalse(pipeline.ruta_latido(7).exists())
        self.assertNotIn(7, pipeline._ACTIVAS)
        self.assertTrue(pipeline.interrumpido(self.lote()))  # sin corrida viva

    def test_si_la_corrida_falla_tambien_se_limpia(self):
        llamadas = []
        ruido = io.StringIO()
        with self.doble(llamadas, falla=True), patch.object(pipeline, "Lote") as L, \
                contextlib.redirect_stderr(ruido):
            L.objects.get.return_value = Mock(log="")  # lote tras el fallo
            pipeline.ejecutar_lote(7)
        self.assertEqual(llamadas, [7])
        L.objects.get.return_value.save.assert_called_once()
        self.assertFalse(pipeline.ruta_latido(7).exists())
        self.assertNotIn(7, pipeline._ACTIVAS)

    def test_doble_arranque_en_el_mismo_proceso_se_ignora(self):
        llamadas = []

        async def largo(lote_id):
            llamadas.append(lote_id)
            await asyncio.sleep(0.3)

        with patch(CORRER, new=largo):
            hilo = threading.Thread(target=pipeline.ejecutar_lote, args=(7,))
            hilo.start()
            try:
                for _ in range(20):  # espera a que esté registrado
                    if llamadas:
                        break
                    time.sleep(0.01)
                pipeline.ejecutar_lote(7)  # segundo clic: no se duplica
            finally:
                hilo.join()
        self.assertEqual(llamadas, [7])


if __name__ == "__main__":
    unittest.main(verbosity=2)
