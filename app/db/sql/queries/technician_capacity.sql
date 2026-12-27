-- All capacity slots of a date with the active reservation that fills them
-- (if any). Used by the schedule board so empty slots are visible too.
SELECT ts.technician_id,
       t.name AS technician_name,
       ts.slot_code,
       s.visit_id,
       s.status AS schedule_status
FROM technician_slots ts
JOIN technicians t ON t.id = ts.technician_id
LEFT JOIN schedule s
       ON s.technician_id = ts.technician_id
      AND s.visit_date = ts.visit_date
      AND s.slot_code = ts.slot_code
      AND s.status <> 'released'
WHERE ts.visit_date = %(visit_date)s
ORDER BY ts.technician_id ASC, ts.slot_code ASC;
