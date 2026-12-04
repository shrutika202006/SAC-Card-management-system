# SAC Management System

A Flask application for student SAC applications, student profiles, online teacher approval, and approved-card printing.

## Features

- Responsive college homepage with the existing college logo, campus image, live database statistics, and student/staff navigation
- Student registration with a unique email address and securely hashed password
- Legacy student accounts can continue to use their existing username
- Personal profile with a private JPG/JPEG/PNG photo upload and preview
- Server-validated profile completion shows missing details or SAC Card creation and existing application actions directly on the profile page
- Students land on My Profile after login; it contains their SAC application details and the legacy `/dashboard` URL redirects there
- Marathi/Devanagari student, mother, and father names are stored and rendered without transliteration
- SAC Card PDFs embed a bundled Noto Sans Devanagari font and use HarfBuzz shaping for searchable Marathi text
- Required profile and academic fields are validated in the browser and on the server; a student photo is required before application submission
- Semester-wise SAC applications, category selection, and course details
- Students can independently create and track SAC Cards for Semesters I–VI; each student/year/semester application has a separate record and unique card ID, and Admins can create and filter cards semester-wise
- Separate student and admin/teacher login routes with server-side role checks
- Database-driven admin statistics, searchable and filterable application lists, and pagination
- Student records and application detail pages with private photo access
- Teacher approval and rejection records include the reviewing account and date; rejection reasons are shown to students
- Class-scoped Teachers can soft-delete assigned student profiles with a required reason; approved SAC records require extra confirmation, and an admin-only audit history is retained
- Students can track submission/review dates and print or download a SAC card only after approval
- Private student photo and signature files; existing local records are not deleted by the schema updates
- PostgreSQL support for hosted use; SQLite is the local default

## Run locally on Windows

1. Install Python 3.10 or later.
2. Open this project folder in VS Code, then run in PowerShell:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

3. Generate a development secret and place it in `.env` as `SECRET_KEY`. For example:

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

   The app uses SQLite by default and stores it under `%LOCALAPPDATA%\SAC_Management_System`. Photo and signature uploads are kept in a private folder there as well.

   On startup, the app applies idempotent additive database updates for profile names and application submission/review timestamps. It adds a unique student/year/semester index when existing records permit it; legacy records are never deleted or overwritten. If duplicate legacy pairs exist, the application logs the condition and still checks for duplicates before creating new cards.

4. Start the server:

   ```powershell
   python app.py
   ```

5. Open `http://127.0.0.1:5000` in a browser. Set `FLASK_DEBUG=true` in the local environment only if you need Flask's development debugger.

New students register with their full name and email address. After registration, they are signed in and can complete their profile. Teachers use a separate login at `/teacher/login`.

## Class-wise staff accounts

Provision the separate Teacher and Admin accounts for every configured class:

```powershell
flask --app app provision-class-staff
```

This idempotent command creates or updates one scoped Teacher and Admin per class. It does not print passwords or reset existing passwords. For newly created accounts, the initial password is `SAC@` followed by that account's username; passwords are stored as hashes, and first login forces a password change to a unique password of at least 12 characters. Teachers sign in at `/teacher/login`; Admins sign in at `/admin/login`. Their dashboard, student records, and approval actions are restricted to their assigned faculty and class.

To create the initial bootstrap administrator, run:

```powershell
flask --app app init-admin
```

The bootstrap account must be assigned to one faculty and class before it can access student records. For example:

```powershell
flask --app app assign-staff admin
```

The command prompts for a valid faculty and one of its classes. Existing class-specific accounts are preserved and their assignment is updated by `provision-class-staff`; credentials are not reset. Legacy `create-admin` and `create-teacher` commands remain available, but unassigned staff cannot view or act on student records.

Deactivate or reactivate a staff login without deleting its records:

```powershell
flask --app app set-staff-status Tybcs123 inactive
flask --app app set-staff-status Tybcs123 active
```

## Test

```powershell
python -m unittest discover -s tests -v
node --check static/js/main.js
```

The workflow tests use an isolated temporary SQLite database.

## Deploy to Render

The app is prepared for a single-instance Render Web Service backed by managed PostgreSQL and a persistent disk. Render runs the application independently of your computer; your laptop does not need to stay on.

1. Push this project folder to a private GitHub repository. If the repository contains this project inside another directory, set Render's **Root Directory** to `SAC_Management_System`; leave it blank if the repository root is this project.
2. In Render, create a managed PostgreSQL database in the same region as the web service. Copy its **internal** connection URL into the web service's `DATABASE_URL` environment variable. The app converts standard PostgreSQL URLs to the `psycopg` driver format.
3. Create a Render Web Service connected to the repository and configure:
   - **Build command:** `pip install -r requirements.txt`
   - **Start command:** `gunicorn app:app`
4. Add these environment variables to the web service:
   - `APP_ENV` = `production`
   - `SECRET_KEY` = a randomly generated secret of at least 32 characters
   - `DATABASE_URL` = the managed PostgreSQL connection URL
   - `UPLOAD_DIR` = `/var/data/sac_uploads`
5. Attach a persistent disk to the web service, mounted at `/var/data`, then deploy. Production startup refuses to run without a PostgreSQL URL, a secret key, and a configured upload directory. Keep the disk mount path and `UPLOAD_DIR` consistent.
6. Create the first administrator from the Render shell, if available, using `flask --app app init-admin`; choose a strong unique production password rather than the development password. Alternatively, run that command from a trusted admin machine configured with the production environment variables and database URL. Create teacher accounts with `flask --app app create-teacher`.
7. Test student registration, photo upload, application submission, teacher approval/rejection, and approved-card printing using test accounts before inviting students.

Render persistent disks require a paid service and keep uploaded files only under the mounted path. A service with a disk should remain a single instance; do not scale it horizontally without moving uploads to shared object storage. The production database and disk should be backed up under the institution's retention policy.

The hosted PostgreSQL database is separate from the local SQLite database. Existing local records are not copied automatically; plan and verify any data transfer separately before using production student records.

## Upload and logo locations

- College logo: `static/images/college_logo.png`
- Student photos and signatures: private storage outside `static`, served through authenticated routes
- Local upload directory: `%LOCALAPPDATA%\SAC_Management_System\sac_uploads` by default
- Hosted upload directory: configured by `UPLOAD_DIR` on persistent storage

## Production settings

Copy `.env.example` to `.env` for local environment configuration. Production secrets and database URLs should be configured in the hosting provider's environment settings, not committed to the repository. The app enables secure session cookies in production and disables Flask debug mode.
