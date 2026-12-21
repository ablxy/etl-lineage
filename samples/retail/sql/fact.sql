TRUNCATE TABLE dw.fact_sales;
INSERT INTO dw.fact_sales (order_id, city, business_day, amount)
WITH paid AS (
  SELECT order_id, store_id, paid_at::date AS business_day, amount
  FROM ${STAGE}.orders
), enriched AS (
  SELECT p.order_id, s.city, p.business_day, p.amount
  FROM paid p JOIN dim.store s ON s.id = p.store_id
)
SELECT order_id, city, business_day, amount FROM enriched;
