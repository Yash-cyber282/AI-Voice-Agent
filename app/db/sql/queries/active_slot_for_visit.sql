-- The single active (held or booked) reservation of a visit, if any.
SELECT id, technician_id, visit_date, slot_code, visit_id, status, reason
FROM schedule
WHERE visit_id = %(visit_id)s
  AND status <> 'released';
