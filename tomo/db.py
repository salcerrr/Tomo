"""
Conexión a PostgreSQL y migraciones del esquema.

- Un pool de conexiones compartido por toda la app (Flask atiende cada
  pedido en un hilo distinto y las búsquedas largas corren en hilos de
  fondo). No usa hilos de mantenimiento en segundo plano para evitar
  bloqueos con servidores WSGI prefork y bases serverless (Neon).
- Las migraciones son archivos SQL numerados en migrations/. Se aplican
  una sola vez, en orden, al iniciar la app.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from tomo.config import DATABASE_URL, MIGRATIONS_DIR

log = logging.getLogger("tomo.db")

# Cuánto esperar a que PostgreSQL esté disponible al arrancar (por
# ejemplo, mientras termina de iniciar Docker o despierta Neon).
STARTUP_WAIT_SECONDS = 30

# Tiempos del pool ajustados para bases serverless (Neon suspende tras 5 min
# sin actividad y los NAT/proxies cortan sockets inactivos silenciosamente).
CONNECT_TIMEOUT_SECONDS = 10
POOL_MAX_SIZE = 10
POOL_TIMEOUT_SECONDS = 25
POOL_MAX_IDLE_SECONDS = 180
POOL_MAX_LIFETIME_SECONDS = 1800

# Número arbitrario para que dos procesos no migren a la vez.
_MIGRATION_LOCK_ID = 727274

_pool: _SimplePool | None = None
_pool_lock = threading.Lock()

_ready = False
_ready_lock = threading.Lock()


class DatabaseError(Exception):
    pass


class _PoolTimeout(Exception):
    pass


class _ConnectError(Exception):
    pass


def _masked_url() -> str:

    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1:***@", DATABASE_URL)


def _is_local_database() -> bool:

    return any(
        host in DATABASE_URL
        for host in ("@localhost", "@127.0.0.1", "@[::1]", "@db:")
    )


def _close_quietly(conn: psycopg.Connection[Any]) -> None:

    try:
        if not conn.closed:
            conn.close()
    except Exception:
        pass


def _is_connection_alive(conn: psycopg.Connection[Any]) -> bool:
    """Verifica rápidamente que una conexión reutilizada siga viva."""

    if conn.closed:
        return False

    try:

        if conn.autocommit:
            conn.execute("")
        else:
            conn.autocommit = True
            try:
                conn.execute("")
            finally:
                conn.autocommit = False

        return True

    except Exception:
        return False


class _SimplePool:
    """
    Pool LIFO acotado sin hilos de fondo.

    - Reutiliza conexiones calientes mientras estén sanas y por debajo de
      max_idle / max_lifetime.
    - Abre conexiones directamente en el hilo que las pide (inmune a
      fork() y a hilos de mantenimiento trabados).
    - Limita la concurrencia con un semáforo acotado.
    """

    def __init__(
        self,
        conninfo: str,
        *,
        max_size: int = POOL_MAX_SIZE,
        max_idle: float = POOL_MAX_IDLE_SECONDS,
        max_lifetime: float = POOL_MAX_LIFETIME_SECONDS,
        connect_timeout: int = CONNECT_TIMEOUT_SECONDS,
    ) -> None:

        self._conninfo = conninfo
        self._max_size = max_size
        self._max_idle = max_idle
        self._max_lifetime = max_lifetime
        self._connect_timeout = connect_timeout

        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max_size)
        self._idle: list[tuple[psycopg.Connection[Any], float, float]] = []
        self._closed = False

        self._in_use = 0
        self._opened = 0
        self._reused = 0
        self._discarded = 0

    @property
    def pid(self) -> int:
        return self._pid

    def _open_connection(self) -> psycopg.Connection[Any]:

        last_error: Exception | None = None

        for attempt in range(2):

            try:

                conn = psycopg.connect(
                    self._conninfo,
                    row_factory=dict_row,
                    connect_timeout=self._connect_timeout,
                    keepalives=1,
                    keepalives_idle=30,
                    keepalives_interval=10,
                    keepalives_count=3,
                )

                with self._lock:
                    self._opened += 1

                return conn

            except psycopg.OperationalError as error:

                last_error = error
                detail = str(error).strip().splitlines()[-1]

                log.warning(
                    "Error conectando a PostgreSQL (intento %s/2): %s",
                    attempt + 1,
                    detail,
                )

                if attempt == 0:
                    time.sleep(1)

        raise _ConnectError(str(last_error)) from last_error

    def _checkout(self) -> tuple[psycopg.Connection[Any], float]:

        while True:

            candidate = None

            with self._lock:
                if self._idle:
                    candidate = self._idle.pop()

            if candidate is None:
                return self._open_connection(), time.monotonic()

            conn, created_at, last_used = candidate
            now = time.monotonic()

            expired = (
                now - last_used > self._max_idle
                or now - created_at > self._max_lifetime
            )

            if not expired and _is_connection_alive(conn):
                with self._lock:
                    self._reused += 1
                return conn, created_at

            _close_quietly(conn)

            with self._lock:
                self._discarded += 1

    def _checkin(self, conn: psycopg.Connection[Any], created_at: float) -> None:

        now = time.monotonic()

        reusable = (
            not self._closed
            and not conn.closed
            and not conn.autocommit
            and conn.pgconn.transaction_status == TransactionStatus.IDLE
            and now - created_at <= self._max_lifetime
        )

        if reusable:
            with self._lock:
                if not self._closed:
                    self._idle.append((conn, created_at, now))
                    return

        _close_quietly(conn)

        with self._lock:
            self._discarded += 1

    @contextmanager
    def connection(self, timeout: float = POOL_TIMEOUT_SECONDS):

        if not self._slots.acquire(timeout=timeout):
            raise _PoolTimeout(f"sin conexión disponible tras {timeout:.1f} s")

        with self._lock:
            self._in_use += 1

        conn: psycopg.Connection[Any] | None = None
        created_at = 0.0

        try:

            conn, created_at = self._checkout()

            try:
                yield conn

            except BaseException:

                if not conn.closed:
                    try:
                        conn.rollback()
                    except Exception:
                        _close_quietly(conn)

                raise

            else:

                if (
                    not conn.closed
                    and conn.pgconn.transaction_status != TransactionStatus.IDLE
                ):
                    conn.commit()

        finally:

            if conn is not None:
                self._checkin(conn, created_at)

            with self._lock:
                self._in_use -= 1

            self._slots.release()

    def get_stats(self) -> dict[str, int]:

        with self._lock:
            return {
                "pid": self._pid,
                "max_size": self._max_size,
                "idle": len(self._idle),
                "in_use": self._in_use,
                "opened": self._opened,
                "reused": self._reused,
                "discarded": self._discarded,
            }

    def close(self) -> None:

        with self._lock:
            self._closed = True
            conns = [conn for conn, _, _ in self._idle]
            self._idle.clear()

        for conn in conns:
            _close_quietly(conn)


def wait_for_database(seconds: float = STARTUP_WAIT_SECONDS) -> None:
    """Reintenta conectarse hasta que PostgreSQL responda o se acabe el tiempo."""

    deadline = time.monotonic() + seconds
    last_error = None

    while True:

        try:

            with psycopg.connect(
                DATABASE_URL, connect_timeout=CONNECT_TIMEOUT_SECONDS
            ):
                return

        except psycopg.OperationalError as error:

            last_error = error

            if time.monotonic() >= deadline:
                break

            time.sleep(1)

    detail = str(last_error).strip().splitlines()[-1] if last_error else ""

    hint = (
        "Revisá que PostgreSQL esté corriendo (con Docker: "
        "'docker compose up -d') y que DATABASE_URL sea correcta. "
        "Más info en el README."
        if _is_local_database()
        else "Revisá que DATABASE_URL sea correcta y que la base externa "
        "esté accesible."
    )

    raise DatabaseError(
        "No pude conectarme a PostgreSQL.\n"
        f"  Dirección: {_masked_url()}\n"
        f"  Detalle:   {detail}\n"
        f"{hint}"
    )


def get_pool() -> _SimplePool:

    global _pool

    current_pid = os.getpid()

    if _pool is None or _pool.pid != current_pid:

        with _pool_lock:

            if _pool is None or _pool.pid != current_pid:

                pool = _SimplePool(DATABASE_URL)

                atexit.register(close)

                _pool = pool

    assert _pool is not None

    return _pool


@contextmanager
def connection():
    """
    Entrega una conexión del pool. Si el bloque termina bien, confirma la
    transacción; si lanza una excepción, la deshace.
    """

    pool = get_pool()

    try:

        with pool.connection(timeout=POOL_TIMEOUT_SECONDS) as conn:
            yield conn

    except _PoolTimeout:

        log.error(
            "PoolTimeout en PostgreSQL (stats=%s)",
            pool.get_stats(),
        )

        hint = (
            "Si acabás de crear el contenedor, esperá un minuto y volvé a "
            "intentar. Si sigue igual, mirá 'docker logs tomo-db'."
            if _is_local_database()
            else "Si la base de datos estaba dormida o saturada, volvé a "
            "intentar en unos segundos."
        )

        raise DatabaseError(
            "PostgreSQL no respondió a tiempo.\n"
            f"  Dirección: {_masked_url()}\n"
            f"{hint}"
        ) from None

    except _ConnectError as error:

        detail = str(error).strip().splitlines()[-1] if str(error) else ""

        log.error(
            "No se pudo abrir conexión a PostgreSQL (%s) stats=%s",
            detail,
            pool.get_stats(),
        )

        raise DatabaseError(
            "No pude conectarme a PostgreSQL.\n"
            f"  Dirección: {_masked_url()}\n"
            f"  Detalle:   {detail}"
        ) from None


@contextmanager
def advisory_lock(key: int):
    """
    Candado de PostgreSQL para que una tarea no corra dos veces a la vez,
    ni siquiera desde procesos distintos (la app web y un cron, por ejemplo).

        with db.advisory_lock(123) as obtained:
            if obtained:
                ...  # somos los únicos corriendo esto

    No espera: entrega False si otro ya lo tiene. El candado vive en una
    conexión propia y se libera solo si el proceso se cae.
    """

    with connection() as conn:

        obtained = bool(
            conn.execute(
                "SELECT pg_try_advisory_lock(%s) AS ok", (key,)
            ).fetchone()["ok"]
        )

        # Cierra la transacción; el candado de sesión sigue tomado.
        conn.commit()

        try:

            yield obtained

        finally:

            if obtained and not conn.closed:

                try:
                    conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
                    conn.commit()
                except psycopg.Error:
                    log.warning(
                        "No se pudo liberar el candado %s (la conexión se cerró)",
                        key,
                    )


def migrate() -> list[str]:
    """Aplica las migraciones pendientes. Devuelve los nombres aplicados."""

    applied_now = []

    with connection() as conn:

        # El lock se libera solo al terminar la transacción.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK_ID,))

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version     INTEGER PRIMARY KEY,
                name        TEXT        NOT NULL,
                applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )

        done = {
            row["version"]
            for row in conn.execute("SELECT version FROM schema_migrations")
        }

        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):

            version = int(path.name.split("_", 1)[0])

            if version in done:
                continue

            log.info("Aplicando migración %s", path.name)

            # El SQL sale de nuestros propios archivos de migrations/.
            conn.execute(path.read_text(encoding="utf-8"))  # type: ignore[arg-type]

            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                (version, path.name),
            )

            applied_now.append(path.name)

    return applied_now


def ensure_ready() -> None:
    """Espera a la base y deja el esquema al día. Se puede llamar varias veces."""

    global _ready

    if _ready:
        return

    with _ready_lock:

        if _ready:
            return

        wait_for_database()
        migrate()

        _ready = True


def close() -> None:

    global _pool, _ready

    with _pool_lock:

        if _pool is not None:
            _pool.close()
            _pool = None

    _ready = False
