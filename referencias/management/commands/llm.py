# -*- coding: utf-8 -*-
"""Comando CLI del Modelo LLM: configuración efectiva, prueba real y catálogo.

Uso:
    python manage.py llm              # configuración efectiva (sin la clave)
    python manage.py llm --probar     # un chat completion real (exit 1 si falla)
    python manage.py llm --catalogo   # modelos que ofrece el endpoint

Lo usa el coordinador para verificar un LLM externo desde DENTRO del
contenedor web (con su clave), donde no llega una sonda desde el host.
"""
from django.core.management.base import BaseCommand, CommandError

from referencias.services import llm


class Command(BaseCommand):
    help = ("Configuración efectiva del Modelo LLM (Ajustes o .env); "
            "--probar hace una llamada real y --catalogo lista los modelos.")

    def add_arguments(self, parser):
        parser.add_argument("--probar", action="store_true",
                            help="chat completion mínimo contra el endpoint")
        parser.add_argument("--catalogo", action="store_true",
                            help="lista los modelos del endpoint")

    def handle(self, *args, **options):
        p = llm.publica(llm.config())
        clave = {"ajustes": "sí (guardada en Ajustes)",
                 "env": "sí (del .env)"}.get(p["api_key_source"], "no")
        self.stdout.write("LLM (%s): %s · modelo %s · %s · clave: %s" % (
            "Ajustes" if p["source"] == "archivo" else ".env",
            p["base_url"], p["model"],
            "activo" if p["enabled"] else "apagado", clave))
        if options["catalogo"]:
            try:
                modelos = llm.listar_modelos()
            except llm.LLMConfigError as exc:
                raise CommandError("Catálogo: %s" % exc)
            self.stdout.write("Catálogo (%d): %s"
                              % (len(modelos), ", ".join(modelos)))
        if options["probar"]:
            r = llm.verificar()
            if not r["ok"]:
                raise CommandError("Prueba FALLÓ (%d ms): %s"
                                   % (r["elapsed_ms"], r["detail"]))
            self.stdout.write(self.style.SUCCESS(
                "Prueba OK: respondió %s en %d ms — «%s»"
                % (r["model"], r["elapsed_ms"], r["respuesta"])))
