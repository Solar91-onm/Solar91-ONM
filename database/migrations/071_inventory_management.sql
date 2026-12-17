-- ============================================================================
-- 071  Inventory Management: shared catalogue, Central Warehouse + plant stock,
--      material requests, maker-checker stock transactions, audit ledger.
-- ============================================================================
-- Additive. This migration EXTENDS the inventory tables that migration 001
-- created and that are already in production use:
--
--   * inventory_items      -- already the per-plant stock balance. Issue
--                             resolution decrements its `quantity` atomically
--                             (app/issues/service.py) and photos link to it.
--   * inventory_movements  -- already the append-only movement log written by
--                             that same path.
--
-- Nothing here drops, renames or rewrites those columns, so every existing
-- reader and the issue-consumption write path keep working unchanged. The new
-- columns are nullable (or defaulted) precisely so legacy-imported rows that
-- predate the catalogue stay valid.
--
-- Apply additively after a staging backup; do not run against production
-- without approval.
-- ============================================================================
BEGIN;

-- ---------------------------------------------------------------------------
-- 1. Shared standard spare-parts catalogue (one taxonomy for warehouse + all
--    plants). Stock balances live per location; item identity lives here once.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS inventory_catalogue (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    item_code               varchar(80) NOT NULL UNIQUE,
    item_name               varchar(255) NOT NULL,
    part_number             varchar(120),
    category                varchar(80) NOT NULL,
    brand                   varchar(160),
    specification           text,
    model                   varchar(160),
    equipment_compatibility varchar(255),
    unit                    varchar(40) NOT NULL,
    description             text,
    is_active               boolean NOT NULL DEFAULT true,
    created_by_id           uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_inventory_catalogue_item_name CHECK (length(btrim(item_name)) > 0),
    CONSTRAINT ck_inventory_catalogue_unit CHECK (length(btrim(unit)) > 0)
);

-- "Prevent duplicate catalogue entries": name + part number identify an item,
-- case- and whitespace-insensitively. Items with no part number dedupe on name.
CREATE UNIQUE INDEX IF NOT EXISTS ux_inventory_catalogue_identity
    ON inventory_catalogue (lower(btrim(item_name)), lower(btrim(coalesce(part_number, ''))));
CREATE INDEX IF NOT EXISTS ix_inventory_catalogue_category
    ON inventory_catalogue (category, item_name);
CREATE INDEX IF NOT EXISTS ix_inventory_catalogue_part_number
    ON inventory_catalogue (lower(btrim(coalesce(part_number, ''))))
    WHERE part_number IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 2. Stock locations: exactly one Central Warehouse, plus one store per plant.
--    Warehouse stock and plant stock are never mixed -- they are separate rows
--    in inventory_items pointing at different locations.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS inventory_locations (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind        varchar(20) NOT NULL,
    plant_id    uuid REFERENCES plants(id) ON DELETE CASCADE,
    name        varchar(160) NOT NULL,
    is_active   boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_inventory_locations_kind CHECK (kind IN ('Warehouse', 'Plant')),
    -- A plant store names its plant; the Central Warehouse belongs to no plant.
    CONSTRAINT ck_inventory_locations_plant_link CHECK (
        (kind = 'Plant' AND plant_id IS NOT NULL)
        OR (kind = 'Warehouse' AND plant_id IS NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_inventory_locations_one_warehouse
    ON inventory_locations ((true)) WHERE kind = 'Warehouse';
CREATE UNIQUE INDEX IF NOT EXISTS ux_inventory_locations_one_per_plant
    ON inventory_locations (plant_id) WHERE kind = 'Plant';

-- Seed the structural rows: the single Central Warehouse, and a store for each
-- plant that already exists. Derived from real plant records, never invented.
INSERT INTO inventory_locations (kind, plant_id, name)
SELECT 'Warehouse', NULL, 'Central Warehouse'
WHERE NOT EXISTS (SELECT 1 FROM inventory_locations WHERE kind = 'Warehouse');

INSERT INTO inventory_locations (kind, plant_id, name)
SELECT 'Plant', p.id, p.plant_name
FROM plants p
WHERE NOT EXISTS (
    SELECT 1 FROM inventory_locations l WHERE l.kind = 'Plant' AND l.plant_id = p.id
);

-- ---------------------------------------------------------------------------
-- 3. inventory_items becomes the stock balance per (location, catalogue item).
--    Existing columns (plant_id, quantity, minimum_quantity, unit, location,
--    sku, status, payload, legacy_id) are left exactly as they are.
-- ---------------------------------------------------------------------------
ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS catalogue_id uuid
    REFERENCES inventory_catalogue(id) ON DELETE RESTRICT;
ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS location_id uuid
    REFERENCES inventory_locations(id) ON DELETE RESTRICT;
-- Quantity committed to an approved-but-not-yet-dispatched movement. Held back
-- from "available" so the same stock cannot be promised twice.
ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS reserved_quantity numeric(14,3) NOT NULL DEFAULT 0;
-- Damaged/unusable returns are recorded but never counted as usable stock.
ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS damaged_quantity numeric(14,3) NOT NULL DEFAULT 0;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_inventory_items_quantity_non_negative'
    ) THEN
        -- Legacy-imported rows may carry NULL; a real balance is never negative.
        ALTER TABLE inventory_items ADD CONSTRAINT ck_inventory_items_quantity_non_negative
            CHECK (quantity IS NULL OR quantity >= 0);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_inventory_items_reserved_within_quantity'
    ) THEN
        ALTER TABLE inventory_items ADD CONSTRAINT ck_inventory_items_reserved_within_quantity
            CHECK (reserved_quantity >= 0 AND reserved_quantity <= coalesce(quantity, 0));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_inventory_items_damaged_non_negative'
    ) THEN
        ALTER TABLE inventory_items ADD CONSTRAINT ck_inventory_items_damaged_non_negative
            CHECK (damaged_quantity >= 0);
    END IF;
END $$;

-- One balance row per catalogue item per location. Partial, because legacy rows
-- predate the catalogue and must stay valid.
CREATE UNIQUE INDEX IF NOT EXISTS ux_inventory_items_location_catalogue
    ON inventory_items (location_id, catalogue_id)
    WHERE location_id IS NOT NULL AND catalogue_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_inventory_items_location
    ON inventory_items (location_id) WHERE location_id IS NOT NULL;
-- Drives the low-stock / out-of-stock counts without a full-table scan.
CREATE INDEX IF NOT EXISTS ix_inventory_items_low_stock
    ON inventory_items (location_id, catalogue_id)
    WHERE minimum_quantity IS NOT NULL AND location_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 4. Material requests (the Requirements page). Separate from requirement_tickets
--    (migration 047), which stays exactly as it is -- no existing requirement
--    record is read, rewritten or deleted by this module.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS material_requests (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_no         varchar(40) NOT NULL UNIQUE,
    plant_id           uuid NOT NULL REFERENCES plants(id) ON DELETE CASCADE,
    catalogue_id       uuid NOT NULL REFERENCES inventory_catalogue(id) ON DELETE RESTRICT,
    specification      text,
    quantity           numeric(14,3) NOT NULL,
    unit               varchar(40) NOT NULL,
    fulfilled_quantity numeric(14,3) NOT NULL DEFAULT 0,
    remarks            text NOT NULL,
    priority           varchar(20) NOT NULL DEFAULT 'Normal',
    status             varchar(30) NOT NULL DEFAULT 'Submitted',
    issue_id           uuid REFERENCES issues(id) ON DELETE SET NULL,
    om_task_id         uuid REFERENCES om_tasks(id) ON DELETE SET NULL,
    requested_by_id    uuid REFERENCES users(id) ON DELETE SET NULL,
    requested_name     varchar(255) NOT NULL,
    approver_id        uuid REFERENCES users(id) ON DELETE SET NULL,
    approver_name      varchar(255),
    reviewed_at        timestamptz,
    review_note        text,
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_material_requests_quantity CHECK (quantity > 0),
    CONSTRAINT ck_material_requests_fulfilled CHECK (
        fulfilled_quantity >= 0 AND fulfilled_quantity <= quantity
    ),
    CONSTRAINT ck_material_requests_priority CHECK (priority IN ('Normal', 'Urgent', 'Critical')),
    CONSTRAINT ck_material_requests_status CHECK (status IN (
        'Draft', 'Submitted', 'Under Review', 'Need More Information', 'Approved',
        'Rejected', 'Awaiting Stock', 'Partially Fulfilled', 'Issued', 'Completed', 'Cancelled'
    )),
    -- Maker-checker: the requester is never the approver.
    CONSTRAINT ck_material_requests_separation CHECK (
        approver_id IS NULL OR requested_by_id IS NULL OR approver_id <> requested_by_id
    )
);

CREATE INDEX IF NOT EXISTS ix_material_requests_plant_status
    ON material_requests (plant_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_material_requests_status_created
    ON material_requests (status, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_material_requests_catalogue
    ON material_requests (catalogue_id, created_at DESC);
-- The sidebar's "awaiting action" count reads only this slice.
CREATE INDEX IF NOT EXISTS ix_material_requests_pending
    ON material_requests (plant_id)
    WHERE status IN ('Submitted', 'Under Review', 'Need More Information');

-- ---------------------------------------------------------------------------
-- 5. Stock transactions: every stock-changing operation, held pending until an
--    authorised approver acts. A pending row NEVER changes a stock balance.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS inventory_transactions (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    txn_no                  varchar(40) NOT NULL UNIQUE,
    operation               varchar(40) NOT NULL,
    catalogue_id            uuid NOT NULL REFERENCES inventory_catalogue(id) ON DELETE RESTRICT,
    location_id             uuid NOT NULL REFERENCES inventory_locations(id) ON DELETE RESTRICT,
    destination_location_id uuid REFERENCES inventory_locations(id) ON DELETE RESTRICT,
    quantity                numeric(14,3) NOT NULL,
    counted_quantity        numeric(14,3),
    condition               varchar(20),
    source                  varchar(255),
    recipient               varchar(255),
    reason                  text NOT NULL,
    remarks                 text,
    status                  varchar(30) NOT NULL DEFAULT 'Pending Approval',
    request_id              uuid REFERENCES material_requests(id) ON DELETE SET NULL,
    issue_id                uuid REFERENCES issues(id) ON DELETE SET NULL,
    om_task_id              uuid REFERENCES om_tasks(id) ON DELETE SET NULL,
    dispatched_quantity     numeric(14,3) NOT NULL DEFAULT 0,
    received_quantity       numeric(14,3) NOT NULL DEFAULT 0,
    submitted_by_id         uuid REFERENCES users(id) ON DELETE SET NULL,
    submitted_name          varchar(255) NOT NULL,
    reviewed_by_id          uuid REFERENCES users(id) ON DELETE SET NULL,
    reviewed_name           varchar(255),
    reviewed_at             timestamptz,
    review_note             text,
    dispatched_at           timestamptz,
    received_at             timestamptz,
    completed_at            timestamptz,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ck_inventory_transactions_operation CHECK (operation IN (
        'Stock Receipt', 'Material Consumption', 'Stock Out',
        'Material Return', 'Stock Adjustment', 'Stock Transfer'
    )),
    CONSTRAINT ck_inventory_transactions_status CHECK (status IN (
        'Pending Approval', 'Need More Information', 'Approved', 'Rejected',
        'Dispatched', 'Completed', 'Cancelled'
    )),
    CONSTRAINT ck_inventory_transactions_quantity CHECK (quantity > 0),
    CONSTRAINT ck_inventory_transactions_condition CHECK (
        condition IS NULL OR condition IN ('Usable', 'Damaged', 'Unusable')
    ),
    -- A transfer needs a destination that differs from its source; nothing else
    -- may carry one.
    CONSTRAINT ck_inventory_transactions_destination CHECK (
        (operation = 'Stock Transfer' AND destination_location_id IS NOT NULL
             AND destination_location_id <> location_id)
        OR (operation <> 'Stock Transfer' AND destination_location_id IS NULL)
    ),
    -- A stock adjustment reconciles to a physically counted figure.
    CONSTRAINT ck_inventory_transactions_counted CHECK (
        (operation = 'Stock Adjustment' AND counted_quantity IS NOT NULL AND counted_quantity >= 0)
        OR (operation <> 'Stock Adjustment' AND counted_quantity IS NULL)
    ),
    CONSTRAINT ck_inventory_transactions_partials CHECK (
        dispatched_quantity >= 0 AND dispatched_quantity <= quantity
        AND received_quantity >= 0 AND received_quantity <= dispatched_quantity
    ),
    -- Maker-checker: nobody approves their own transaction.
    CONSTRAINT ck_inventory_transactions_separation CHECK (
        reviewed_by_id IS NULL OR submitted_by_id IS NULL OR reviewed_by_id <> submitted_by_id
    ),
    -- An approved or rejected transaction always records who decided and when.
    CONSTRAINT ck_inventory_transactions_review_recorded CHECK (
        status NOT IN ('Approved', 'Rejected', 'Dispatched', 'Completed')
        OR reviewed_at IS NOT NULL
    )
);

CREATE INDEX IF NOT EXISTS ix_inventory_transactions_location_status
    ON inventory_transactions (location_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_inventory_transactions_catalogue
    ON inventory_transactions (catalogue_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_inventory_transactions_request
    ON inventory_transactions (request_id) WHERE request_id IS NOT NULL;
-- The approvals dashboard and its per-operation counts read only this slice.
CREATE INDEX IF NOT EXISTS ix_inventory_transactions_pending
    ON inventory_transactions (operation, location_id, created_at DESC)
    WHERE status IN ('Pending Approval', 'Need More Information');
CREATE INDEX IF NOT EXISTS ix_inventory_transactions_in_transit
    ON inventory_transactions (destination_location_id, status)
    WHERE status IN ('Approved', 'Dispatched') AND destination_location_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 6. inventory_movements becomes the immutable audit ledger. Existing columns
--    stay; these record the balance either side of the move and what caused it.
-- ---------------------------------------------------------------------------
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS catalogue_id uuid
    REFERENCES inventory_catalogue(id) ON DELETE RESTRICT;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS location_id uuid
    REFERENCES inventory_locations(id) ON DELETE RESTRICT;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS destination_location_id uuid
    REFERENCES inventory_locations(id) ON DELETE RESTRICT;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS previous_balance numeric(14,3);
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS new_balance numeric(14,3);
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS transaction_id uuid
    REFERENCES inventory_transactions(id) ON DELETE SET NULL;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS request_id uuid
    REFERENCES material_requests(id) ON DELETE SET NULL;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS approved_by_id uuid
    REFERENCES users(id) ON DELETE SET NULL;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS approved_name varchar(255);
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS approved_at timestamptz;
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS reason text;
-- Points at the movement this one reverses. Corrections are new auditable rows;
-- history is never edited or deleted.
ALTER TABLE inventory_movements ADD COLUMN IF NOT EXISTS reverses_movement_id uuid
    REFERENCES inventory_movements(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS ix_inventory_movements_location_created
    ON inventory_movements (location_id, created_at DESC) WHERE location_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_inventory_movements_catalogue_created
    ON inventory_movements (catalogue_id, created_at DESC) WHERE catalogue_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_inventory_movements_transaction
    ON inventory_movements (transaction_id) WHERE transaction_id IS NOT NULL;
-- No uniqueness per (transaction, location, movement_type): a partial transfer writes one
-- "Transfer Dispatch" row per dispatch and one "Transfer Receipt" row per receipt, by design.
-- Replaying an approval is prevented by the status gate in app/inventory/service.py, which
-- refuses any transaction that is no longer pending.

-- ---------------------------------------------------------------------------
-- 7. Row level security, matching every other table in this schema.
-- ---------------------------------------------------------------------------
ALTER TABLE IF EXISTS inventory_catalogue ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS inventory_locations ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS material_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS inventory_transactions ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE inventory_catalogue, inventory_locations,
            material_requests, inventory_transactions FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE inventory_catalogue, inventory_locations,
            material_requests, inventory_transactions FROM authenticated;
    END IF;
END $$;

COMMIT;
