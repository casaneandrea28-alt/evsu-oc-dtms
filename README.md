# EVSU – Ormoc Campus Document Transaction and Monitoring System (EVSU-OC DTMS)

A dual-portal campus web application for **Eastern Visayas State University – Ormoc Campus (EVSU-OC)** built with **Python (Flask)**, **Supabase (PostgreSQL + Supabase Auth + Supabase Storage)**, **Tailwind CSS**, and **Vanilla JavaScript**.

---

## Project Structure

```text
evsu-oc-dtms/
├── schema.sql                      # Supabase DDL: profiles, documents, attachments, storage bucket, views & seeds
├── requirements.txt                # Flask, supabase, python-dotenv, Werkzeug
├── .env.example                    # Environment variable template
├── .env                            # Local environment configuration (ignored by Git)
├── app.py                          # Flask server, Auth decorators, Storage uploads, & REST APIs
├── public/
│   └── static/images/evsu-logo.png # EVSU seal served via Vercel CDN
├── static/
│   └── images/evsu-logo.png        # EVSU seal served by local Flask
├── templates/
│   ├── login.html                  # Unified Student & Office Staff Login / Sign Up portal
│   ├── student_dashboard.html      # Student submission, attachment upload & live tracker portal
│   └── staff_dashboard.html        # Office Staff routing, attachment preview, audit log & directory
└── README.md                       # Setup, Supabase execution, Vercel deploy & run instructions
```

---

## 1. Initialize / Upgrade the Database & Storage in Supabase

1. Open your [Supabase Dashboard](https://supabase.com/dashboard) &rarr; **SQL Editor** &rarr; **New query**.
2. Paste the entire contents of [`schema.sql`](./schema.sql) and click **Run**.

This creates/upgrades:
- **`offices`**: 16 authentic EVSU – Ormoc Campus offices (`OCD`, `REG`, `HRMO`, `ACCT`, `BUDG`, `CASH`, `PROC`, `SASO`, `ITD`, `ENGD`, `BMD`, `TED`, `INDT`, `RDE`, `QAAC`, `EXT`).
- **`profiles`**: Linked to `auth.users(id)` storing `role` (`student` or `staff`), Student ID/Program/Year, or Staff Office/Designation.
- **`documents` & `document_attachments`**: Tracks office correspondence and student submissions (`Returned` status included) alongside uploaded file metadata.
- **`document_transactions`**: Chronological routing, confirmation, and staff profile audit trail (`handled_by_profile_id`).
- **`document-attachments` Storage Bucket**: Publicly readable bucket with storage policies for PDFs and images.
- **Readable Views**: `v_transaction_history`, `v_documents_overview`, and `v_contacts_directory`.

> **Supabase Auth Tip (for instant testing):** Under **Authentication &rarr; Providers &rarr; Email**, disabling **Confirm email** lets newly registered students and staff log in immediately without waiting for email verification.

---

## 2. Configure Environment Variables

Copy `.env.example` to `.env` if needed:

```env
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_KEY=your-supabase-anon-or-service-role-key
FLASK_SECRET_KEY=replace-with-a-strong-random-secret-key
FLASK_DEBUG=true
PORT=5000
```

---

## 3. Run Locally

```bash
cd evsu-oc-dtms
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:5000** (redirects to `/login`).

---

## 4. Deploy on Vercel

1. Push the repository to GitHub.
2. Import it at [vercel.com/new](https://vercel.com/new).
3. Add `SUPABASE_URL`, `SUPABASE_KEY`, and `FLASK_SECRET_KEY` under **Environment Variables**.
4. Click **Deploy**.
