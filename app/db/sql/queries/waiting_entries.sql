-- Waiting-list customers for a date with their visit and customer details,
-- in offer order: priority first, then time added, then visit id as a tie-break.
SELECT w.visit_id,
       w.priority,
       w.added_at,
       w.status    AS waiting_status,
       v.customer_id,
       v.visit_date,
       v.appliance,
       v.problem,
       v.requested_slot,
       v.status    AS visit_status,
       c.name      AS customer_name,
       c.phone,
       c.language,
       c.do_not_call
FROM waiting_list w
JOIN visits v    ON v.id = w.visit_id
JOIN customers c ON c.id = v.customer_id
WHERE v.visit_date = %(visit_date)s
  AND w.status IN ('waiting', 'offered')
ORDER BY w.priority ASC, w.added_at ASC, w.visit_id ASC;
