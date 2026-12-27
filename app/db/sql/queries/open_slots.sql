-- Capacity that is still free for a date: a technician_slots row with no
-- active (held or booked) schedule row on the same technician, date and slot.
SELECT ts.technician_id,
       t.name AS technician_name,
       ts.slot_code
FROM technician_slots ts
JOIN technicians t ON t.id = ts.technician_id
WHERE ts.visit_date = %(visit_date)s
  AND NOT EXISTS (
      SELECT 1
      FROM schedule s
      WHERE s.technician_id = ts.technician_id
        AND s.visit_date = ts.visit_date
        AND s.slot_code = ts.slot_code
        AND s.status <> 'released'
  )
ORDER BY ts.slot_code ASC, ts.technician_id ASC;
