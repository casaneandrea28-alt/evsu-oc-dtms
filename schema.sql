-- =============================================================================
-- Campus-Based Document Transaction and Monitoring System (EVSU-OC DTMS)
-- Eastern Visayas State University – Ormoc Campus
-- Complete Supabase PostgreSQL Schema, Indexes, Triggers, RLS, & Seed Data
-- =============================================================================
-- Run this script once in your Supabase SQL Editor. It is idempotent and safe
-- to re-run without duplicating seeded offices, contacts, or sample records.
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- -----------------------------------------------------------------------------
-- 1. OFFICES TABLE
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.offices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code VARCHAR(20) NOT NULL UNIQUE,
    name VARCHAR(150) NOT NULL,
    category VARCHAR(60) NOT NULL DEFAULT 'Administrative',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- -----------------------------------------------------------------------------
-- 2. CONTACTS TABLE (Senders, Recipients, and Campus Personnel)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.contacts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name VARCHAR(150) NOT NULL,
    designation VARCHAR(150),
    email VARCHAR(150),
    phone VARCHAR(50),
    office_id UUID
        CONSTRAINT fk_contacts_office
        REFERENCES public.offices(id)
        ON DELETE SET NULL,
    external_organization VARCHAR(200),
    is_staff BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- -----------------------------------------------------------------------------
-- 3. DOCUMENTS TABLE
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.documents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    reference_no VARCHAR(80) NOT NULL UNIQUE,
    direction VARCHAR(20) NOT NULL
        CONSTRAINT chk_documents_direction
        CHECK (direction IN ('Incoming', 'Outgoing', 'Internal')),
    document_type VARCHAR(60) NOT NULL
        CONSTRAINT chk_documents_type
        CHECK (document_type IN (
            'Memorandum',
            'Office Order',
            'Letter',
            'Indorsement',
            'Purchase Request',
            'Voucher/Payroll',
            'Report',
            'Other'
        )),
    subject VARCHAR(255) NOT NULL,
    description TEXT,
    sender_id UUID
        CONSTRAINT fk_documents_sender
        REFERENCES public.contacts(id)
        ON DELETE SET NULL,
    recipient_id UUID
        CONSTRAINT fk_documents_recipient
        REFERENCES public.contacts(id)
        ON DELETE SET NULL,
    originating_office_id UUID
        CONSTRAINT fk_documents_originating_office
        REFERENCES public.offices(id)
        ON DELETE SET NULL,
    current_office_id UUID
        CONSTRAINT fk_documents_current_office
        REFERENCES public.offices(id)
        ON DELETE SET NULL,
    assigned_personnel_id UUID
        CONSTRAINT fk_documents_assigned_personnel
        REFERENCES public.contacts(id)
        ON DELETE SET NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'Received'
        CONSTRAINT chk_documents_status
        CHECK (status IN ('Received', 'Pending', 'Forwarded', 'Acknowledged', 'Completed')),
    date_received_or_sent TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- -----------------------------------------------------------------------------
-- 4. DOCUMENT TRANSACTIONS TABLE (Chronological Routing & Confirmation Log)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.document_transactions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id UUID NOT NULL
        CONSTRAINT fk_transactions_document
        REFERENCES public.documents(id)
        ON DELETE CASCADE,
    action_type VARCHAR(80) NOT NULL,
    from_office_id UUID
        CONSTRAINT fk_transactions_from_office
        REFERENCES public.offices(id)
        ON DELETE SET NULL,
    to_office_id UUID
        CONSTRAINT fk_transactions_to_office
        REFERENCES public.offices(id)
        ON DELETE SET NULL,
    status_after VARCHAR(30) NOT NULL
        CONSTRAINT chk_transactions_status_after
        CHECK (status_after IN ('Received', 'Pending', 'Forwarded', 'Acknowledged', 'Completed')),
    handled_by_id UUID
        CONSTRAINT fk_transactions_handled_by
        REFERENCES public.contacts(id)
        ON DELETE SET NULL,
    transaction_date TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    remarks TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- -----------------------------------------------------------------------------
-- 5. INDEXES FOR FAST FILTERING & ROUTING QUERIES
-- -----------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_offices_category ON public.offices(category);

CREATE INDEX IF NOT EXISTS idx_contacts_office_id ON public.contacts(office_id);
CREATE INDEX IF NOT EXISTS idx_contacts_is_staff ON public.contacts(is_staff);
CREATE INDEX IF NOT EXISTS idx_contacts_full_name ON public.contacts(full_name);

CREATE INDEX IF NOT EXISTS idx_documents_status ON public.documents(status);
CREATE INDEX IF NOT EXISTS idx_documents_direction ON public.documents(direction);
CREATE INDEX IF NOT EXISTS idx_documents_document_type ON public.documents(document_type);
CREATE INDEX IF NOT EXISTS idx_documents_originating_office ON public.documents(originating_office_id);
CREATE INDEX IF NOT EXISTS idx_documents_current_office ON public.documents(current_office_id);
CREATE INDEX IF NOT EXISTS idx_documents_assigned_personnel ON public.documents(assigned_personnel_id);
CREATE INDEX IF NOT EXISTS idx_documents_date_received_or_sent ON public.documents(date_received_or_sent DESC);
CREATE INDEX IF NOT EXISTS idx_documents_updated_at ON public.documents(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_transactions_document_id ON public.document_transactions(document_id);
CREATE INDEX IF NOT EXISTS idx_transactions_transaction_date ON public.document_transactions(transaction_date DESC);
CREATE INDEX IF NOT EXISTS idx_transactions_from_office ON public.document_transactions(from_office_id);
CREATE INDEX IF NOT EXISTS idx_transactions_to_office ON public.document_transactions(to_office_id);
CREATE INDEX IF NOT EXISTS idx_transactions_handled_by ON public.document_transactions(handled_by_id);

-- -----------------------------------------------------------------------------
-- 6. AUTO-UPDATE TRIGGER FOR documents.updated_at
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.set_documents_updated_at()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_documents_updated_at ON public.documents;
CREATE TRIGGER trg_documents_updated_at
    BEFORE UPDATE ON public.documents
    FOR EACH ROW
    EXECUTE FUNCTION public.set_documents_updated_at();

-- -----------------------------------------------------------------------------
-- 7. SUPABASE DATA API GRANTS & ROW-LEVEL SECURITY POLICIES
-- -----------------------------------------------------------------------------
-- Note: This Flask application accesses Supabase server-side using the project
-- API key configured in .env. If you later enable per-office Supabase Auth,
-- tighten these policies to scope rows to authenticated office accounts.
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO anon, authenticated, service_role;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO anon, authenticated, service_role;

ALTER TABLE public.offices ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.contacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.document_transactions ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allow full access to offices for DTMS app" ON public.offices;
CREATE POLICY "Allow full access to offices for DTMS app"
    ON public.offices FOR ALL TO anon, authenticated
    USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Allow full access to contacts for DTMS app" ON public.contacts;
CREATE POLICY "Allow full access to contacts for DTMS app"
    ON public.contacts FOR ALL TO anon, authenticated
    USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Allow full access to documents for DTMS app" ON public.documents;
CREATE POLICY "Allow full access to documents for DTMS app"
    ON public.documents FOR ALL TO anon, authenticated
    USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Allow full access to document_transactions for DTMS app" ON public.document_transactions;
CREATE POLICY "Allow full access to document_transactions for DTMS app"
    ON public.document_transactions FOR ALL TO anon, authenticated
    USING (true) WITH CHECK (true);

-- -----------------------------------------------------------------------------
-- 8. SEED DATA: AUTHENTIC EVSU – ORMOC CAMPUS OFFICES (16 OFFICES)
-- -----------------------------------------------------------------------------
INSERT INTO public.offices (id, code, name, category) VALUES
    ('10000000-0000-4000-8000-000000000001', 'OCD',  'Office of the Campus Director',             'Executive'),
    ('10000000-0000-4000-8000-000000000002', 'REG',  'Registrar''s Office',                       'Academic Services'),
    ('10000000-0000-4000-8000-000000000003', 'HRMO', 'Human Resource Management Office',          'Administrative'),
    ('10000000-0000-4000-8000-000000000004', 'ACCT', 'Accounting Office',                         'Finance'),
    ('10000000-0000-4000-8000-000000000005', 'BUDG', 'Budget Office',                             'Finance'),
    ('10000000-0000-4000-8000-000000000006', 'CASH', 'Cashier and Disbursing Office',             'Finance'),
    ('10000000-0000-4000-8000-000000000007', 'PROC', 'Procurement Unit',                          'Administrative'),
    ('10000000-0000-4000-8000-000000000008', 'SASO', 'Student Affairs and Services Office',       'Student Services'),
    ('10000000-0000-4000-8000-000000000009', 'ITD',  'Computer Studies / IT Department',          'Academic'),
    ('10000000-0000-4000-8000-000000000010', 'ENGD', 'Engineering Department',                    'Academic'),
    ('10000000-0000-4000-8000-000000000011', 'BMD',  'Business and Management Department',        'Academic'),
    ('10000000-0000-4000-8000-000000000012', 'TED',  'Teacher Education Department',              'Academic'),
    ('10000000-0000-4000-8000-000000000013', 'INDT', 'Industrial Technology Department',          'Academic'),
    ('10000000-0000-4000-8000-000000000014', 'RDE',  'Research, Development & Extension Office',  'Research & Quality'),
    ('10000000-0000-4000-8000-000000000015', 'QAAC', 'Quality Assurance Accreditation Center',    'Research & Quality'),
    ('10000000-0000-4000-8000-000000000016', 'EXT',  'External Agency / Outside Sender',          'External')
ON CONFLICT (code) DO NOTHING;

-- -----------------------------------------------------------------------------
-- 9. SEED DATA: EVSU-OC PERSONNEL & EXTERNAL CONTACTS (6 CONTACTS)
-- -----------------------------------------------------------------------------
INSERT INTO public.contacts (id, full_name, designation, email, phone, office_id, external_organization, is_staff) VALUES
    (
        '20000000-0000-4000-8000-000000000001',
        'Dr. Beatriz M. Navarro',
        'Campus Director',
        'ocd.ormoc@evsu.edu.ph',
        '(053) 561-2101',
        '10000000-0000-4000-8000-000000000001',
        NULL,
        TRUE
    ),
    (
        '20000000-0000-4000-8000-000000000002',
        'Engr. Mateo R. Villanueva',
        'Campus Registrar III',
        'registrar.ormoc@evsu.edu.ph',
        '(053) 561-2104',
        '10000000-0000-4000-8000-000000000002',
        NULL,
        TRUE
    ),
    (
        '20000000-0000-4000-8000-000000000003',
        'Ms. Clarissa D. Mendoza',
        'Administrative Officer IV (HRMO)',
        'hrmo.ormoc@evsu.edu.ph',
        '(053) 561-2108',
        '10000000-0000-4000-8000-000000000003',
        NULL,
        TRUE
    ),
    (
        '20000000-0000-4000-8000-000000000004',
        'Prof. Rafael L. Alcantara',
        'Department Head, Computer Studies / IT',
        'itd.ormoc@evsu.edu.ph',
        '(053) 561-2115',
        '10000000-0000-4000-8000-000000000009',
        NULL,
        TRUE
    ),
    (
        '20000000-0000-4000-8000-000000000005',
        'Mr. Lorenzo P. Catungal',
        'Procurement & Supply Officer',
        'procurement.ormoc@evsu.edu.ph',
        '(053) 561-2119',
        '10000000-0000-4000-8000-000000000007',
        NULL,
        TRUE
    ),
    (
        '20000000-0000-4000-8000-000000000006',
        'Dir. Evelyn S. Bautista',
        'Regional Director IV',
        'chedro8@ched.gov.ph',
        '(053) 323-3915',
        '10000000-0000-4000-8000-000000000016',
        'Commission on Higher Education (CHED) Regional Office VIII',
        FALSE
    )
ON CONFLICT (id) DO NOTHING;

-- -----------------------------------------------------------------------------
-- 10. SEED DATA: SAMPLE DOCUMENTS & INITIAL TRANSACTION HISTORY
-- -----------------------------------------------------------------------------
INSERT INTO public.documents (
    id, reference_no, direction, document_type, subject, description,
    sender_id, recipient_id, originating_office_id, current_office_id,
    assigned_personnel_id, status, date_received_or_sent
) VALUES
    (
        '30000000-0000-4000-8000-000000000001',
        'EVSU-OC-2026-1215-091500',
        'Incoming',
        'Memorandum',
        'CHEDRO VIII Guidelines on Academic Calendar Synchronization for AY 2026-2027',
        'Regional directive outlining unified opening dates, institutional accreditation milestones, and semester compliance schedules.',
        '20000000-0000-4000-8000-000000000006',
        '20000000-0000-4000-8000-000000000001',
        '10000000-0000-4000-8000-000000000016',
        '10000000-0000-4000-8000-000000000002',
        '20000000-0000-4000-8000-000000000002',
        'Forwarded',
        NOW() - INTERVAL '2 days'
    ),
    (
        '30000000-0000-4000-8000-000000000002',
        'EVSU-OC-2026-1216-103025',
        'Internal',
        'Purchase Request',
        'Procurement of Network Switches and Laboratory Workstations for ITD Lab 3',
        'Annual capital outlay purchase request for 20 desktop units and managed gigabit switches supporting BSIT capstone classes.',
        '20000000-0000-4000-8000-000000000004',
        '20000000-0000-4000-8000-000000000005',
        '10000000-0000-4000-8000-000000000009',
        '10000000-0000-4000-8000-000000000005',
        '20000000-0000-4000-8000-000000000005',
        'Pending',
        NOW() - INTERVAL '1 day'
    ),
    (
        '30000000-0000-4000-8000-000000000003',
        'EVSU-OC-2026-1216-142010',
        'Internal',
        'Indorsement',
        'Endorsement of Part-Time Faculty Contract Renewals for Second Semester',
        'Verified teaching loads and credentials for 12 lecturers across Engineering and Business & Management departments.',
        '20000000-0000-4000-8000-000000000003',
        '20000000-0000-4000-8000-000000000001',
        '10000000-0000-4000-8000-000000000003',
        '10000000-0000-4000-8000-000000000001',
        '20000000-0000-4000-8000-000000000001',
        'Received',
        NOW() - INTERVAL '14 hours'
    ),
    (
        '30000000-0000-4000-8000-000000000004',
        'EVSU-OC-2026-1214-084500',
        'Outgoing',
        'Report',
        'Q4 Institutional Accreditation Readiness & Self-Survey Compliance Report',
        'Compiled campus compliance documentation for AACCUP Level III program evaluation submitted to Main Campus and CHEDRO VIII.',
        '20000000-0000-4000-8000-000000000001',
        '20000000-0000-4000-8000-000000000006',
        '10000000-0000-4000-8000-000000000015',
        '10000000-0000-4000-8000-000000000016',
        '20000000-0000-4000-8000-000000000001',
        'Acknowledged',
        NOW() - INTERVAL '3 days'
    ),
    (
        '30000000-0000-4000-8000-000000000005',
        'EVSU-OC-2026-1212-160540',
        'Internal',
        'Office Order',
        'Designation of Campus Intramurals Technical & Safety Committee',
        'Official office order detailing committee chairpersons, medical standby schedule, and student marshal assignments.',
        '20000000-0000-4000-8000-000000000001',
        '20000000-0000-4000-8000-000000000004',
        '10000000-0000-4000-8000-000000000001',
        '10000000-0000-4000-8000-000000000008',
        '20000000-0000-4000-8000-000000000003',
        'Completed',
        NOW() - INTERVAL '5 days'
    )
ON CONFLICT (reference_no) DO NOTHING;

INSERT INTO public.document_transactions (
    id, document_id, action_type, from_office_id, to_office_id,
    status_after, handled_by_id, transaction_date, remarks
) VALUES
    (
        '40000000-0000-4000-8000-000000000001',
        '30000000-0000-4000-8000-000000000001',
        'Document Registered',
        '10000000-0000-4000-8000-000000000016',
        '10000000-0000-4000-8000-000000000001',
        'Received',
        '20000000-0000-4000-8000-000000000001',
        NOW() - INTERVAL '2 days',
        'Incoming memorandum logged at the Office of the Campus Director receiving desk.'
    ),
    (
        '40000000-0000-4000-8000-000000000002',
        '30000000-0000-4000-8000-000000000001',
        'Forwarded to Office',
        '10000000-0000-4000-8000-000000000001',
        '10000000-0000-4000-8000-000000000002',
        'Forwarded',
        '20000000-0000-4000-8000-000000000001',
        NOW() - INTERVAL '1 day 18 hours',
        'Endorsed to Registrar''s Office for academic calendar alignment and faculty briefing.'
    ),
    (
        '40000000-0000-4000-8000-000000000003',
        '30000000-0000-4000-8000-000000000002',
        'Document Registered',
        '10000000-0000-4000-8000-000000000009',
        '10000000-0000-4000-8000-000000000007',
        'Received',
        '20000000-0000-4000-8000-000000000005',
        NOW() - INTERVAL '1 day',
        'Purchase request received by Procurement Unit with technical specifications attached.'
    ),
    (
        '40000000-0000-4000-8000-000000000004',
        '30000000-0000-4000-8000-000000000002',
        'Marked Pending for Review',
        '10000000-0000-4000-8000-000000000007',
        '10000000-0000-4000-8000-000000000005',
        'Pending',
        '20000000-0000-4000-8000-000000000005',
        NOW() - INTERVAL '18 hours',
        'Routed to Budget Office for Obligation Request (ObR) and fund availability verification.'
    ),
    (
        '40000000-0000-4000-8000-000000000005',
        '30000000-0000-4000-8000-000000000003',
        'Document Registered',
        '10000000-0000-4000-8000-000000000003',
        '10000000-0000-4000-8000-000000000001',
        'Received',
        '20000000-0000-4000-8000-000000000003',
        NOW() - INTERVAL '14 hours',
        'Submitted to Office of the Campus Director for signature and final approval.'
    ),
    (
        '40000000-0000-4000-8000-000000000006',
        '30000000-0000-4000-8000-000000000004',
        'Document Registered',
        '10000000-0000-4000-8000-000000000015',
        '10000000-0000-4000-8000-000000000001',
        'Forwarded',
        '20000000-0000-4000-8000-000000000001',
        NOW() - INTERVAL '3 days',
        'Accreditation report signed by Campus Director and transmitted to CHEDRO VIII.'
    ),
    (
        '40000000-0000-4000-8000-000000000007',
        '30000000-0000-4000-8000-000000000004',
        'Acknowledged Receipt',
        '10000000-0000-4000-8000-000000000001',
        '10000000-0000-4000-8000-000000000016',
        'Acknowledged',
        '20000000-0000-4000-8000-000000000006',
        NOW() - INTERVAL '2 days 4 hours',
        'CHED Regional Office VIII acknowledged electronic and hardcopy receipt.'
    ),
    (
        '40000000-0000-4000-8000-000000000008',
        '30000000-0000-4000-8000-000000000005',
        'Document Registered',
        '10000000-0000-4000-8000-000000000001',
        '10000000-0000-4000-8000-000000000008',
        'Received',
        '20000000-0000-4000-8000-000000000001',
        NOW() - INTERVAL '5 days',
        'Office order issued to Student Affairs and Services Office for dissemination.'
    ),
    (
        '40000000-0000-4000-8000-000000000009',
        '30000000-0000-4000-8000-000000000005',
        'Completed & Filed',
        '10000000-0000-4000-8000-000000000008',
        '10000000-0000-4000-8000-000000000008',
        'Completed',
        '20000000-0000-4000-8000-000000000003',
        NOW() - INTERVAL '4 days',
        'All committee members notified and signed copies archived at SASO.'
    )
ON CONFLICT (id) DO NOTHING;

-- -----------------------------------------------------------------------------
-- 11. HUMAN-READABLE SUPABASE VIEWS (Resolve UUIDs to Names & Office Codes)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW public.v_transaction_history
WITH (security_invoker = true) AS
SELECT
    dt.id AS transaction_id,
    TO_CHAR(dt.transaction_date AT TIME ZONE 'Asia/Manila', 'Mon DD, YYYY HH12:MI AM') AS transaction_date_pht,
    dt.transaction_date,
    d.reference_no,
    d.subject AS document_subject,
    d.document_type,
    d.direction,
    dt.action_type,
    dt.status_after,
    COALESCE(fo.code, 'EXT/INIT') AS from_office_code,
    fo.name AS from_office_name,
    to_off.code AS to_office_code,
    to_off.name AS to_office_name,
    hb.full_name AS handled_by_name,
    hb.designation AS handled_by_designation,
    dt.remarks,
    dt.created_at
FROM public.document_transactions dt
LEFT JOIN public.documents d ON d.id = dt.document_id
LEFT JOIN public.offices fo ON fo.id = dt.from_office_id
LEFT JOIN public.offices to_off ON to_off.id = dt.to_office_id
LEFT JOIN public.contacts hb ON hb.id = dt.handled_by_id
ORDER BY dt.transaction_date DESC, dt.created_at DESC;

CREATE OR REPLACE VIEW public.v_documents_overview
WITH (security_invoker = true) AS
SELECT
    d.id AS document_id,
    d.reference_no,
    d.direction,
    d.document_type,
    d.subject,
    d.status,
    s.full_name AS sender_name,
    COALESCE(s.external_organization, so.name) AS sender_organization,
    r.full_name AS recipient_name,
    oo.code AS originating_office_code,
    oo.name AS originating_office_name,
    co.code AS current_office_code,
    co.name AS current_office_name,
    ap.full_name AS assigned_personnel_name,
    TO_CHAR(d.date_received_or_sent AT TIME ZONE 'Asia/Manila', 'Mon DD, YYYY HH12:MI AM') AS date_received_or_sent_pht,
    d.date_received_or_sent,
    d.description,
    d.updated_at
FROM public.documents d
LEFT JOIN public.contacts s ON s.id = d.sender_id
LEFT JOIN public.offices so ON so.id = s.office_id
LEFT JOIN public.contacts r ON r.id = d.recipient_id
LEFT JOIN public.offices oo ON oo.id = d.originating_office_id
LEFT JOIN public.offices co ON co.id = d.current_office_id
LEFT JOIN public.contacts ap ON ap.id = d.assigned_personnel_id
ORDER BY d.date_received_or_sent DESC, d.created_at DESC;

CREATE OR REPLACE VIEW public.v_contacts_directory
WITH (security_invoker = true) AS
SELECT
    c.id AS contact_id,
    c.full_name,
    CASE WHEN c.is_staff THEN 'EVSU-OC Staff' ELSE 'External' END AS classification,
    c.designation,
    o.code AS office_code,
    o.name AS office_name,
    c.external_organization,
    c.email,
    c.phone,
    c.created_at
FROM public.contacts c
LEFT JOIN public.offices o ON o.id = c.office_id
ORDER BY c.is_staff DESC, c.full_name ASC;

GRANT SELECT ON public.v_transaction_history, public.v_documents_overview, public.v_contacts_directory
    TO anon, authenticated, service_role;

-- Refresh PostgREST schema cache immediately
NOTIFY pgrst, 'reload schema';
