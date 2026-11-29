CREATE INDEX idx_records_year_uf ON records (ano, uf_norm);
CREATE INDEX idx_records_uf_year ON records (uf_norm, ano);
CREATE INDEX idx_records_br_year_uf ON records (br_norm, ano, uf_norm);
CREATE INDEX idx_records_date_iso ON records (data_iso);
CREATE INDEX idx_records_uf_date_iso ON records (uf_norm, data_iso);
CREATE INDEX idx_records_weather_year_uf
    ON records (condicao_metereologica_norm, ano, uf_norm);
