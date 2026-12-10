WITH exposures AS (
  SELECT CAST(`user_id` AS STRING) AS unit_id,
    SUBSTR(CAST(`variant` AS STRING), 1, 64) AS variant,
    CAST(`exposed_at` AS TIMESTAMP) AS exposed_at
  FROM `main`.`analytics`.`exposures`
  WHERE `experiment_key` = 'checkout-v2'
    AND CAST(`exposed_at` AS TIMESTAMP) >= TIMESTAMP '2026-09-01 00:00:00+00:00'
    AND CAST(`exposed_at` AS TIMESTAMP) < TIMESTAMP '2026-09-27 12:30:00+00:00'
    AND `platform` IN ('web', 'ios')
),
units AS (
  SELECT unit_id, COUNT(DISTINCT variant) AS n_variants
  FROM exposures
  WHERE unit_id IS NOT NULL AND variant IS NOT NULL
  GROUP BY unit_id
)
SELECT (SELECT COUNT(*) FROM exposures) AS exposure_rows,
  (SELECT COUNT(*) FROM exposures WHERE unit_id IS NULL OR variant IS NULL) AS null_key_rows,
  (SELECT COUNT(*) FROM units) AS units,
  (SELECT COUNT(*) FROM units WHERE n_variants > 1) AS multi_variant_units,
  (SELECT COUNT(DISTINCT variant) FROM exposures WHERE unit_id IS NOT NULL AND variant IS NOT NULL) AS variant_values,
  CASE WHEN current_timezone() IN ('UTC','Etc/UTC','Z','+00:00') THEN '+00:00' ELSE current_timezone() END AS session_offset
