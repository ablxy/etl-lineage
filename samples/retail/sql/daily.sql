INSERT INTO mart.city_daily (city, business_day, revenue)
SELECT city, business_day, SUM(amount)
FROM dw.fact_sales
GROUP BY city, business_day;

INSERT INTO ops.refund_count (total)
SELECT COUNT(*) FROM ${STAGE}.refunds;
