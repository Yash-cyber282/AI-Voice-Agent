-- Required schedule query (section 8 of the plan).
-- Joins schedule, technicians, visits and customers for one date, ordered by
-- technician and slot. Released rows are excluded so only active bookings and
-- held reservations are shown.
SELECT s.technician_id,
       t.name       AS technician_name,
       s.slot_code,
       s.visit_id,
       s.status     AS schedule_status,
       s.reason,
       c.name       AS customer_name,
       c.phone,
       c.language,
       v.appliance,
       v.problem,
       v.landmark,
       v.status     AS visit_status
FROM schedule s
JOIN technicians t ON t.id = s.technician_id
JOIN visits v      ON v.id = s.visit_id
JOIN customers c   ON c.id = v.customer_id
WHERE s.visit_date = %(visit_date)s
  AND s.status <> 'released'
ORDER BY s.technician_id ASC, s.slot_code ASC, s.visit_id ASC;
