"""
Tests de integración del repositorio de pasos (pasos_repository.py).

Corren contra la base de datos de prueba usando las fixtures `conn` y
`datos_base` de conftest.py (cada test hace rollback al terminar).

Casos cubiertos:
    1. Una re-entrada del mismo vehículo dentro de la ventana mínima se descarta.
    2. Pasada esa ventana, el mismo vehículo sí registra un paso nuevo.
    3. Otro vehículo en la misma estación+ruta se registra normalmente.
    4. La poda conserva solo los N más recientes de SU combinación
       estación+ruta y no toca las demás.

Dependencias:
    - pytest.
    - app.repositories.pasos_repository.
"""

from datetime import datetime, timedelta, timezone

from app.entities.paso import PasoRegistrado
from app.repositories.pasos_repository import (
    MINUTOS_MINIMOS_ENTRE_PASOS,
    insertar_paso,
    podar_pasos,
)

AHORA = datetime.now(timezone.utc)


def _paso(vehicle_id="v001", estacion_id="est001", route_id="r001", minutos=0):
    """Crea un paso detectado `minutos` después de AHORA."""
    return PasoRegistrado(
        estacion_id=estacion_id,
        route_id=route_id,
        vehicle_id=vehicle_id,
        label="1234",
        detectado_en=AHORA + timedelta(minutes=minutos),
    )


async def _contar(conn, estacion_id="est001", route_id="r001") -> int:
    """Cuenta los pasos registrados de una combinación estación+ruta."""
    return await conn.fetchval(
        "SELECT count(*) FROM pasos_registrados WHERE estacion_id = $1 AND route_id = $2",
        estacion_id,
        route_id,
    )


async def test_reentrada_del_mismo_vehiculo_se_descarta(conn, datos_base):
    """
    Escenario: el GPS saca al vehículo del radio y lo vuelve a meter un
    minuto después. El segundo paso es falso y no debe registrarse.
    """
    assert await insertar_paso(conn, _paso(minutos=0)) is True
    assert await insertar_paso(conn, _paso(minutos=1)) is False
    assert await _contar(conn) == 1


async def test_mismo_vehiculo_despues_de_la_ventana_si_registra(conn, datos_base):
    """
    Escenario: el mismo vehículo vuelve a pasar cuando ya transcurrió la
    ventana mínima. Es un paso legítimo.
    """
    await insertar_paso(conn, _paso(minutos=0))

    insertado = await insertar_paso(
        conn, _paso(minutos=MINUTOS_MINIMOS_ENTRE_PASOS + 1)
    )

    assert insertado is True
    assert await _contar(conn) == 2


async def test_otro_vehiculo_en_la_misma_estacion_si_registra(conn, datos_base):
    """
    Escenario: dos autobuses distintos de la misma ruta pasan casi juntos
    (bunching). Ambos pasos son reales.
    """
    await insertar_paso(conn, _paso(vehicle_id="v001"))

    assert await insertar_paso(conn, _paso(vehicle_id="v002")) is True
    assert await _contar(conn) == 2


async def test_poda_solo_afecta_a_su_combinacion(conn, datos_base):
    """
    Escenario: se poda est001/r001 a 3 pasos. Deben quedar los 3 más
    recientes de esa combinación y est002/r001 debe quedar intacta.
    """
    for i in range(5):
        await insertar_paso(conn, _paso(vehicle_id=f"v{i}", minutos=i))
    for i in range(2):
        await insertar_paso(
            conn, _paso(vehicle_id=f"v{i}", estacion_id="est002", minutos=i)
        )

    await podar_pasos(conn, "est001", "r001", limite=3)

    restantes = await conn.fetch(
        """
        SELECT vehicle_id FROM pasos_registrados
        WHERE estacion_id = 'est001' AND route_id = 'r001'
        ORDER BY detectado_en DESC
        """
    )
    assert [r["vehicle_id"] for r in restantes] == ["v4", "v3", "v2"]
    assert await _contar(conn, estacion_id="est002") == 2
