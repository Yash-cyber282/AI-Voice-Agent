-- The scheduled visits of a day that enter the calling queue. Waiting-list
-- visits are loaded separately through waiting_entries.sql.
SELECT v.id,
       v.customer_id,
       v.visit_date,
       v.appliance,
       v.problem,
       v.landmark,
       v.status,
       v.requested_slot,
       v.slot_certainty,
       c.name      AS customer_name,
       c.phone,
       c.language,
       c.do_not_call
FROM visits v
JOIN customers c ON c.id = v.customer_id
WHERE v.visit_date = %(visit_date)s
  AND v.status NOT IN ('waiting', 'declined')
ORDER BY v.id ASC;
