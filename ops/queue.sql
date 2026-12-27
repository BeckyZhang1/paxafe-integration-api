-- Run with psql as an operator. Only aggregate counts leave the database.
-- Before pausing, wait for unfinished = 0 and inspect any dead letters below.
SELECT count(*) FILTER (WHERE status IN ('pending','processing','retry')) AS unfinished
FROM raw_events;
SELECT account_id,
       count(*) FILTER (WHERE status IN ('pending','retry')) AS queued,
       count(*) FILTER (WHERE status='processing') AS in_flight,
       max(now() - available_at) FILTER (
           WHERE status IN ('pending','retry') AND available_at <= now()
       ) AS oldest_ready,
       count(*) FILTER (
           WHERE status='processing' AND lease_expires_at <= now()
       ) AS expired,
       count(*) FILTER (WHERE status='dead_letter') AS dead_letters
FROM raw_events
GROUP BY account_id;

SELECT count(*) AS partial_or_missing_pairs
FROM raw_events e
LEFT JOIN sensor_readings s ON e.id=s.event_id
LEFT JOIN location_readings l ON e.id=l.event_id
WHERE (e.status='completed') IS DISTINCT FROM (s.event_id IS NOT NULL)
   OR (e.status='completed') IS DISTINCT FROM (l.event_id IS NOT NULL);
