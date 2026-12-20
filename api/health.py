from http.server import BaseHTTPRequestHandler
from api._common import send

class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        send(self, 204, {})

    def do_GET(self):
        send(self, 200, {
            "status": "ok",
            "service": "nnc-live",
            "evidencia_deteccion": "E1 (no validada)",
            "autoria": "Lázaro López Paz, El Prat de Llobregat, Barcelona, España (ORCID 0000-0001-8601-1963), con asistencia de IA",
        })
