"""
Tests de la configuración (app/core/config.py).

Casos cubiertos:
    1. Sin ENVIRONMENT, el entorno es "production" (no expone /docs ni abre CORS).
    2. Un entorno mal escrito ("prod") es un error al arrancar, no un
       entorno desconocido que se comporte como desarrollo.
    3. CORS_ORIGINS se lee como lista JSON.

Se construye Settings(_env_file=None) para no leer el .env de quien corre
los tests.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_sin_environment_es_produccion(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)

    assert Settings(_env_file=None).environment == "production"


def test_environment_invalido_falla(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "prod")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_cors_origins_desde_variable_de_entorno(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", '["https://metrobus.example.com"]')

    assert Settings(_env_file=None).cors_origins == ["https://metrobus.example.com"]
