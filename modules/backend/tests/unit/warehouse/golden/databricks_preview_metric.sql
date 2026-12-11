WITH events AS (
  SELECT CAST(`user_id` AS STRING) AS unit_id, CAST(`event_at` AS TIMESTAMP) AS event_at, CAST(`amount` AS DOUBLE) AS metric_value
  FROM `main`.`analytics`.`orders`
  WHERE CAST(`event_at` AS TIMESTAMP) >= TIMESTAMP '2026-09-01 00:00:00+00:00'
    AND CAST(`event_at` AS TIMESTAMP) < TIMESTAMP '2026-09-27 12:30:00+00:00'
    AND `status` = 'paid'
    AND `is_test` <> TRUE
    AND `amount` IS NOT NULL
)
SELECT COUNT(*) AS total_rows,
  COUNT(CASE WHEN unit_id IS NULL THEN 1 END) AS null_unit_rows,
  COUNT(CASE WHEN metric_value IS NULL THEN 1 END) AS null_value_rows,
  MIN(unix_seconds(event_at)) AS earliest,
  MAX(unix_seconds(event_at)) AS latest,
  MIN(CASE WHEN current_timezone() IN ('UTC','Etc/UTC','Z','+00:00') THEN '+00:00' ELSE current_timezone() END) AS session_offset
FROM events
