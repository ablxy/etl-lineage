INSERT INTO `mart`.`member_summary` (region, tier, members)
SELECT region, tier, COUNT(*)
FROM (
  SELECT region, tier FROM staging.customer_east
  UNION ALL
  SELECT region, tier FROM staging.customer_west
) AS people
GROUP BY region, tier;
