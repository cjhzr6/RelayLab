WITH latest AS (
  SELECT job, tokens,
         ROW_NUMBER() OVER (PARTITION BY job ORDER BY seq DESC) AS rn
  FROM snapshots
)
SELECT CASE
         WHEN COUNT(*) = 0 THEN 0
         WHEN SUM(CASE WHEN tokens IS NULL OR tokens < 0 THEN 1 ELSE 0 END) > 0 THEN NULL
         ELSE SUM(tokens)
       END
FROM latest
WHERE rn = 1;