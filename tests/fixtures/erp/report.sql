INSERT INTO ADS.ORDER_REPORT (order_id)
WITH orders AS (
  SELECT order_id FROM ODS.T_ORDER
)
SELECT order_id FROM orders;
