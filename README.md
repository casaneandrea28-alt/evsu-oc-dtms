# EVSU – Ormoc Campus Document Transaction and Monitoring System (EVSU-OC DTMS)

A campus-based web application for registering, routing, confirming, and monitoring official documents across offices and departments of **Eastern Visayas State University – Ormoc Campus (EVSU-OC)**, built with **Python (Flask)**, **Supabase (PostgreSQL)**, **Tailwind CSS**, and **Vanilla JavaScript**.

---

## Project Structure

```text
evsu-oc-dtms/
├── schema.sql                  # Supabase PostgreSQL DDL, FK constraints, indexes, RLS & seed data
├── requirements.txt            # Flask, supabase, python-dotenv
├── .env.example                # Environment variable template
├── .env                        # Local environment configuration
├── app.py                      # Flask server, REST API routes & Supabase integration
├── static/
│   └── images/
│       └── evsu-logo.png       # Official EVSU 1907 institutional seal
├── templates/
│   └── index.html              # SPA-style dashboard, modals, filters & timeline UI
└── README.md                   # Setup, Supabase SQL execution & run instructions
```

---

## 1. Initialize the Database in Supabase

1. Open your [Supabase Dashboard](https://supabase.com/dashboard) and select your project.
2. Navigate to **SQL Editor** in the left sidebar and click **New query**.
3. Copy the entire contents of [`schema.sql`](./schema.sql) and click **Run**.

Running `schema.sql` creates:
- **`offices`**: 16 authentic EVSU – Ormoc Campus offices (`OCD`, `REG`, `HRMO`, `ACCT`, `BUDG`, `CASH`, `PROC`, `SASO`, `ITD`, `ENGD`, `BMD`, `TED`, `INDT`, `RDE`, `QAAC`, `EXT`).
- **`contacts`**: EVSU-OC staff members and external agency contacts (e.g., CHED Regional Office VIII).
- **`documents`**: Master document registry with `Incoming`, `Outgoing`, and `Internal` directions, five tracked statuses (`Received`, `Pending`, `Forwarded`, `Acknowledged`, `Completed`), explicit foreign-key constraint names for PostgREST joins, and sample EVSU-OC records.
- **`document_transactions`**: Chronological routing, receiving, and release audit trail linked with `ON DELETE CASCADE`.
- **Indexes, Triggers & RLS Policies**: Automatic `updated_at` trigger, lookup indexes, and API access policies.

---

## 2. Configure Environment Variables

Copy `.env.example` to `.env` if needed and confirm your Supabase credentials:

```env
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_KEY=your-supabase-anon-or-service-role-key
FLASK_SECRET_KEY=replace-with-a-random-secret-key
FLASK_DEBUG=true
PORT=5000
```

> **Note:** `SUPABASE_URL` should be your base Project URL (`https://<project-ref>.supabase.co` without `/rest/v1/`). If `/rest/v1/` is accidentally included, `app.py` strips it automatically.

---

## 3. Install Dependencies & Run Locally

```bash
cd evsu-oc-dtms
pip install -r requirements.txt
python app.py
```

Open your browser to **http://127.0.0.1:5000**.

---

## 4. Deploy Live on Vercel (Free Public URL)

Vercel supports Python Flask (`app.py`) natively:

1. Push this repository to GitHub.
2. Go to [vercel.com/new](https://vercel.com/new), sign in with GitHub, and **Import** your `evsu-oc-dtms` repository.
3. Under **Environment Variables**, add:
   - `SUPABASE_URL` = your base Supabase Project URL (e.g. `https://<project-ref>.supabase.co`)
   - `SUPABASE_KEY` = your Supabase API key
   - `FLASK_SECRET_KEY` = a strong random secret string
4. Click **Deploy** — Vercel serves static assets from `public/` and routes Flask requests through `app.py`.

---

## 5. REST API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Serves the EVSU-OC DTMS web dashboard |
| `GET` | `/api/health` | Verifies Supabase connection and schema readiness |
| `GET` | `/api/dashboard` | Returns KPI status counts, direction totals & office breakdown |
| `GET` | `/api/offices` | Lists campus offices |
| `GET` / `POST` | `/api/documents` | Lists/searches/filters documents or registers a new document (with auto initial transaction) |
| `GET` / `PUT` / `DELETE` | `/api/documents/<id>` | Fetches, updates metadata, or deletes a document |
| `POST` | `/api/documents/<id>/route` | Records routing/confirmation timestamp, destination office, handler, remarks & status |
| `GET` | `/api/documents/<id>/transactions` | Fetches chronological per-document routing timeline |
| `GET` | `/api/transactions` | Lists/filters campus-wide transaction audit log |
| `DELETE` | `/api/transactions/<id>` | Deletes a single transaction log entry |
| `GET` / `POST` | `/api/contacts` | Lists/searches directory or adds a staff/external contact |
| `PUT` / `DELETE` | `/api/contacts/<id>` | Updates or deletes a contact |
