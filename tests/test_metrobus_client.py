"""
Tests del cliente de SONDA (metrobus_client.py), sin red.

Se reemplaza el transporte de httpx por un MockTransport que responde lo
que cada test indique, para probar cómo reacciona _validar() ante las
respuestas de partnerValidation.

Casos cubiertos:
    1. Respuesta que no es JSON (ej. página HTML de mantenimiento).
    2. JSON sin los campos esperados.
    3. JSON que no es un objeto (ej. una lista).
    4. Respuesta correcta: se cachean ambas URLs y su expiración.

Dependencias:
    - pytest, pytest-mock.
    - httpx.MockTransport.
"""

import httpx
import pytest

from app.services import metrobus_client
from app.services.metrobus_client import ErrorAutenticacionMetrobus, _validar

_AsyncClientReal = httpx.AsyncClient


@pytest.fixture
def sonda_responde(mocker, monkeypatch):
    """
    Configura la respuesta de partnerValidation. Uso:
        sonda_responde(status_code=200, json={...})
        sonda_responde(status_code=200, text="<html>...")
    """
    monkeypatch.setattr(
        metrobus_client.settings, "metrobus_api_login_url", "http://sonda.test/partnerValidation"
    )
    # Estado del módulo limpio en cada test (monkeypatch lo restaura al final)
    monkeypatch.setattr(metrobus_client, "_url_realtime", None)
    monkeypatch.setattr(metrobus_client, "_url_static", None)
    monkeypatch.setattr(metrobus_client, "_expira_en", None)

    def configurar(**respuesta):
        transporte = httpx.MockTransport(lambda request: httpx.Response(**respuesta))
        mocker.patch.object(
            metrobus_client.httpx,
            "AsyncClient",
            lambda **kw: _AsyncClientReal(transport=transporte, **kw),
        )

    return configurar


async def test_respuesta_no_json_lanza_error_de_autenticacion(sonda_responde):
    sonda_responde(status_code=200, text="<html>Mantenimiento</html>")

    with pytest.raises(ErrorAutenticacionMetrobus, match="no devolvió JSON"):
        await _validar()

    assert metrobus_client._url_realtime is None


async def test_json_sin_campos_lanza_error_de_autenticacion(sonda_responde):
    sonda_responde(status_code=200, json={"urlRealTime": "https://s3/rt"})

    with pytest.raises(ErrorAutenticacionMetrobus, match="urlStatic"):
        await _validar()

    # No se queda a medias con una URL nueva y la otra vieja
    assert metrobus_client._url_realtime is None


async def test_json_que_no_es_objeto_lanza_error_de_autenticacion(sonda_responde):
    sonda_responde(status_code=200, json=["urlRealTime", "urlStatic"])

    with pytest.raises(ErrorAutenticacionMetrobus, match="list"):
        await _validar()


async def test_respuesta_correcta_cachea_las_urls(sonda_responde):
    sonda_responde(
        status_code=200,
        json={"urlRealTime": "https://s3/rt", "urlStatic": "https://s3/static.zip"},
    )

    await _validar()

    assert metrobus_client._url_realtime == "https://s3/rt"
    assert metrobus_client._url_static == "https://s3/static.zip"
    assert metrobus_client._expira_en is not None
