-- 002_indexes.sql
-- No double booking is enforced by the database itself, not by application
-- checks alone:
--   1. uq_schedule_active_slot: one active row per technician, date and slot.
--   2. uq_schedule_active_visit: one active row per visit.
-- "Active" means anything that is not released, so 'held' also reserves the
-- slot. Two concurrent bookings for the same slot therefore race on the same
-- unique index and PostgreSQL lets exactly one of them commit.

CREATE UNIQUE INDEX IF NOT EXISTS uq_schedule_active_slot
    ON schedule (technician_id, visit_date, slot_code)
    WHERE status <> 'released';

CREATE UNIQUE INDEX IF NOT EXISTS uq_schedule_active_visit
    ON schedule (visit_id)
    WHERE status <> 'released';

CREATE INDEX IF NOT EXISTS idx_schedule_date_active
    ON schedule (visit_date)
    WHERE status <> 'released';

-- Supports the capacity lookup and the grouped schedule read.
CREATE INDEX IF NOT EXISTS idx_technician_slots_date
    ON technician_slots (visit_date, slot_code, technician_id);

-- Waiting-list ordering: priority, then time added.
CREATE INDEX IF NOT EXISTS idx_waiting_list_status
    ON waiting_list (status, priority, added_at);
