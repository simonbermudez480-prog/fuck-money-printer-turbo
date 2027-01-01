"""Cortes de internet: esperar a que vuelva en lugar de gastar todas las alternativas en unos segundos."""
import re
import socket
import time

from src.logger import logger

WAIT_S, CHECK_S = 300, 5
_OFFLINE = re.compile(r"getaddrinfo|name resolution|NameResolution|Name or service not known|unreachable|Errno 1100[1-4]|WinError 100(?:50|51|65)", re.I)


def _online() -> bool:
    try:
        socket.create_connection(("generativelanguage.googleapis.com", 443), timeout=4).close()
        return True
    except OSError:
        return False


def back_online(error: Exception) -> bool:
    """
    False si el fallo no se debe a la red. Si es un corte, espera a que vuelva y devuelve True para repetir la misma
    petición; si no vuelve, lanza ConnectionError con el motivo real.
    """
    if not _OFFLINE.search(str(error)):
        return False
    logger.warning("Se cortó la conexión a internet. Esperando hasta {} minutos a que vuelva...", WAIT_S // 60)
    for _ in range(WAIT_S // CHECK_S):
        if _online():
            logger.info("Conexión recuperada. Se repite la petición.")
            return True
        time.sleep(CHECK_S)
    raise ConnectionError(f"Se cortó la conexión a internet y no volvió en {WAIT_S // 60} minutos. Revisa la red y vuelve a crear el video.")
