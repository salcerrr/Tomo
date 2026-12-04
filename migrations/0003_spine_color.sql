-- Etapa 3: color de lomo por serie (manual) y caché de colores extraídos
-- de las portadas.

ALTER TABLE library_series
    ADD COLUMN spine_color TEXT;

CREATE TABLE cover_colors (
    url         TEXT        PRIMARY KEY,
    color       TEXT        NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
