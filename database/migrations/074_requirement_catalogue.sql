-- ============================================================================
-- 074  Requirements page: equipment catalogue, plant quantities, request details
-- ============================================================================
-- Additive. Creates three new tables and fills one of them with the standard
-- catalogue. No existing table, column or row is altered, so the rest of the
-- portal is unaffected whether or not this file has been run; only the
-- Requirements page needs it.
--
--   requirement_catalogue         what can be required: category > equipment >
--                                 sub part / specification, with its makes.
--   plant_requirement_quantities  a plant's own number of items for one catalogue
--                                 row, entered by a manager. Overrides the figure
--                                 the page reads from that plant's BOM.
--   material_request_details      which catalogue row and make a material request
--                                 (migration 071) was raised for.
--
-- The rows come from Portal_Equipment_Wise_List.xlsx, both worksheets merged:
--   * 179 rows are on both sheets with the same item code.
--   * ITM-59/60/61 are called "SPD" on "Equipment Wise" and "ACCB Box"/"ACDB Box"
--     on "Portal Import". They are the same three items; the box names are used.
--   * The two RMS SPD rows exist only on "Equipment Wise" and carry no item code.
--     They are kept under SPD as SPD-RMS-DC and SPD-RMS-AC.
-- The workbook holds no quantities, so none are written here.
--
-- Safe to run again: existing catalogue rows are left as they are.
-- ============================================================================
BEGIN;

CREATE TABLE IF NOT EXISTS requirement_catalogue (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    item_code               varchar(40) NOT NULL UNIQUE,
    category                varchar(80) NOT NULL,
    category_order          integer NOT NULL,
    equipment               varchar(160) NOT NULL,
    equipment_order         integer NOT NULL,
    specification           text NOT NULL,
    makes                   jsonb NOT NULL DEFAULT '[]'::jsonb,
    unit                    varchar(24),
    sort_order              integer NOT NULL,
    is_active               boolean NOT NULL DEFAULT true,
    -- The shared inventory item requests are raised against. Linked the first time an item is
    -- requested, so the Spare Parts lists are not filled with items nobody has asked for.
    inventory_catalogue_id  uuid UNIQUE REFERENCES inventory_catalogue(id) ON DELETE SET NULL,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_requirement_catalogue_item UNIQUE (category, equipment, specification)
);

CREATE TABLE IF NOT EXISTS plant_requirement_quantities (
    plant_id     uuid NOT NULL REFERENCES plants(id) ON DELETE CASCADE,
    item_id      uuid NOT NULL REFERENCES requirement_catalogue(id) ON DELETE CASCADE,
    quantity     numeric(14,3) NOT NULL,
    make         varchar(160),
    row_version  integer NOT NULL DEFAULT 1,
    updated_by   uuid REFERENCES users(id) ON DELETE SET NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (plant_id, item_id),
    CONSTRAINT ck_plant_requirement_quantities_quantity CHECK (quantity >= 0)
);

CREATE TABLE IF NOT EXISTS material_request_details (
    request_id     uuid PRIMARY KEY REFERENCES material_requests(id) ON DELETE CASCADE,
    item_id        uuid NOT NULL REFERENCES requirement_catalogue(id) ON DELETE RESTRICT,
    make           varchar(160),
    -- One id per form submission. A double click or a retried request carries the same id and
    -- is answered with the requests it already created.
    submission_id  uuid NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_material_request_details_submission UNIQUE (submission_id, item_id)
);
CREATE INDEX IF NOT EXISTS ix_material_request_details_item
    ON material_request_details (item_id);

INSERT INTO requirement_catalogue
    (item_code, category, category_order, equipment, equipment_order, specification, makes, unit, sort_order)
SELECT v.item_code, v.category, v.category_order, v.equipment, v.equipment_order, v.specification,
       v.makes::jsonb, v.unit, v.sort_order
FROM (VALUES
    ('ITM-1', 'PV & Monitoring', 1, 'Solar PV Module', 1, '545 Wp', '["Renew", "Premier", "Saatvik"]', 'Nos', 1),
    ('ITM-173', 'PV & Monitoring', 1, 'Solar PV Module', 1, '550 Wp', '["Renew", "Premier", "Saatvik"]', 'Nos', 2),
    ('ITM-174', 'PV & Monitoring', 1, 'Solar PV Module', 1, '580 Wp', '["Renew", "Premier", "Saatvik"]', 'Nos', 3),
    ('ITM-175', 'PV & Monitoring', 1, 'Solar PV Module', 1, '585 Wp', '["Renew", "Premier", "Saatvik"]', 'Nos', 4),
    ('ITM-176', 'PV & Monitoring', 1, 'Solar PV Module', 1, '590 Wp', '["Renew", "Premier", "Saatvik"]', 'Nos', 5),
    ('ITM-177', 'PV & Monitoring', 1, 'Solar PV Module', 1, '600 Wp', '["Renew", "Premier", "Saatvik"]', 'Nos', 6),
    ('ITM-2', 'PV & Monitoring', 1, 'MC4 Connector', 2, 'Male-Female Pair, IP67', '["Elmax"]', 'Nos', 7),
    ('ITM-3', 'PV & Monitoring', 1, 'String Inverter', 3, 'Sungrow SG-320HX-20 / Wattpower WP-330KTL-H1', '["Sungrow", "Wattpower"]', 'Nos', 8),
    ('ITM-4', 'PV & Monitoring', 1, 'Remote Monitoring System', 4, 'RMS / COM100', '["Trackso"]', 'Nos', 9),
    ('ITM-5', 'PV & Monitoring', 1, 'Communication Cable', 5, 'RS485', '["Polycab"]', 'Mtr', 10),
    ('ITM-6', 'PV & Monitoring', 1, 'Weather Monitoring System', 6, 'Radiation, Wind Speed, Wind Direction, Ambient Temp Sensor', '["Trackso"]', 'Nos', 11),
    ('ITM-7', 'Structure & Civil', 2, 'Module Mounting Structure', 7, 'Rafter, Purlin, Side Bracing, Column Leg, Back Bracing, Purlin Jointer, Hardware', '["Customized design, Standard Make"]', 'kWp', 12),
    ('ITM-8', 'Structure & Civil', 2, 'Boundary Wall', 8, 'Slab and Column', '[]', 'Mtr', 13),
    ('ITM-9', 'Structure & Civil', 2, 'Cable Tray', 9, 'AC Side, PU Coated 100x50x1.2 mm', '["Standard Make"]', 'Mtr', 14),
    ('ITM-10', 'Structure & Civil', 2, 'Cable Tray', 9, 'DC Side, PU Coated 300x50x1.2 mm', '["Standard Make"]', 'Mtr', 15),
    ('ITM-11', 'Structure & Civil', 2, 'Switchyard Fencing', 10, 'GI Chain Link, 2 m height, 50x50 mesh, 3 mm wire', '["Vendor"]', 'Mtr', 16),
    ('ITM-12', 'Structure & Civil', 2, 'Switchyard Fencing', 10, 'L Angle 50x50x5 mm, 2500 mm', '["Vendor"]', 'Nos', 17),
    ('ITM-13', 'Structure & Civil', 2, 'Switchyard Fencing', 10, 'Gate 1 m wide x 1.1 m height', '["Vendor"]', 'Nos', 18),
    ('ITM-178', 'Structure & Civil', 2, 'Boundary Wall Fencing', 11, 'Barbed Wire', '[]', NULL, 19),
    ('ITM-179', 'Structure & Civil', 2, 'Boundary Wall Fencing', 11, 'Concertina Coil', '[]', NULL, 20),
    ('ITM-14', 'Cables', 3, 'DC Cable', 12, '1C x 4 sqmm Cu, 1.8 kV, XLPO Solar Grade', '["Polycab"]', 'Mtr', 21),
    ('ITM-15', 'Cables', 3, 'AC HT Cable', 13, '3C x 300 sqmm AL Armoured XLPE, 1.9/3.3 kV', '["Polycab"]', 'Mtr', 22),
    ('ITM-16', 'Cables', 3, 'AC HT Cable', 13, '3C x 185 sqmm AL Armoured XLPE, 11 kV', '["Polycab"]', 'Mtr', 23),
    ('ITM-17', 'Cables', 3, 'Earthing Cable', 14, '1C x 95 sqmm Cu Flex XLPE (Inverter)', '["Polycab"]', 'Mtr', 24),
    ('ITM-18', 'Cables', 3, 'Earthing Cable', 14, '1C x 70 sqmm Cu Flex XLPE (LA)', '["Polycab"]', 'Mtr', 25),
    ('ITM-19', 'Cables', 3, 'Earthing Cable', 14, '1C x 16 sqmm Cu Flex (ACCB)', '["Polycab"]', 'Mtr', 26),
    ('ITM-20', 'Cables', 3, 'Earthing Cable', 14, '1C x 2.5 sqmm Cu Flex (Module to Module)', '["Polycab"]', 'Mtr', 27),
    ('ITM-21', 'Cables', 3, 'AC LT Cable', 15, '3.5C x 70 sqmm AL Armoured XLPE, 1.1 kV', '["Polycab"]', 'Mtr', 28),
    ('ITM-22', 'Cables', 3, 'AC LT Cable', 15, '3.5C x 35 sqmm AL Armoured XLPE, 1.1 kV', '["Polycab"]', 'Mtr', 29),
    ('ITM-23', 'Cables', 3, 'AC LT Cable', 15, '4C x 10 sqmm AL Armoured XLPE, 1.1 kV', '["Polycab"]', 'Mtr', 30),
    ('ITM-24', 'Cables', 3, 'AC LT Cable', 15, '2C x 4 sqmm Cu Flex, 1.1 kV', '["Polycab"]', 'Mtr', 31),
    ('ITM-25', 'Cables', 3, 'AC LT Cable', 15, '2C x 2.5 sqmm Cu Flex, 1.1 kV', '["Polycab"]', 'Mtr', 32),
    ('ITM-26', 'Cables', 3, 'AC LT Cable', 15, '2C x 6 sqmm Cu Flex, 1.1 kV', '["Polycab"]', 'Mtr', 33),
    ('ITM-27', 'Cables', 3, 'CT PT Cable', 16, '4C x 4 sqmm Armoured, Multistrand', '["Polycab"]', 'Mtr', 34),
    ('ITM-28', 'Cables', 3, 'Control Cable', 17, '12C x 1.5 sqmm Cu Armoured XLPE', '[]', 'Mtr', 35),
    ('ITM-29', 'Conduit & Fittings', 4, 'HDPE Conduit', 18, '40 mm OD, PN8 PE80', '[]', 'Mtr', 36),
    ('ITM-30', 'Conduit & Fittings', 4, 'Flexible Conduit', 19, '25 mm OD, UV Protected', '[]', 'Mtr', 37),
    ('ITM-31', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'L-Joint 40 mm', '[]', 'Nos', 38),
    ('ITM-32', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'T-Joint 40 mm', '[]', 'Nos', 39),
    ('ITM-33', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'Coupler 40 mm', '[]', 'Nos', 40),
    ('ITM-34', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'L-Joint 25 mm', '[]', 'Nos', 41),
    ('ITM-35', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'T-Joint 25 mm', '[]', 'Nos', 42),
    ('ITM-36', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'Coupler 25 mm', '[]', 'Nos', 43),
    ('ITM-37', 'Conduit & Fittings', 4, 'Conduit Fitting', 20, 'Reducer 40-25 mm', '[]', 'Nos', 44),
    ('ITM-38', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Ring', 21, '2.5 sqmm', '["Dowells"]', 'Nos', 45),
    ('ITM-39', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Ring', 21, '16 sqmm', '["Dowells"]', 'Nos', 46),
    ('ITM-40', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Ring', 21, '70 sqmm', '["Dowells"]', 'Nos', 47),
    ('ITM-41', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Ring', 21, '95 sqmm', '["Dowells"]', 'Nos', 48),
    ('ITM-42', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Ring', 21, '4 sqmm (CT PT end)', '["Dowells"]', 'Nos', 49),
    ('ITM-43', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Pin', 22, '2.5 sqmm', '["Dowells"]', 'Nos', 50),
    ('ITM-44', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Pin', 22, '4 sqmm', '["Dowells"]', 'Nos', 51),
    ('ITM-45', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Pin', 22, '6 sqmm', '["Dowells"]', 'Nos', 52),
    ('ITM-46', 'Lugs, Glands & Joints', 5, 'Cable Lug - Cu Pin', 22, '4 sqmm (ABT Meter)', '["Dowells"]', 'Nos', 53),
    ('ITM-47', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '16 sqmm', '["Dowells"]', 'Nos', 54),
    ('ITM-48', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '35 sqmm', '["Dowells"]', 'Nos', 55),
    ('ITM-49', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '70 sqmm', '["Dowells"]', 'Nos', 56),
    ('ITM-50', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '95 sqmm', '["Dowells"]', 'Nos', 57),
    ('ITM-51', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '150 sqmm, 25 mm hole', '["Dowells"]', 'Nos', 58),
    ('ITM-52', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '185 sqmm, 25 mm hole', '["Dowells"]', 'Nos', 59),
    ('ITM-53', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Ring', 23, '300 sqmm', '["Dowells"]', 'Nos', 60),
    ('ITM-54', 'Lugs, Glands & Joints', 5, 'Cable Lug - AL Pin', 24, '10 sqmm', '["Dowells"]', 'Nos', 61),
    ('ITM-55', 'Lugs, Glands & Joints', 5, 'Cable Lug - Bimetallic Ring', 25, '300 sqmm', '["Dowells"]', 'Nos', 62),
    ('ITM-56', 'Lugs, Glands & Joints', 5, 'Cable Gland', 26, 'Double Compression, SS/Brass, 3C x 300 sqmm', '["Dowells"]', 'Nos', 63),
    ('ITM-57', 'Lugs, Glands & Joints', 5, 'Jointing Kit', 27, '3C x 185 sqmm, 11 kV Outdoor', '["Raychem"]', 'Nos', 64),
    ('ITM-58', 'Lugs, Glands & Joints', 5, 'Jointing Kit', 27, '3C x 185 sqmm, 11 kV Indoor', '["Raychem"]', 'Nos', 65),
    ('ITM-59', 'Panels & Transformers', 6, 'ACCB Box', 28, '7 x 320A 800V 3P MCCB 36kA, SPD Type II, IP65', '["ABB"]', 'Nos', 66),
    ('ITM-60', 'Panels & Transformers', 6, 'ACDB Box', 29, 'ACDB-1 (near Transformer), 415V, SPD Type II', '["Schneider"]', 'Nos', 67),
    ('ITM-61', 'Panels & Transformers', 6, 'ACDB Box', 29, 'ACDB-2 (at GSS), 230V, SPD Type II', '["Schneider"]', 'Nos', 68),
    ('SPD-RMS-DC', 'Panels & Transformers', 6, 'SPD', 30, 'RMS communication SPD 8v DC', '[]', NULL, 69),
    ('SPD-RMS-AC', 'Panels & Transformers', 6, 'SPD', 30, 'RMS earthing SPD 320 v AC', '[]', NULL, 70),
    ('ITM-62', 'Panels & Transformers', 6, 'Inverter Duty Transformer', 31, '2100 kVA, 0.8/11 kV, ONAN, Copper wound', '["Melcon"]', 'Nos', 71),
    ('ITM-63', 'Panels & Transformers', 6, 'Auxiliary Transformer', 32, '25 kVA, 11/0.415 kV, ONAN, Aluminium wound', '["United"]', 'Nos', 72),
    ('ITM-64', 'Panels & Transformers', 6, 'VCB Panel', 33, '11 kV, 800A, 26.3 kA, with CT PT', '["AlnIco"]', 'Nos', 73),
    ('ITM-65', 'Panels & Transformers', 6, 'Metering Cubicle', 34, '11 kV, CT 200/5A, Class 0.2S', '["Continantal"]', 'Nos', 74),
    ('ITM-66', 'Earthing & Protection', 7, 'Earthing Strip', 35, 'GI 25x6 mm', '["True Power"]', 'Mtr', 75),
    ('ITM-67', 'Earthing & Protection', 7, 'Earthing Strip', 35, 'GI 50x6 mm', '["True Power"]', 'Mtr', 76),
    ('ITM-68', 'Earthing & Protection', 7, 'Earthing Electrode', 36, 'GI with Chemical Bag, 3 m, 80 mm dia', '["True Power"]', 'Nos', 77),
    ('ITM-69', 'Earthing & Protection', 7, 'Earthing Electrode', 36, 'GI with Chemical Bag, 3 m, 50 mm dia', '["True Power"]', 'Nos', 78),
    ('ITM-70', 'Earthing & Protection', 7, 'Earthing Pit Chamber', 37, '300x300x5 mm', '["True Power"]', 'Nos', 79),
    ('ITM-71', 'Earthing & Protection', 7, 'Lightning Arrester', 38, 'ESE Type, 5 m rod, approx 107 m radius', '["Lessas Enertech"]', 'Nos', 80),
    ('ITM-72', 'Earthing & Protection', 7, 'Lightning Arrester', 38, '11 kV, 10 kA Station Class (set of 3)', '["EE"]', 'Set', 81),
    ('ITM-73', 'Miscellaneous', 8, 'Street Light', 39, '36 W IP66, 6 m GI pole, MCB box', '["Ganit"]', 'Nos', 82),
    ('ITM-74', 'Miscellaneous', 8, 'Street Light Pole & Arm', 40, 'MS Pole 76 mm OD', '["Standard Make"]', 'Nos', 83),
    ('ITM-75', 'Miscellaneous', 8, 'Street Light Pole & Arm', 40, 'MS Cross Arm 42 mm OD, 1.5 m', '["Standard Make"]', 'Nos', 84),
    ('ITM-76', 'Miscellaneous', 8, 'Cable Tie', 41, 'Nylon 66, 4.2 x 300 mm (100 pcs)', '["Slock"]', 'Packet', 85),
    ('ITM-77', 'Miscellaneous', 8, 'Cable Tie', 41, 'SS Cable Tie (100 pcs)', '["Slock"]', 'Packet', 86),
    ('ITM-78', 'Miscellaneous', 8, 'PU Foam', 42, '750 ml', '["Abro"]', 'Can', 87),
    ('ITM-79', 'Miscellaneous', 8, 'Silicon Sealant', 43, 'Standard', '[]', 'Can', 88),
    ('ITM-80', 'Miscellaneous', 8, 'Nut/Bolt', 44, 'Module to Module Earthing', '[]', 'Nos', 89),
    ('ITM-81', 'Miscellaneous', 8, 'Fire Extinguisher', 45, '4 kg', '["Monex"]', 'Nos', 90),
    ('ITM-82', 'Miscellaneous', 8, 'Fire Bucket', 46, 'Soil Bucket with stand', '[]', 'Nos', 91),
    ('ITM-83', 'Miscellaneous', 8, 'Fire Bucket', 46, 'Stand and Canopy for Buckets', '[]', 'Nos', 92),
    ('ITM-84', 'Miscellaneous', 8, 'Equipment Stand', 47, 'Inverter Stand', '[]', 'Nos', 93),
    ('ITM-85', 'Miscellaneous', 8, 'Equipment Stand', 47, 'ACDB/ACCB Stand', '[]', 'Nos', 94),
    ('ITM-86', 'Water Pipeline & Plumbing', 9, 'CPVC Pipe', 48, '20 mm, SDR11', '[]', 'Mtr', 95),
    ('ITM-87', 'Water Pipeline & Plumbing', 9, 'CPVC Pipe', 48, '40 mm, SDR11', '[]', 'Mtr', 96),
    ('ITM-88', 'Water Pipeline & Plumbing', 9, 'CPVC Pipe', 48, '2", SDR11', '[]', 'Nos', 97),
    ('ITM-89', 'Water Pipeline & Plumbing', 9, 'Elbow (L Bend)', 49, 'CPVC 20 mm SDR12', '[]', 'Nos', 98),
    ('ITM-90', 'Water Pipeline & Plumbing', 9, 'Elbow (L Bend)', 49, 'CPVC 40 mm SDR12 with ring', '[]', 'Nos', 99),
    ('ITM-91', 'Water Pipeline & Plumbing', 9, 'Elbow (L Bend)', 49, 'CPVC 50 mm', '[]', 'Nos', 100),
    ('ITM-92', 'Water Pipeline & Plumbing', 9, 'Elbow (L Bend)', 49, 'CPVC 2.5"', '[]', 'Nos', 101),
    ('ITM-93', 'Water Pipeline & Plumbing', 9, 'Elbow (L Bend)', 49, 'CPVC 4"', '[]', 'Nos', 102),
    ('ITM-94', 'Water Pipeline & Plumbing', 9, 'Elbow (L Bend)', 49, 'GI Pipe Elbow 2.5"', '[]', 'Nos', 103),
    ('ITM-95', 'Water Pipeline & Plumbing', 9, 'Tee', 50, 'CPVC 20 mm SDR11', '[]', 'Nos', 104),
    ('ITM-96', 'Water Pipeline & Plumbing', 9, 'Tee', 50, 'CPVC 40 mm SDR11 with ring', '[]', 'Nos', 105),
    ('ITM-97', 'Water Pipeline & Plumbing', 9, 'Tee', 50, 'CPVC 40 x 40 x 20 mm', '[]', 'Nos', 106),
    ('ITM-98', 'Water Pipeline & Plumbing', 9, '4-Way Joint', 51, 'CPVC 40 mm x 20 mm', '[]', 'Nos', 107),
    ('ITM-99', 'Water Pipeline & Plumbing', 9, 'Socket', 52, 'CPVC 20 mm', '[]', 'Nos', 108),
    ('ITM-100', 'Water Pipeline & Plumbing', 9, 'Socket', 52, 'CPVC 40 mm', '[]', 'Nos', 109),
    ('ITM-101', 'Water Pipeline & Plumbing', 9, 'Socket', 52, 'CPVC 50 mm', '[]', 'Nos', 110),
    ('ITM-102', 'Water Pipeline & Plumbing', 9, 'Ball Valve', 53, 'CPVC 20 mm', '[]', 'Nos', 111),
    ('ITM-103', 'Water Pipeline & Plumbing', 9, 'Ball Valve', 53, 'CPVC 1-1/2"', '[]', 'Nos', 112),
    ('ITM-104', 'Water Pipeline & Plumbing', 9, 'Ball Valve', 53, 'CPVC 2"', '[]', 'Nos', 113),
    ('ITM-105', 'Water Pipeline & Plumbing', 9, 'Union / FAPT / MAPT', 54, 'FAPT CPVC to GI, threaded 20 mm', '[]', 'Nos', 114),
    ('ITM-106', 'Water Pipeline & Plumbing', 9, 'Union / FAPT / MAPT', 54, 'Union 3/4"', '[]', 'Nos', 115),
    ('ITM-107', 'Water Pipeline & Plumbing', 9, 'Union / FAPT / MAPT', 54, 'Union 1-1/2"', '[]', 'Nos', 116),
    ('ITM-108', 'Water Pipeline & Plumbing', 9, 'Union / FAPT / MAPT', 54, 'Union 2"', '[]', 'Nos', 117),
    ('ITM-109', 'Water Pipeline & Plumbing', 9, 'Union / FAPT / MAPT', 54, 'FABT 2"', '[]', 'Nos', 118),
    ('ITM-110', 'Water Pipeline & Plumbing', 9, 'Union / FAPT / MAPT', 54, 'MABT 2"', '[]', 'Nos', 119),
    ('ITM-111', 'Water Pipeline & Plumbing', 9, 'Nipple', 55, 'Hose Nipple GI 20 mm', '[]', 'Nos', 120),
    ('ITM-112', 'Water Pipeline & Plumbing', 9, 'Nipple', 55, 'CPVC Tank Nipple 2"', '[]', 'Nos', 121),
    ('ITM-113', 'Water Pipeline & Plumbing', 9, 'Bush', 56, 'CPVC Reducer Bush 2" x 1-1/2"', '[]', 'Nos', 122),
    ('ITM-114', 'Water Pipeline & Plumbing', 9, 'Bush', 56, 'GI Bush 21/2" x 2"', '[]', 'Nos', 123),
    ('ITM-115', 'Water Pipeline & Plumbing', 9, 'PVC Pipe', 57, '4" ID', '[]', 'Mtr', 124),
    ('ITM-116', 'Water Pipeline & Plumbing', 9, 'PVC Pipe', 57, '2.5" ID', '[]', 'Mtr', 125),
    ('ITM-117', 'Water Pipeline & Plumbing', 9, 'Reducer', 58, '4" to 2.5"', '[]', 'Nos', 126),
    ('ITM-118', 'Water Pipeline & Plumbing', 9, 'Flexible Pipe', 59, '1/2", 30 m long', '[]', 'Nos', 127),
    ('ITM-119', 'Water Pipeline & Plumbing', 9, 'Teflon Tape', 60, 'Standard', '[]', 'Packet', 128),
    ('ITM-120', 'Water Pipeline & Plumbing', 9, 'CPVC Solvent', 61, '237 ml', '[]', 'Packet', 129),
    ('ITM-121', 'Water Pipeline & Plumbing', 9, 'Water Pump Motor', 62, '3 HP, 3 Phase, with MCB Box', '["Crompton"]', 'Nos', 130),
    ('ITM-122', 'Water Pipeline & Plumbing', 9, 'Water Pump Motor', 62, '0.5 HP, 1 Phase, with MCB Box', '["Crompton"]', 'Nos', 131),
    ('ITM-123', 'Water Pipeline & Plumbing', 9, 'Water Tank', 63, 'Sintex 5000 L', '["Oprecht"]', 'Nos', 132),
    ('ITM-124', 'Water Pipeline & Plumbing', 9, 'Water Tank', 63, 'Sintex 500 L', '["Oprecht"]', 'Nos', 133),
    ('ITM-125', '11 kV Four Pole & Line', 10, 'H Beam', 64, '150x150x8 mm, 10 m', '["Sail"]', 'Nos', 134),
    ('ITM-126', '11 kV Four Pole & Line', 10, 'C Channel', 65, '100x50x5 mm, 6 m', '["Sail"]', 'Nos', 135),
    ('ITM-127', '11 kV Four Pole & Line', 10, 'C Channel', 65, '9 ft', '[]', 'Nos', 136),
    ('ITM-128', '11 kV Four Pole & Line', 10, 'L Angle', 66, '16 ft', '[]', 'Nos', 137),
    ('ITM-129', '11 kV Four Pole & Line', 10, 'CT PT Cable Pipe', 67, '2", 6 m', '[]', 'Nos', 138),
    ('ITM-130', '11 kV Four Pole & Line', 10, 'PCC Pole', 68, '8 m, 200 kg', '[]', 'Nos', 139),
    ('ITM-131', '11 kV Four Pole & Line', 10, 'Cross Arm & Top', 69, '11 kV V-Cross Arm', '[]', 'Nos', 140),
    ('ITM-132', '11 kV Four Pole & Line', 10, 'Cross Arm & Top', 69, '11 kV Top Hamper', '[]', 'Nos', 141),
    ('ITM-133', '11 kV Four Pole & Line', 10, 'Cross Arm & Top', 69, 'CPC, 5 ft', '[]', 'Nos', 142),
    ('ITM-134', '11 kV Four Pole & Line', 10, 'Disc Insulator', 70, '11 kV, 45 kN, 3 disc + 1 hardware', '["Adpro"]', 'Set', 143),
    ('ITM-135', '11 kV Four Pole & Line', 10, 'Disc Insulator', 70, 'B&S, 45 kN', '[]', 'Nos', 144),
    ('ITM-136', '11 kV Four Pole & Line', 10, 'Pin Insulator', 71, '11 kV, 5 kN, with GI Pin', '["Adpro"]', 'Nos', 145),
    ('ITM-137', '11 kV Four Pole & Line', 10, 'Pin Insulator', 71, '10 kN', '[]', 'Nos', 146),
    ('ITM-138', '11 kV Four Pole & Line', 10, 'Insulator Pin', 72, '11 kV Pin', '[]', 'Nos', 147),
    ('ITM-139', '11 kV Four Pole & Line', 10, 'Horn Gap Fuse', 73, '11 kV, 3 Phase, with connector', '["Faraday Electricals"]', 'Set', 148),
    ('ITM-140', '11 kV Four Pole & Line', 10, 'Isolator', 74, '11 kV, 400A, GO switch, without earth switch', '["EE"]', 'Set', 149),
    ('ITM-141', '11 kV Four Pole & Line', 10, 'ACSR Conductor', 75, 'DOG', '[]', 'Mtr', 150),
    ('ITM-142', '11 kV Four Pole & Line', 10, 'ACSR Conductor', 75, 'DOG / Rabbit', '[]', 'Mtr', 151),
    ('ITM-143', '11 kV Four Pole & Line', 10, 'Line Clamp', 76, 'AL T-Clamp for DOG, 11 kV', '["Raunak Enterprises"]', 'Nos', 152),
    ('ITM-144', '11 kV Four Pole & Line', 10, 'Line Clamp', 76, 'PG Clamp for DOG, 11 kV', '["Raunak Enterprises"]', 'Nos', 153),
    ('ITM-145', '11 kV Four Pole & Line', 10, 'Stay Set', 77, '11 kV GI, 2400x20 mm, guy insulator + anchor plate', '[]', 'Nos', 154),
    ('ITM-146', '11 kV Four Pole & Line', 10, 'Stay Wire', 78, 'GI 8 mm', '[]', 'Kg', 155),
    ('ITM-147', '11 kV Four Pole & Line', 10, 'Earthing Wire', 79, 'IS 3043', '[]', 'Kg', 156),
    ('ITM-148', '11 kV Four Pole & Line', 10, 'Guarding Set', 80, 'Line Crossing', '[]', 'Nos', 157),
    ('ITM-149', '11 kV Four Pole & Line', 10, 'Earthing Rod (DP)', 81, '2.5 m', '[]', 'Nos', 158),
    ('ITM-150', '11 kV Four Pole & Line', 10, 'Nut Bolt Washer', 82, 'Assorted', '[]', 'Kg', 159),
    ('ITM-151', '11 kV Four Pole & Line', 10, 'Bolt Nut Washer Set', 83, 'M12x50 HDG 8.8', '[]', 'Nos', 160),
    ('ITM-152', '11 kV Four Pole & Line', 10, 'Bolt Nut Washer Set', 83, 'M16x150 HDG 8.8', '[]', 'Nos', 161),
    ('ITM-153', '11 kV Four Pole & Line', 10, 'Bolt Nut Washer Set', 83, 'M16x200 HDG 8.8', '[]', 'Nos', 162),
    ('ITM-154', '11 kV Four Pole & Line', 10, 'Bolt Nut Washer Set', 83, 'M16x250 HDG 8.8', '[]', 'Nos', 163),
    ('ITM-155', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Column 150x50x15x2.5, L 2350', '[]', 'Nos', 164),
    ('ITM-156', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Rafter 100x50x10x2, L 3957', '[]', 'Nos', 165),
    ('ITM-157', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Purlin HAT-1 80x40x22x5x1, L 67180', '[]', 'Nos', 166),
    ('ITM-158', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Purlin HAT-2 80x40x22x5x1, L 3100', '[]', 'Nos', 167),
    ('ITM-159', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Bracing-1 70x30x10x1.6, L 1930', '[]', 'Nos', 168),
    ('ITM-160', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Bracing-1 70x30x10x1.6, L 1820', '[]', 'Nos', 169),
    ('ITM-161', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Bracing-3 50x50x3, L 3220', '[]', 'Nos', 170),
    ('ITM-162', 'MMS 14x2 Parts', 11, 'MMS Member', 84, 'Bracing Connector 90x40x10x2, L 380', '[]', 'Nos', 171),
    ('ITM-163', 'MMS 14x2 Parts', 11, 'Rebar', 85, '12 mm Fe-500, 4200 mm', '[]', 'Mtr', 172),
    ('ITM-164', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M16x50 (Rafter-Column)', '[]', 'Nos', 173),
    ('ITM-165', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M10x40 (Rafter-Purlin)', '[]', 'Nos', 174),
    ('ITM-166', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M8x25 SS304 (Purlin-Module)', '[]', 'Nos', 175),
    ('ITM-167', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M16x40 (Column-Jointer)', '[]', 'Nos', 176),
    ('ITM-168', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M16x40 (Jointer-Bracing)', '[]', 'Nos', 177),
    ('ITM-169', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M16x40 (Bracing-Rafter)', '[]', 'Nos', 178),
    ('ITM-170', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M16x40 (Side Bracing-Column)', '[]', 'Nos', 179),
    ('ITM-171', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M12x30 (Column-Earthing)', '[]', 'Nos', 180),
    ('ITM-172', 'MMS 14x2 Parts', 11, 'MMS Hardware', 86, 'M10x40 (Purlin-Purlin)', '[]', 'Nos', 181)
) AS v(item_code, category, category_order, equipment, equipment_order, specification, makes, unit, sort_order)
ON CONFLICT DO NOTHING;

ALTER TABLE requirement_catalogue ENABLE ROW LEVEL SECURITY;
ALTER TABLE plant_requirement_quantities ENABLE ROW LEVEL SECURITY;
ALTER TABLE material_request_details ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON TABLE requirement_catalogue, plant_requirement_quantities,
            material_request_details FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON TABLE requirement_catalogue, plant_requirement_quantities,
            material_request_details FROM authenticated;
    END IF;
END $$;

COMMIT;
