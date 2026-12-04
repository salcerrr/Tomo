![Tomo — Biblioteca de manga, catálogo Argentina y lanzamientos](docs/banner.jpg)

# Tomo

Aplicación web full-stack para lectores y coleccionistas de manga en Argentina. A partir de tu exportación de **MyAnimeList**, te permite descubrir mangas en publicación agrupados por revista, cruzar tu lista con el catálogo y calendario de **Ivrea Argentina**, llevar el control visual de tu biblioteca física de tomos y recibir avisos automáticos por email cuando salen tomos nuevos, reediciones o nuevas series de tu lista.

- **Demo en producción:** [tomo-66x2.onrender.com](https://tomo-66x2.onrender.com) *(al correr en el plan gratis de Render, la primera visita tras 15 min sin uso tarda ~30–60 s en despertar).*
- **Stack:** Python 3.12 · Flask · Gunicorn · PostgreSQL (Neon) · HTML / CSS / JavaScript (sin frameworks) · Pillow · Pytest · GitHub Actions · Docker.

---

## Funcionalidades principales

### 1. Descubrir
- Detecta automáticamente las revistas de los mangas que estás leyendo (`Reading`) en tu exportación de MyAnimeList.
- Busca mangas actualmente en publicación por revista usando la API de Tenrai (compatible con Jikan), excluyendo los que ya leés.
- Filtros por género y *theme* con contadores globales sin duplicados, ordenamiento por puntuación o actividad reciente del foro, y caché persistida en PostgreSQL (`api_cache`).

![Vista Descubrir de Tomo con filtros de género, temas y mangas por revista](docs/descubrir.png)

### 2. En Argentina
- Cruza tu lista de MyAnimeList con el catálogo oficial de **Ivrea Argentina**, las listas comunitarias de MAL de mangas publicados en el país y el calendario de `/proximas/`.
- Muestra editorial, cantidad de tomos publicados, estado (*En curso*, *Completa*, *Próximamente*) y las próximas salidas (**nuevo tomo**, **edición especial**, **reedición** y **nueva serie**).
- Permite detectar series nuevas apenas Ivrea las anuncia en `/proximas/` (incluso antes de que exista su ficha completa) y corregir o cargar mangas a mano con prioridad sobre las fuentes automáticas.

![Vista En Argentina de Tomo con próximos lanzamientos, ediciones especiales y reediciones](docs/argentina.png)

### 3. Mi biblioteca
- Estantería visual de tus tomos físicos: un clic marca *lo tengo*, dos clics *edición especial* y tres lo desmarca.
- **Colores de lomo híbridos:** extrae automáticamente el color dominante del borde derecho de cada portada (donde se une el lomo en lectura japonesa) y lo guarda en caché en PostgreSQL, con contraste de texto automático (luminancia WCAG) y selector manual por serie (presets + color libre + vuelta a automático).
- Sincroniza automáticamente el total de tomos publicados cuando salen novedades.

![Vista Mi biblioteca de Tomo con estantería visual, colores de lomo y ediciones especiales](docs/biblioteca.png)

### 4. Avisos automáticos por email
- Job programado en **GitHub Actions** (martes y viernes 09:00 ART) que actualiza el calendario de Ivrea, lo cruza con los mangas de cada usuario y envía un correo HTML + texto plano por SMTP (Gmail).
- Avisa próximos lanzamientos, reediciones, ediciones especiales y **anuncios mensuales de series nuevas** de tu lista de MAL, omitiendo los tomos que ya marcaste como tuyos en Mi biblioteca y sin repetir envíos ya registrados.

---

## Arquitectura

```mermaid
flowchart LR
    U[Navegador<br/>HTML / CSS / Vanilla JS] -->|HTTPS| R[Render Web Service<br/>Gunicorn + Flask]
    R -->|Pool LIFO + TLS| DB[(PostgreSQL<br/>Neon Serverless)]
    R -->|API / Scraping| EXT[Tenrai API &<br/>Ivrea Argentina]
    GHA1[GitHub Actions<br/>refresh-catalog.yml] -->|Cron semanal| DB
    GHA1 --> EXT
    GHA2[GitHub Actions<br/>notify-releases.yml] -->|Cron mar/vie| DB
    GHA2 -->|SMTP STARTTLS| MAIL[Email / Gmail]
```

---

## Decisiones técnicas destacadas

- **Pool de conexiones pensado para PostgreSQL serverless (`tomo/db.py`):** pool LIFO acotado sin hilos de mantenimiento en segundo plano, con *TCP keepalives*, descarte automático de conexiones ociosas antes del *scale-to-zero* de Neon (5 min), reintento ante *cold starts* y detección de `fork()` por PID. Evita bloqueos de hilos de mantenimiento en servidores WSGI prefork/gthread.
- **Capa de acceso a datos aislada y migraciones versionadas (`tomo/store.py`, `migrations/`):** todo el SQL vive en `store.py`; los cambios de esquema se aplican en orden al iniciar con un `pg_advisory_xact_lock` y tabla `schema_migrations` (`0001` a `0004`).
- **Consistencia en el frontend sin frameworks (`static/js/argentina.js`):** el guardado de tomos y colores de lomo serializa los `PUT` por serie y valida versiones locales para evitar *race conditions* cuando el usuario hace varios clics rápidos con latencia de red.
- **Jobs desacoplados e idempotencia (`tomo/jobs.py`, `tomo/notifications.py`):** las tareas pesadas y los avisos corren fuera del servidor web (en GitHub Actions) coordinados mediante `pg_try_advisory_lock`. La tabla `sent_notifications` usa una clave primaria compuesta `(user_id, mal_id, event_kind, volume, release_date)` para garantizar que nunca se duplique un correo.
- **Seguridad:** contraseñas hasheadas con `scrypt`, cookies de sesión firmadas (`HttpOnly`, `SameSite=Lax`, `Secure` detrás de HTTPS con `ProxyFix`), límite de intentos fallidos por email e IP, validación de `Origin` contra CSRF, lectura segura de XML/GZIP con `defusedxml` y tope de descompresión, y *allowlist* de hosts HTTPS (anti-SSRF) + tope de 2 MB al descargar portadas para extracción de color.

---

## Estructura del proyecto

```text
Tomo/
├── app.py                     Entrada de desarrollo local (python app.py)
├── wsgi.py                    Entrada de producción (gunicorn)
├── gunicorn.conf.py           Configuración de Gunicorn (1 worker, 8 hilos)
├── Dockerfile                 Imagen de producción
├── docker-compose.yml         PostgreSQL 16 local para desarrollo
├── render.yaml                Blueprint de despliegue en Render
├── INICIAR.bat                Arranque rápido en Windows (Docker + venv + app)
├── requirements.txt           Dependencias de producción
├── requirements-dev.txt       Dependencias de desarrollo (pytest)
├── .env.example               Plantilla de variables de entorno
│
├── .github/workflows/
│   ├── tests.yml              Suite pytest en cada push/PR contra Postgres 16
│   ├── refresh-catalog.yml    Actualización semanal del catálogo de Ivrea
│   └── notify-releases.yml    Avisos automáticos por email (mar/vie)
│
├── migrations/
│   ├── 0001_initial.sql       Esquema inicial (biblioteca, catálogos, caché)
│   ├── 0002_users.sql         Cuentas de usuario y aislamiento por user_id
│   ├── 0003_spine_color.sql   Color de lomo manual y caché de colores de portada
│   └── 0004_release_notifications.sql  Registro idempotente de avisos enviados
│
├── tomo/
│   ├── server.py              Rutas REST, manejo de errores JSON y Flask app
│   ├── auth.py                Registro, login, sesiones, rate limit y CSRF
│   ├── db.py                  Pool LIFO, advisory locks y motor de migraciones
│   ├── store.py               Capa de persistencia SQL (único módulo con SQL)
│   ├── library.py             Lógica de negocio de Mi biblioteca
│   ├── notifications.py       Cruce de salidas, render HTML/texto y envío SMTP
│   ├── jobs.py                CLI para cron y CI (refresh, status, notify)
│   ├── scheduler.py           Programador interno de refresco en ejecución
│   ├── devdb.py               Arranque automático de Docker/Postgres en local
│   ├── legacy_import.py       Migración única desde archivos JSON históricos
│   ├── config.py              Carga de configuración y .env
│   └── sources/
│       ├── argentina_catalog.py  Scraping de Ivrea, calendario y matching
│       ├── jikan_client.py       Cliente de API Tenrai/Jikan con caché en DB
│       ├── manga_list.py         Parser seguro de exportaciones XML/GZ de MAL
│       └── spine_color.py        Extracción de color de borde con Pillow
│
├── templates/index.html       SPA de página única
├── static/
│   ├── css/style.css          Estilos en modo oscuro
│   └── js/                    auth.js, script.js (Descubrir), argentina.js
├── docs/                      Banner y capturas de pantalla del README
└── tests/                     Pruebas automáticas con pytest
```

---

## Cómo correrlo en local

Requisitos: **Python 3.12+** y **PostgreSQL 14+** (o **Docker Desktop**).

### Opción rápida en Windows

```powershell
git clone https://github.com/salcerrr/Tomo.git
cd Tomo
.\INICIAR.bat
```

`INICIAR.bat` levanta PostgreSQL con Docker, crea `.venv`, instala dependencias y abre la app en `http://127.0.0.1:5000`.

### Paso a paso (Windows / Linux / macOS)

```bash
git clone https://github.com/salcerrr/Tomo.git
cd Tomo

# 1. Levantar PostgreSQL local
docker compose up -d

# 2. Crear entorno virtual e instalar dependencias
python -m venv .venv
# Windows (PowerShell): .venv\Scripts\Activate.ps1
# Linux/macOS:          source .venv/bin/activate
pip install -r requirements.txt

# 3. Iniciar el servidor
python app.py
```

Abrí `http://127.0.0.1:5000`, creá tu cuenta y subí tu exportación de MyAnimeList (`.xml` o `.xml.gz`).

---

## Pruebas automáticas

```bash
pip install -r requirements-dev.txt
python -m pytest
```

La suite cubre cuentas y sesiones, aislamiento entre usuarios, biblioteca, extracción y validación de colores de lomo, parsers de Ivrea y calendario, seguridad de archivos subidos, candados de concurrencia, migraciones y notificaciones idempotentes.

Las pruebas usan una base aislada (`tomo_test`) y rechazan correr si el nombre de la base no termina en `_test`. No requieren acceso a internet y se ejecutan automáticamente en cada push mediante `.github/workflows/tests.yml`.

---

## Variables de entorno

| Variable | Descripción |
| --- | --- |
| `DATABASE_URL` | URI de PostgreSQL (por defecto, la de `docker-compose.yml`). En Neon usar la conexión **directa** sin `-pooler` y con `?sslmode=require`. |
| `SECRET_KEY` | Clave para firmar sesiones. Si no se define, se genera una vez y se guarda en `app_meta`. |
| `TOMO_HTTPS` | `1` detrás de HTTPS (activa cookies `Secure` y cabecera HSTS). |
| `TOMO_PROXY_HOPS` | Cantidad de reverse proxies delante de la app (`1` en Render) para resolver la IP real. |
| `TOMO_ADMIN_EMAILS` | Emails con permiso de administrador separados por coma (si no se define, lo es la primera cuenta). |
| `TOMO_AUTO_REFRESH_HOURS` | Intervalo en horas del programador interno (`24` por defecto; `0` lo apaga). |
| `TOMO_LAN` | `1` para exponer el servidor local en la red WiFi (`0.0.0.0:5000`). |
| `SMTP_HOST` / `SMTP_PORT` | Servidor SMTP para `tomo.jobs notify` (por defecto `smtp.gmail.com` y `587`). |
| `SMTP_USER` / `SMTP_PASSWORD` | Credenciales SMTP (en Gmail, usar una *Contraseña de aplicación* de 16 caracteres con 2FA). |
| `TOMO_APP_URL` | URL pública de la app incluida como botón en los correos de aviso. |
| `TOMO_NOTIFY_EMAILS` | Opcional: limita el envío de avisos a ciertos emails separados por coma. |

---

## Despliegue en producción (gratis)

El proyecto corre en producción sin costo combinando **Render** (Web Service), **Neon** (PostgreSQL serverless) y **GitHub Actions** (CI + cron jobs):

1. **Neon:** crear un proyecto y copiar la cadena de conexión **directa** (*Connection pooling* desactivado, sin `-pooler`, terminando en `?sslmode=require`).
2. **Render:** *New → Blueprint* apuntando a este repositorio (usa `render.yaml`) y completar `DATABASE_URL` y `TOMO_ADMIN_EMAILS`.
3. **GitHub Actions:** en *Settings → Secrets and variables → Actions*, cargar `DATABASE_URL` (para `refresh-catalog.yml` y `notify-releases.yml`), `SMTP_USER`, `SMTP_PASSWORD` y opcionalmente `TOMO_APP_URL`.

También incluye [Dockerfile](Dockerfile) listo para cualquier plataforma que acepte contenedores.

---

## Fuentes de datos y aviso

- [MyAnimeList](https://myanimelist.net) (exportación del usuario) y la API compatible con Jikan de [Tenrai](https://api.tenrai.org).
- [Editorial Ivrea Argentina](https://www.ivrea.com.ar) (catálogo y calendario de salidas, leídos respetando pausas entre pedidos y cacheados en PostgreSQL).

Proyecto personal de código abierto y sin fines de lucro, sin afiliación con MyAnimeList, Tenrai ni Editorial Ivrea.
