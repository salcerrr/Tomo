-- Etapa 4: registro de avisos de lanzamientos enviados por email.
-- La clave primaria compuesta garantiza idempotencia: un mismo tomo/reedición
-- en una misma fecha nunca se notifica dos veces al mismo usuario.

CREATE TABLE sent_notifications (
    user_id       BIGINT      NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    mal_id        INTEGER     NOT NULL,
    event_kind    TEXT        NOT NULL,
    volume        INTEGER     NOT NULL,
    release_date  TEXT        NOT NULL,
    sent_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, mal_id, event_kind, volume, release_date)
);
