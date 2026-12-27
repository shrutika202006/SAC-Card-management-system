import io
import hashlib
import json
import math
from html import escape as html_escape
import os
import smtplib
import ssl
from email.message import EmailMessage
import re
import secrets
import uuid
from io import BytesIO
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import click
from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
    Response,
)
from flask_sqlalchemy import SQLAlchemy
from markupsafe import Markup
from sqlalchemy import Index, inspect, or_, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from werkzeug.datastructures import FileStorage
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage, LongTable
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from PIL import Image as PILImage, ImageOps, UnidentifiedImageError
try:  # Optional: decode iPhone HEIC/HEIF photos when pillow-heif is installed.
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_SUPPORTED = True
except ImportError:
    HEIF_SUPPORTED = False
from reportlab.lib.pagesizes import landscape
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# --------------------------------------------------
# Flask application and path configuration
# --------------------------------------------------

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
SAC_PDF_FONT_DIR = os.path.join(BASE_DIR, "static", "fonts")
SAC_PDF_FONT_REGULAR = "SACDevanagari"
SAC_PDF_FONT_BOLD = "SACDevanagari-Bold"
pdfmetrics.registerFont(TTFont(
    SAC_PDF_FONT_REGULAR,
    os.path.join(SAC_PDF_FONT_DIR, "SACDevanagari-Regular.ttf"),
    shapable=True,
))
pdfmetrics.registerFont(TTFont(
    SAC_PDF_FONT_BOLD,
    os.path.join(SAC_PDF_FONT_DIR, "SACDevanagari-Bold.ttf"),
    shapable=True,
))
if not all(
    pdfmetrics.getFont(font_name).shapable
    for font_name in (SAC_PDF_FONT_REGULAR, SAC_PDF_FONT_BOLD)
):
    raise RuntimeError(
        "Install uharfbuzz to shape Devanagari text in SAC Card PDFs."
    )
pdfmetrics.registerFontFamily(
    SAC_PDF_FONT_REGULAR,
    normal=SAC_PDF_FONT_REGULAR,
    bold=SAC_PDF_FONT_BOLD,
    italic=SAC_PDF_FONT_REGULAR,
    boldItalic=SAC_PDF_FONT_BOLD,
)


class SACPDFParagraph(Paragraph):
    def __init__(self, text, style, *args, **kwargs):
        self.actual_text = str(text)
        super().__init__(self.actual_text, style, *args, **kwargs)

    def draw(self):
        if re.search(r"[\u0900-\u097f]", self.actual_text):
            actual_text = self.actual_text.encode("utf-16-be").hex().upper()
            self.canv._code.append(
                f"/Span << /ActualText <FEFF{actual_text}> >> BDC"
            )
            super().draw()
            self.canv._code.append("EMC")
            return
        super().draw()


def sac_pdf_value_paragraph(value, styles, **style_options):
    text = str(value)
    has_devanagari = bool(re.search(r"[\u0900-\u097f]", text))
    style = ParagraphStyle(
        name="SACPDFValue",
        parent=styles["Normal"],
        fontName=(
            SAC_PDF_FONT_REGULAR
            if has_devanagari
            else styles["Normal"].fontName
        ),
        shaping=has_devanagari,
        **style_options,
    )
    paragraph_class = SACPDFParagraph if has_devanagari else Paragraph
    return paragraph_class(text, style)


def sac_pdf_table_value(value, styles):
    text = str(value)
    if re.search(r"[\u0900-\u097f]", text):
        return sac_pdf_value_paragraph(text, styles)
    return text


load_dotenv(os.path.join(BASE_DIR, ".env"))
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"
# Public demo deployments (e.g. Vercel): seeds sample data and easy logins.
DEMO_MODE = os.getenv("DEMO_MODE", "").strip().lower() == "true" and not IS_PRODUCTION
# Create the admin/teacher logins on a hosted site (only when missing; never resets passwords).
EASY_STAFF_LOGINS = os.getenv("EASY_STAFF_LOGINS", "").strip().lower() == "true" and not IS_PRODUCTION
# Serverless hosts lose local files, so keep uploaded photos/signatures in the database there.
FILES_IN_DATABASE = (
    os.getenv("STORE_UPLOADS_IN_DB", "").strip().lower() == "true" or bool(os.getenv("VERCEL"))
)
SECRET_KEY = os.getenv("SECRET_KEY")
# SAC_DATABASE_URL wins, so a site whose DATABASE_URL is managed by a Vercel integration
# can move to another database without disconnecting the old one (it stays as a backup).
# Vercel's Supabase / Neon integrations add POSTGRES_URL instead of DATABASE_URL.
DATABASE_URL = (
    os.getenv("SAC_DATABASE_URL") or os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or ""
).strip() or None
SUPABASE_TRANSACTION_POOLER_PORT = 6543


def clean_postgres_url(url):
    """Use the psycopg driver and drop query options the driver rejects.

    Supabase adds "supa=base-pooler.x" to its URLs; psycopg refuses unknown options.
    """
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+psycopg://" + url[len(prefix):]
            break
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "supa"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def database_engine_options(url):
    options = {"pool_pre_ping": True}
    try:
        port = urlsplit(url).port
    except ValueError:
        port = None
    if url.startswith("postgresql+psycopg://") and port == SUPABASE_TRANSACTION_POOLER_PORT:
        # A transaction pooler cannot keep prepared statements between requests.
        options["connect_args"] = {"prepare_threshold": None}
    return options


if IS_PRODUCTION and not SECRET_KEY:
    raise RuntimeError("SECRET_KEY must be configured in production.")
if IS_PRODUCTION and len(SECRET_KEY) < 32:
    raise RuntimeError("Production SECRET_KEY must contain at least 32 characters.")
if IS_PRODUCTION and not DATABASE_URL:
    raise RuntimeError("DATABASE_URL must point to a managed database in production.")
if IS_PRODUCTION and not DATABASE_URL.startswith(
    ("postgres://", "postgresql://", "postgresql+psycopg://")
):
    raise RuntimeError("Production DATABASE_URL must use PostgreSQL.")
if IS_PRODUCTION and not os.getenv("UPLOAD_DIR"):
    raise RuntimeError("UPLOAD_DIR must point to persistent storage in production.")

# Store the SQLite database in Windows Local AppData. This avoids OneDrive,
# Desktop-folder and synced-path issues when creating the database folder.
# Serverless hosts (Vercel) only allow writes under /tmp.
APP_DATA_ROOT = "/tmp" if os.getenv("VERCEL") else os.environ.get(
    "LOCALAPPDATA", os.path.expanduser("~")
)
APP_DATA_DIR = os.path.join(APP_DATA_ROOT, "SAC_Management_System")
os.makedirs(APP_DATA_DIR, exist_ok=True)
SAC_UPLOAD_DIR = os.path.abspath(
    os.getenv("UPLOAD_DIR", os.path.join(APP_DATA_DIR, "sac_uploads"))
)
os.makedirs(SAC_UPLOAD_DIR, exist_ok=True)

app = Flask(__name__)

app.config["SECRET_KEY"] = SECRET_KEY or secrets.token_urlsafe(48)
app.config["MAX_CONTENT_LENGTH"] = 40 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Vercel always serves HTTPS, so the login cookie is sent over HTTPS only there too.
app.config["SESSION_COOKIE_SECURE"] = IS_PRODUCTION or bool(os.getenv("VERCEL"))
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=8)
app.config["PREFERRED_URL_SCHEME"] = "https" if IS_PRODUCTION else "http"
app.config["DEBUG"] = False

# Use DATABASE_URL if supplied; otherwise use a local SQLite database.
if DATABASE_URL:
    if DATABASE_URL.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        DATABASE_URL = clean_postgres_url(DATABASE_URL)
else:
    sqlite_path = os.path.join(APP_DATA_DIR, "sac_management.db").replace("\\", "/")
    DATABASE_URL = f"sqlite:///{sqlite_path}"

app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = database_engine_options(DATABASE_URL)

db = SQLAlchemy(app)

# --------------------------------------------------
# College details and subject verticals
# --------------------------------------------------

TRUST_NAME = "Agricultural Development Trust's"
COLLEGE = "Shardabai Pawar Arts, Commerce and Science College"
ADDRESS = "Shardanagar, Malegaon Bk., Baramati, Pune, Maharashtra"
DEFAULT_UNIVERSITY = "Savitribai Phule Pune University"

VERTICALS = {
    "V1": "Major",
    "V2": "Minor",
    "V3": "GE/OE",
    "V4": "SEC/VSC",
    "V5": "IKS/AEC/VEC",
    "V6": "FP/CC/CEP/RP/OJT",
}

SEMESTERS = (
    "Semester I",
    "Semester II",
    "Semester III",
    "Semester IV",
    "Semester V",
    "Semester VI",
    "Semester VII",
    "Semester VIII",
)
SAC_CARD_CREATION_SEMESTERS = SEMESTERS[:6]
# Each year of study has two university semesters. Students see "Semester 1 / 2"
# of their year; the database always stores the actual university semester.
CLASS_SEMESTERS = {0: ("Semester I", "Semester II"), 1: ("Semester III", "Semester IV"),
                   2: ("Semester V", "Semester VI"), 3: ("Semester VII", "Semester VIII")}
YEAR_LABELS = {0: "FY", 1: "SY", 2: "TY", 3: "Fourth Year"}

PREVIOUS_RESULT_OPTIONS = ("Pass", "Fail", "ATKT", "Not Applicable")
# Older cards answered "Previous year result: Pass?" with Yes / No. They are kept as saved.
LEGACY_RESULT_LABELS = {"Yes": "Pass", "No": "Not passed"}
HOSTEL_OPTIONS = ("Up Down", "ADT Hostel", "Private Hostel")
ACTIVITY_OTHER = "Other"
ACTIVITY_NONE = "None / Not Applicable"
ACTIVITY_OPTIONS = ("NSS", "NCC", "Earn & Learn", "College Clubs", ACTIVITY_OTHER, ACTIVITY_NONE)
ACTIVITY_OTHER_PREFIX = "Other: "
SCHOLARSHIP_NOT_APPLICABLE = "Not Applicable"
SCHOLARSHIP_OTHER_PREFIX = "Other: "

CATEGORIES = (
    "Open / General",
    "Scheduled Caste (SC)",
    "Scheduled Tribe (ST)",
    "Vimukta Jati (VJ-A)",
    "Nomadic Tribe (NT-B)",
    "Nomadic Tribe (NT-C)",
    "Nomadic Tribe (NT-D)",
    "Other Backward Class (OBC)",
    "Special Backward Class (SBC)",
    "Socially and Educationally Backward Class (SEBC)",
    "Economically Weaker Section (EWS)",
    "Other",
)

FACULTIES = (
    "Home Science",
    "B.A.",
    "B.Com.",
    "BCA",
    "BCS / B.Sc. Computer Science",
    "B.Sc.",
    "B.Voc.",
)

FACULTY_CLASSES = {
    "Home Science": ("FY Home Science", "SY Home Science", "TY Home Science"),
    "B.A.": ("FYBA", "SYBA", "TYBA"),
    "B.Com.": ("FYBCom", "SYBCom", "TYBCom"),
    "BCA": ("FYBCA", "SYBCA", "TYBCA"),
    "BCS / B.Sc. Computer Science": (
        "FYBCS", "SYBCS", "TYBCS", "Fourth Year BCS",
    ),
    "B.Sc.": ("FYBSc", "SYBSc", "TYBSc"),
    "B.Voc.": ("FYBVoc", "SYBVoc", "TYBVoc"),
}

BSC_SPECIALISATION_NAMES = (
    "Botany", "Zoology", "Physics", "Microbiology", "Mathematics", "Statistics", "Chemistry",
)
BSC_FACULTY = "B.Sc."

MAX_IMAGE_SIZE = 15 * 1024 * 1024
STORED_IMAGE_MAX_SIDE = {"photo": 1200, "signature": 1000}
IMAGE_COLUMNS = {
    "signature": "student_signature",
}
EMAIL_PATTERN = re.compile(
    r"^[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?"
    r"(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+$",
    re.IGNORECASE,
)
STATUS_LABELS = {
    "Draft": "Draft",
    "Submitted": "Pending Approval",
    "Under Verification": "Pending Approval",
    "Approved": "Approved",
    "Rejected": "Rejected",
    "Correction Required": "Correction Required",
    "Teacher Approved": "Approved by Teacher",
}
PENDING_STATUSES = ("Submitted", "Under Verification", "Correction Required", "Teacher Approved")
APPLICATION_FILTERS = {
    "all": (),
    "pending": PENDING_STATUSES,
    "approved": ("Approved",),
    "rejected": ("Rejected",),
    "archived": (),
}
SUBMITTED_SAC_STATUSES = (
    "Submitted", "Under Verification", "Teacher Approved",
    "Approved", "Rejected", "Correction Required",
)
# For a class teacher, "approved" includes cards they approved that await the admin's
# final approval, and "pending" means cards waiting for the teacher's own decision.
TEACHER_STATUS_FILTERS = {
    "submitted": SUBMITTED_SAC_STATUSES,
    "pending": ("Submitted", "Under Verification"),
    "approved": ("Teacher Approved", "Approved"),
    "rejected": ("Rejected",),
    "correction": ("Correction Required",),
    "draft": ("Draft",),
}


def status_filter_values(staff, key):
    if staff is not None and getattr(staff, "role", None) == "teacher" and key in TEACHER_STATUS_FILTERS:
        return TEACHER_STATUS_FILTERS[key]
    return APPLICATION_FILTERS.get(key, ())


STUDENT_DELETION_REASONS = (
    "Dummy / Fake Registration",
    "Duplicate Student Profile",
    "Invalid Student Details",
    "Incorrect PRN",
    "Student Not Belonging to This Class",
    "Other",
)
PROFILE_FIELDS = (
    "name",
    "devanagari_name",
    "mother_name",
    "father_name",
    "faculty",
    "class_name",
    "specialisation",
    "roll_no",
    "mobile",
    "parent_mobile",
    "address",
    "aadhaar_number",
    "prn",
    "eligibility_no",
    "abc_id",
    "date_of_birth",
    "gender",
)
PROFILE_REQUIRED_FIELDS = (
    "name",
    "devanagari_name",
    "mother_name",
    "father_name",
    "faculty",
    "class_name",
    "roll_no",
    "mobile",
    "parent_mobile",
    "address",
)
PROFILE_ERROR_MESSAGES = {
    "name": "कृपया विद्यार्थ्याचे पूर्ण नाव भरा.",
    "devanagari_name": "कृपया विद्यार्थ्याचे पूर्ण नाव मराठीत भरा.",
    "mother_name": "कृपया आईचे नाव भरा.",
    "father_name": "कृपया वडिलांचे नाव भरा.",
    "student_photo": "कृपया विद्यार्थ्याचा फोटो अपलोड करा.",
    "aadhaar_number": "Aadhaar Card Number must contain exactly 12 digits (0-9), with no spaces.",
}
PROFILE_FIELD_LABELS = {
    "name": "Student full name",
    "devanagari_name": "Student full name in Marathi",
    "mother_name": "Mother name",
    "father_name": "Father name",
    "faculty": "Faculty / Stream",
    "class_name": "Class / Academic Year",
    "specialisation": "B.Sc. specialisation",
    "roll_no": "Roll number",
    "mobile": "Student mobile",
    "parent_mobile": "Parent's mobile",
    "address": "Permanent address",
    "student_photo": "Student photo",
    "aadhaar_number": "Aadhaar Card Number",
}
ACADEMIC_FIELDS = (
    "admission_date",
    "category",
    "fees_paid",
    "installment",
    "balance",
    "scholarship_type",
    "scholarship_applied",
    "last_year_dues",
    "previous_college",
    "spascsc_previous",
    "pass_status",
    "atkt",
    "failed_papers",
    "percentage",
    "cgpa_sgpa",
    "sgpa",
    "cgpa",
    "grade",
    "course_name",
    "hostel_type",
    "hostel_name_room",
    "rector_manager",
    "activities",
)
# Saved from separate form controls (dropdown + "Other" text) instead of a plain input.
ACADEMIC_COMPUTED_FIELDS = ("scholarship_type", "activities")
ACADEMIC_REQUIRED_FIELDS = (
    "admission_date",
    "category",
    "fees_paid",
    "balance",
    "scholarship_applied",
    "spascsc_previous",
    "pass_status",
    "atkt",
    "hostel_type",
)
ACADEMIC_MAX_LENGTHS = {
    "admission_date": 30,
    "category": 80,
    "fees_paid": 30,
    "installment": 30,
    "balance": 30,
    "scholarship_type": 150,
    "scholarship_applied": 10,
    "last_year_dues": 100,
    "previous_college": 200,
    "spascsc_previous": 10,
    "pass_status": 30,
    "atkt": 10,
    "failed_papers": 20,
    "percentage": 20,
    "cgpa_sgpa": 30,
    "sgpa": 30,
    "cgpa": 30,
    "grade": 30,
    "course_name": 100,
    "hostel_type": 100,
    "hostel_name_room": 200,
    "rector_manager": 200,
}


# --------------------------------------------------
# Database models
# --------------------------------------------------

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(254), nullable=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="student", nullable=False)
    assigned_faculty = db.Column(db.String(100), nullable=True)
    assigned_class_name = db.Column(db.String(100), nullable=True)
    assigned_specialisation = db.Column(db.String(80), nullable=True)
    assigned_academic_year = db.Column(db.String(20), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=True)
    # Brute-force protection: wrong passwords in a row and the lock end time.
    failed_login_count = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime(timezone=True), nullable=True)

    student = db.relationship(
        "Student",
        backref="user",
        foreign_keys="Student.user_id",
        uselist=False,
        cascade="all, delete-orphan"
    )


USER_EMAIL_INDEX = Index("uq_user_email", User.email, unique=True)


class Student(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        unique=True,
        nullable=False
    )

    name = db.Column(db.String(150), default="")
    devanagari_name = db.Column(db.String(150), default="")
    mother_name = db.Column(db.String(150), default="")
    father_name = db.Column(db.String(150), default="")
    guardian_name = db.Column(db.String(150), default="")
    faculty = db.Column(db.String(100), default="Science")
    class_name = db.Column(db.String(100), default="")
    specialisation = db.Column(db.String(80), nullable=True)
    roll_no = db.Column(db.String(30), default="")
    mobile = db.Column(db.String(20), default="")
    parent_mobile = db.Column(db.String(20), default="")
    address = db.Column(db.Text, default="")
    aadhaar_number = db.Column(db.String(12), nullable=True)
    prn = db.Column(db.String(60), default="")
    eligibility_no = db.Column(db.String(60), default="")
    abc_id = db.Column(db.String(60), default="")
    date_of_birth = db.Column(db.String(30), default="")
    gender = db.Column(db.String(20), default="")
    photo_filename = db.Column(db.String(255), nullable=True)
    # Semester of the student's latest SAC card (actual university semester, e.g. "Semester III").
    current_semester = db.Column(db.String(30), nullable=True)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    deleted_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    deletion_reason = db.Column(db.String(100), nullable=True)
    deletion_note = db.Column(db.Text, nullable=True)

    sac_records = db.relationship(
        "SACRecord",
        backref="student",
        cascade="all, delete-orphan"
    )

    deleted_by = db.relationship("User", foreign_keys=[deleted_by_id])


class StudentDeletionLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, nullable=False, index=True)
    student_name = db.Column(db.String(150), nullable=False)
    student_email = db.Column(db.String(254), nullable=True)
    student_prn = db.Column(db.String(60), nullable=True)
    faculty = db.Column(db.String(100), nullable=False)
    class_name = db.Column(db.String(100), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    teacher_username = db.Column(db.String(80), nullable=False)
    deletion_reason = db.Column(db.String(100), nullable=False)
    deletion_note = db.Column(db.Text, nullable=True)
    deleted_at = db.Column(db.DateTime(timezone=True), nullable=False)
    sac_record_count = db.Column(db.Integer, nullable=False, default=0)
    sac_card_statuses = db.Column(db.Text, nullable=False, default="")
    had_photo = db.Column(db.Boolean, nullable=False, default=False)
    had_signature = db.Column(db.Boolean, nullable=False, default=False)
    related_subject_count = db.Column(db.Integer, nullable=False, default=0)


class SACRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(
        db.Integer,
        db.ForeignKey("student.id"),
        nullable=False
    )

    academic_year = db.Column(db.String(20), default="2026-27")
    semester = db.Column(db.String(30), default="Semester I")
    admission_date = db.Column(db.String(30), default="")
    category = db.Column(db.String(80), default="")
    fees_paid = db.Column(db.String(30), default="")
    installment = db.Column(db.String(30), default="")
    balance = db.Column(db.String(30), default="")
    scholarship_type = db.Column(db.String(150), default="")
    scholarship_applied = db.Column(db.String(10), default="No")
    last_year_dues = db.Column(db.String(100), default="")
    previous_college = db.Column(db.String(200), default="")
    spascsc_previous = db.Column(db.String(10), default="No")
    # "Previous Semester Result": Pass / Fail / ATKT / Not Applicable (older cards: Yes / No).
    pass_status = db.Column(db.String(30), default="")
    atkt = db.Column(db.String(10), default="No")
    failed_papers = db.Column(db.String(20), default="")
    percentage = db.Column(db.String(20), default="")
    cgpa_sgpa = db.Column(db.String(30), default="")
    sgpa = db.Column(db.String(30), default="")
    cgpa = db.Column(db.String(30), default="")
    grade = db.Column(db.String(30), default="")
    # No longer collected on the form; kept so older cards' data is preserved.
    division = db.Column(db.String(30), default="")
    course_name = db.Column(db.String(100), default="")
    hostel_type = db.Column(db.String(100), default="")
    hostel_name_room = db.Column(db.String(200), default="")
    rector_manager = db.Column(db.String(200), default="")
    activities = db.Column(db.Text, default="")
    status = db.Column(db.String(30), default="Draft")
    remarks = db.Column(db.Text, default="")
    student_photo = db.Column(db.String(255), nullable=True)
    student_signature = db.Column(db.String(255), nullable=True)
    teacher_approved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    teacher_approved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    approved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    approved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    rejected_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    rejected_at = db.Column(db.DateTime(timezone=True), nullable=True)
    submitted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    is_archived = db.Column(db.Boolean, nullable=False, default=False)
    archived_at = db.Column(db.DateTime(timezone=True), nullable=True)
    archived_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Faculty and class the card was created for (a snapshot; the profile may change later).
    faculty = db.Column(db.String(100), nullable=True)
    class_name = db.Column(db.String(100), nullable=True)
    specialisation = db.Column(db.String(80), nullable=True)
    # Selected MahaDBT scheme; scholarship_type keeps the scheme name as it was when saved.
    scholarship_scheme_id = db.Column(db.Integer, db.ForeignKey("scholarship_scheme.id"), nullable=True)
    scholarship_department = db.Column(db.String(150), nullable=True)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    rejection_reason = db.Column(db.Text, nullable=True)

    approved_by = db.relationship("User", foreign_keys=[approved_by_id])
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_id])
    archived_by = db.relationship("User", foreign_keys=[archived_by_id])
    teacher_approved_by = db.relationship("User", foreign_keys=[teacher_approved_by_id])
    rejected_by = db.relationship("User", foreign_keys=[rejected_by_id])
    subjects = db.relationship(
        "StudentSubject",
        backref="sac",
        cascade="all, delete-orphan"
    )


def ensure_sac_record_identity_index():
    with db.engine.connect() as connection:
        duplicate_exists = connection.execute(text(
            "SELECT 1 FROM sac_record "
            "WHERE academic_year IS NOT NULL AND semester IS NOT NULL "
            "GROUP BY student_id, academic_year, semester "
            "HAVING COUNT(*) > 1 LIMIT 1"
        )).first() is not None

    if duplicate_exists:
        app.logger.error(
            "Skipped the SAC student/year/semester unique index because "
            "existing duplicate records must be preserved."
        )
        return

    index = Index(
        "uq_sac_student_academic_year_semester",
        SACRecord.student_id,
        SACRecord.academic_year,
        SACRecord.semester,
        unique=True,
    )
    try:
        index.create(bind=db.engine, checkfirst=True)
    except IntegrityError:
        app.logger.exception(
            "Could not create the SAC student/year/semester unique index."
        )


class Subject(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    vertical = db.Column(db.String(150), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    code = db.Column(db.String(60), default="")
    basket_title = db.Column(db.String(150), default="")
    course_code = db.Column(db.String(60), default="")
    credits = db.Column(db.String(20), default="")


class ClassSubject(db.Model):
    """A subject a class teacher (or admin) set for one faculty, class and semester.

    Students of that class get these subjects automatically on their SAC card.
    The card stores its own copy, so later edits never change submitted cards.
    """
    id = db.Column(db.Integer, primary_key=True)
    faculty = db.Column(db.String(100), nullable=False)
    class_name = db.Column(db.String(100), nullable=False)
    semester = db.Column(db.String(30), nullable=False)
    subject_name = db.Column(db.String(200), nullable=False)
    course_code = db.Column(db.String(60), nullable=False, default="")
    credits = db.Column(db.String(20), nullable=False, default="")
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=True)

    created_by = db.relationship("User", foreign_keys=[created_by_id])

    __table_args__ = (
        db.UniqueConstraint(
            "faculty", "class_name", "semester", "subject_name",
            name="uq_class_subject_name",
        ),
        db.Index("ix_class_subject_class", "faculty", "class_name", "semester"),
    )


class ScholarshipScheme(db.Model):
    """MahaDBT scholarship catalogue shown as a category-wise dropdown."""
    id = db.Column(db.Integer, primary_key=True)
    scheme_name = db.Column(db.String(150), nullable=False)
    department = db.Column(db.String(150), nullable=False, default="")
    # Comma-separated category keys (OPEN, EWS, SC, ST, VJNT, OBC, SBC, SEBC, OTHER) or ALL.
    eligible_categories = db.Column(db.Text, nullable=False, default="ALL")
    description = db.Column(db.Text, nullable=False, default="")
    # Blank means every academic year; otherwise e.g. "2026-27".
    academic_year = db.Column(db.String(20), nullable=False, default="")
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        db.UniqueConstraint("scheme_name", "department", name="uq_scholarship_scheme_name"),
    )


class StoredFile(db.Model):
    """Uploaded image kept in the database (used on serverless hosting)."""
    filename = db.Column(db.String(255), primary_key=True)
    content = db.Column(db.LargeBinary, nullable=False)
    mimetype = db.Column(db.String(50), nullable=False, default="image/jpeg")
    created_at = db.Column(db.DateTime(timezone=True), nullable=True)


class SyllabusPattern(db.Model):
    """One officially published SPPU syllabus version, e.g. "NEP 2024 Pattern"."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    # First admission year (e.g. 2024 for 2024-25) whose batch follows this pattern.
    effective_from = db.Column(db.Integer, nullable=False)
    source_note = db.Column(db.Text, default="")
    status = db.Column(db.String(20), nullable=False, default="Draft")  # Draft / Published
    created_at = db.Column(db.DateTime(timezone=True), nullable=True)
    published_at = db.Column(db.DateTime(timezone=True), nullable=True)
    published_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    university_name = db.Column(db.String(150), nullable=True, default=DEFAULT_UNIVERSITY)
    # Last admission year that follows this pattern (blank: still in force). Older
    # patterns stay stored, so batches admitted under them keep their own syllabus.
    effective_to = db.Column(db.Integer, nullable=True)

    subjects = db.relationship(
        "SyllabusSubject", backref="pattern", cascade="all, delete-orphan",
        order_by="SyllabusSubject.sort_order",
    )
    elective_groups = db.relationship(
        "ElectiveGroupRule", backref="pattern", cascade="all, delete-orphan",
    )


class SyllabusSubject(db.Model):
    """A subject in a syllabus pattern for one faculty, class and semester."""
    id = db.Column(db.Integer, primary_key=True)
    pattern_id = db.Column(db.Integer, db.ForeignKey("syllabus_pattern.id"), nullable=False, index=True)
    faculty = db.Column(db.String(100), nullable=False)
    class_name = db.Column(db.String(100), nullable=False)
    semester = db.Column(db.String(30), nullable=False)
    specialisation = db.Column(db.String(80), nullable=True)
    identity_key = db.Column(db.String(160), nullable=False, default="")
    category = db.Column(db.String(60), default="")
    name = db.Column(db.String(200), nullable=False)
    course_code = db.Column(db.String(60), default="")
    credits = db.Column(db.String(20), default="")
    subject_type = db.Column(db.String(20), nullable=False, default="Compulsory")  # Compulsory / Optional
    elective_group = db.Column(db.String(60), nullable=True)
    # Subjects of one elective group sharing an option label are chosen together
    # (e.g. Minor "Mathematics" = theory + practical paper).
    option_label = db.Column(db.String(100), nullable=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_verified = db.Column(db.Boolean, nullable=False, default=False)
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    verified_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)


class ElectiveGroupRule(db.Model):
    """How many optional subjects a student must pick from one elective group."""
    id = db.Column(db.Integer, primary_key=True)
    pattern_id = db.Column(db.Integer, db.ForeignKey("syllabus_pattern.id"), nullable=False, index=True)
    faculty = db.Column(db.String(100), nullable=False)
    class_name = db.Column(db.String(100), nullable=False)
    semester = db.Column(db.String(30), nullable=False)
    specialisation = db.Column(db.String(80), nullable=True)
    group_key = db.Column(db.String(60), nullable=False)
    title = db.Column(db.String(150), default="")
    choose_count = db.Column(db.Integer, nullable=False, default=1)


class BScSpecialisation(db.Model):
    """College-approved B.Sc. specialisations; syllabus availability is separate."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False, unique=True)
    is_enabled = db.Column(db.Boolean, nullable=False, default=False)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=True)


class SyllabusPublication(db.Model):
    """B.Sc. publication is limited to one specialisation and semester."""
    id = db.Column(db.Integer, primary_key=True)
    pattern_id = db.Column(db.Integer, db.ForeignKey("syllabus_pattern.id"), nullable=False)
    faculty = db.Column(db.String(100), nullable=False)
    specialisation = db.Column(db.String(80), nullable=False)
    class_name = db.Column(db.String(100), nullable=False)
    semester = db.Column(db.String(30), nullable=False)
    is_published = db.Column(db.Boolean, nullable=False, default=False)
    published_at = db.Column(db.DateTime(timezone=True), nullable=True)
    __table_args__ = (db.UniqueConstraint("pattern_id", "faculty", "specialisation", "class_name", "semester", name="uq_syllabus_publication_scope"),)


class SyllabusImportLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    pattern_id = db.Column(db.Integer, db.ForeignKey("syllabus_pattern.id"), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    faculty = db.Column(db.String(100), nullable=True)
    specialisation = db.Column(db.String(80), nullable=True)
    added = db.Column(db.Integer, nullable=False, default=0)
    updated = db.Column(db.Integer, nullable=False, default=0)
    skipped = db.Column(db.Integer, nullable=False, default=0)
    details = db.Column(db.Text, nullable=False, default="")
    imported_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))


class SubjectCorrectionRequest(db.Model):
    """A class teacher's request to correct an official university subject.

    Teachers may not edit official course codes or credits themselves; the admin
    reviews the request and, if right, corrects the catalogue entry.
    """
    id = db.Column(db.Integer, primary_key=True)
    syllabus_subject_id = db.Column(db.Integer, db.ForeignKey("syllabus_subject.id", ondelete="SET NULL"), nullable=True)
    # Snapshot of the entry as the teacher saw it (kept even if the entry changes later).
    faculty = db.Column(db.String(100), nullable=False)
    class_name = db.Column(db.String(100), nullable=False)
    semester = db.Column(db.String(30), nullable=False)
    subject_name = db.Column(db.String(200), nullable=False)
    course_code = db.Column(db.String(60), default="")
    credits = db.Column(db.String(20), default="")
    suggested_name = db.Column(db.String(200), default="")
    suggested_code = db.Column(db.String(60), default="")
    suggested_credits = db.Column(db.String(20), default="")
    reason = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Pending")  # Pending / Resolved / Dismissed
    requested_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    admin_note = db.Column(db.Text, default="")

    syllabus_subject = db.relationship("SyllabusSubject")
    requested_by = db.relationship("User", foreign_keys=[requested_by_id])
    resolved_by = db.relationship("User", foreign_keys=[resolved_by_id])


class AuditLog(db.Model):
    """Who changed the subject catalogue, scholarships or staff accounts, and when."""
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    actor_username = db.Column(db.String(80), nullable=False, default="")
    actor_role = db.Column(db.String(20), nullable=False, default="")
    action = db.Column(db.String(40), nullable=False)
    entity_type = db.Column(db.String(40), nullable=False)
    entity_id = db.Column(db.Integer, nullable=True)
    summary = db.Column(db.String(500), nullable=False, default="")
    details = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)


class PasswordResetRequest(db.Model):
    """A student's request for a teacher/admin to reset a forgotten password."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="Pending")  # Pending / Resolved / Dismissed
    student_note = db.Column(db.String(300), default="")
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    resolved_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)

    user = db.relationship("User", foreign_keys=[user_id])
    resolved_by = db.relationship("User", foreign_keys=[resolved_by_id])


class PasswordResetOTP(db.Model):
    """One-time password for a student's forgotten-password reset."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    otp_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    consumed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    user = db.relationship("User")


class StudentSubject(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sac_id = db.Column(
        db.Integer,
        db.ForeignKey("sac_record.id"),
        nullable=False
    )
    vertical = db.Column(db.String(150), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    code = db.Column(db.String(60), default="")
    basket_title = db.Column(db.String(150), default="")
    course_code = db.Column(db.String(60), default="")
    credits = db.Column(db.String(20), default="")
    marks_obtained = db.Column(db.String(20), default="")
    maximum_marks = db.Column(db.String(20), default="")
    catalog_subject_id = db.Column(db.Integer, nullable=True)
    class_subject_id = db.Column(db.Integer, nullable=True)
    subject_type = db.Column(db.String(20), default="")
    grade = db.Column(db.String(30), default="")
    result = db.Column(db.String(30), default="")


def profile_form_values(student):
    return {
        field: getattr(student, field, "") or ""
        for field in PROFILE_FIELDS
    }


def enabled_bsc_specialisations():
    return [row.name for row in BScSpecialisation.query.filter_by(is_enabled=True).order_by(BScSpecialisation.name).all()]


def canonical_bsc_specialisation(name, *, enabled_only=False):
    name = (name or "").strip()
    if not name:
        return None
    row = BScSpecialisation.query.filter(db.func.lower(BScSpecialisation.name) == name.lower()).first()
    if not row or (enabled_only and not row.is_enabled):
        return None
    return row.name


def valid_bsc_specialisation(name, *, enabled_only=False):
    return canonical_bsc_specialisation(name, enabled_only=enabled_only) is not None


def record_specialisation(record):
    """Specialisation snapshot for B.Sc. cards (falls back to profile if unset)."""
    if not record:
        return None
    faculty, _class_name = record_class(record)
    if faculty != BSC_FACULTY:
        return None
    spec = (record.specialisation or "").strip()
    if not spec and record.student and record.student.faculty == BSC_FACULTY:
        spec = (record.student.specialisation or "").strip()
    return canonical_bsc_specialisation(spec) or (spec or None)


def syllabus_identity(values):
    """Stable identity; option and group preserve legitimate same-code choices."""
    code = re.sub(r"[^a-z0-9]", "", (values.get("course_code") or "").lower())
    group = re.sub(r"\s+", " ", (values.get("elective_group") or "").strip().lower())
    option = re.sub(r"\s+", " ", (values.get("option_label") or "").strip().lower())
    fallback = re.sub(r"\s+", " ", (values.get("name") or "").strip().lower()) if not code else ""
    return hashlib.sha256("|".join((code, group, option, fallback)).encode("utf-8")).hexdigest()


@app.template_filter("mask_aadhaar")
def mask_aadhaar_number(value):
    value = str(value or "")
    if not value:
        return "—"
    if re.fullmatch(r"[0-9]{12}", value) is None:
        return "Unavailable"
    return f"XXXX XXXX {value[-4:]}"


def validate_profile_values(values, photo_available, require_photo=False, student=None):
    errors = {}
    for field in PROFILE_REQUIRED_FIELDS:
        value = (values.get(field) or "").strip()
        if not value:
            errors[field] = PROFILE_ERROR_MESSAGES.get(
                field, "कृपया सर्व आवश्यक माहिती भरा."
            )

    max_lengths = {
        "name": 150,
        "devanagari_name": 150,
        "mother_name": 150,
        "father_name": 150,
        "faculty": 100,
        "class_name": 100,
        "specialisation": 80,
        "roll_no": 30,
        "mobile": 20,
        "parent_mobile": 20,
        "prn": 60,
        "eligibility_no": 60,
        "abc_id": 60,
        "date_of_birth": 30,
        "gender": 20,
    }
    for field, max_length in max_lengths.items():
        if len((values.get(field) or "").strip()) > max_length:
            errors[field] = f"Please use no more than {max_length} characters."

    faculty = (values.get("faculty") or "").strip()
    if faculty not in FACULTIES:
        errors["faculty"] = "Please select a valid faculty."
    class_name = (values.get("class_name") or "").strip()
    if faculty and class_name not in FACULTY_CLASSES.get(faculty, ()):
        errors["class_name"] = "Please select a class valid for the chosen faculty."
    specialisation = (values.get("specialisation") or "").strip()
    if faculty == BSC_FACULTY:
        if specialisation and not valid_bsc_specialisation(specialisation, enabled_only=True):
            if not student or student.specialisation != specialisation:
                errors["specialisation"] = "Choose a college-approved B.Sc. specialisation."
        elif not specialisation and enabled_bsc_specialisations():
            errors["specialisation"] = "Choose your B.Sc. specialisation."
    elif specialisation:
        errors["specialisation"] = "Specialisation applies only to B.Sc. students."
    gender = (values.get("gender") or "").strip()
    if gender and gender not in {"Female", "Male", "Other"}:
        errors["gender"] = "Please select a valid gender."

    aadhaar_number = values.get("aadhaar_number") or ""
    if aadhaar_number and re.fullmatch(r"[0-9]{12}", aadhaar_number) is None:
        errors["aadhaar_number"] = PROFILE_ERROR_MESSAGES["aadhaar_number"]

    prn = (values.get("prn") or "").strip()
    if prn:
        prn_query = Student.query.filter(
            db.func.lower(Student.prn) == prn.lower()
        )
        if student:
            prn_query = prn_query.filter(Student.id != student.id)
        existing = prn_query.first()
        if existing:
            errors["prn"] = "This PRN is already registered."

    if require_photo and not photo_available:
        errors["student_photo"] = PROFILE_ERROR_MESSAGES["student_photo"]
    return errors


def academic_form_values(record):
    return {
        field: getattr(record, field, "") or ""
        for field in ACADEMIC_FIELDS
    }


def record_academic_errors(record):
    """Completion check for a saved card (older Yes / No result answers stay valid)."""
    return validate_academic_values(
        academic_form_values(record), record.category, record.pass_status
    )


# --------------------------------------------------
# Semesters, activities, hostel and scholarship helpers
# --------------------------------------------------

def class_semesters(class_name):
    """The two university semesters of a class's year of study (FY -> I, II)."""
    return CLASS_SEMESTERS.get(class_year_index(class_name), ())


def semester_position(semester):
    """1 or 2: the place of a university semester within its year of study."""
    if semester in SEMESTERS:
        return SEMESTERS.index(semester) % 2 + 1
    return None


@app.template_filter("sem_label")
def semester_label(semester):
    """'Semester III' -> 'Semester 1 (Sem III)'; unknown values are shown unchanged."""
    position = semester_position(semester)
    if not position:
        return semester or ""
    return f"Semester {position} (Sem {semester.split()[-1]})"


@app.template_filter("class_sems")
def class_semesters_filter(class_name):
    return class_semesters(class_name)


def class_semester_map():
    """Class name -> [[value, label], ...] used by the semester dropdowns."""
    return {
        class_name: [[semester, semester_label(semester)] for semester in class_semesters(class_name)]
        for class_names in FACULTY_CLASSES.values()
        for class_name in class_names
    }


@app.template_filter("previous_result")
def previous_result_label(value):
    value = (value or "").strip()
    return LEGACY_RESULT_LABELS.get(value, value)


def parse_activities(stored):
    """Split a saved activities value into (selected options, other text)."""
    stored = (stored or "").strip()
    if not stored:
        return [], ""
    selected, other_parts = [], []
    other_index = stored.find(ACTIVITY_OTHER_PREFIX)
    head = stored[:other_index] if other_index >= 0 else stored
    other_text = stored[other_index + len(ACTIVITY_OTHER_PREFIX):].strip() if other_index >= 0 else ""
    for part in (item.strip() for item in head.split(",")):
        if not part:
            continue
        if part in ACTIVITY_OPTIONS and part != ACTIVITY_OTHER:
            selected.append(part)
        else:
            other_parts.append(part)  # free text typed on older cards
    if other_parts:
        other_text = ", ".join(other_parts + ([other_text] if other_text else []))
    if other_text:
        selected.append(ACTIVITY_OTHER)
    return selected, other_text


def build_activities(selected, other_text):
    """Return (stored value, error) for the NSS / NCC / Earn & Learn / Clubs choices."""
    chosen = [option for option in ACTIVITY_OPTIONS if option in set(selected)]
    other_text = re.sub(r"\s+", " ", other_text or "").strip()
    if ACTIVITY_NONE in chosen and len(chosen) > 1:
        return "", "None / Not Applicable cannot be combined with other activities."
    if ACTIVITY_OTHER in chosen:
        if not other_text:
            return "", "Enter the other activity name."
        if len(other_text) > 200:
            return "", "Please use no more than 200 characters for the other activity."
    parts = [option for option in chosen if option != ACTIVITY_OTHER]
    if ACTIVITY_OTHER in chosen:
        parts.append(f"{ACTIVITY_OTHER_PREFIX}{other_text}")
    return ", ".join(parts), None


SCHEME_CATEGORY_KEYS = ("OPEN", "EWS", "SC", "ST", "VJNT", "OBC", "SBC", "SEBC", "OTHER")
SCHEME_CATEGORY_LABELS = {
    "ALL": "All categories", "OPEN": "Open / General", "EWS": "EWS", "SC": "SC", "ST": "ST",
    "VJNT": "VJ / NT", "OBC": "OBC", "SBC": "SBC", "SEBC": "SEBC", "OTHER": "Other",
}
CATEGORY_SCHEME_KEY = {
    "Open / General": "OPEN",
    "Economically Weaker Section (EWS)": "EWS",
    "Scheduled Caste (SC)": "SC",
    "Scheduled Tribe (ST)": "ST",
    "Vimukta Jati (VJ-A)": "VJNT",
    "Nomadic Tribe (NT-B)": "VJNT",
    "Nomadic Tribe (NT-C)": "VJNT",
    "Nomadic Tribe (NT-D)": "VJNT",
    "Other Backward Class (OBC)": "OBC",
    "Special Backward Class (SBC)": "SBC",
    "Socially and Educationally Backward Class (SEBC)": "SEBC",
    "Other": "OTHER",
}
SCHOLARSHIP_ELIGIBILITY_NOTE = (
    "Schemes are listed by category only as a guide. Final eligibility (caste, family income, "
    "course, gender, disability and other scheme rules) is decided by MahaDBT as per its "
    "official rules: https://mahadbt.maharashtra.gov.in/"
)


def scheme_category_keys(scheme):
    return {
        key.strip().upper()
        for key in (scheme.eligible_categories or "").split(",")
        if key.strip()
    }


def scheme_available_for(scheme, category, academic_year=None):
    """Category-wise filter used by the dropdown (MahaDBT checks full eligibility)."""
    if not scheme.is_active:
        return False
    if scheme.academic_year and academic_year and scheme.academic_year != academic_year:
        return False
    keys = scheme_category_keys(scheme)
    if "ALL" in keys:
        return True
    return CATEGORY_SCHEME_KEY.get(category) in keys


def scholarship_form_state(record):
    """(dropdown value, other text) for a saved card."""
    if record.scholarship_scheme_id:
        return str(record.scholarship_scheme_id), ""
    saved = (record.scholarship_type or "").strip()
    if not saved:
        return ("na" if record.scholarship_applied == "No" else ""), ""
    if saved == SCHOLARSHIP_NOT_APPLICABLE:
        return "na", ""
    if saved.startswith(SCHOLARSHIP_OTHER_PREFIX):
        return "other", saved[len(SCHOLARSHIP_OTHER_PREFIX):]
    return "legacy", ""


def parse_scholarship_choice(form, values, record):
    """Resolve the scholarship dropdown into stored values. Returns (stored, error)."""
    choice = (form.get("scholarship_scheme") or "").strip()
    other_text = re.sub(r"\s+", " ", form.get("scholarship_other") or "").strip()
    stored = {"scholarship_scheme_id": None, "scholarship_department": None, "scholarship_type": ""}
    if values.get("scholarship_applied") == "No":
        stored["scholarship_type"] = SCHOLARSHIP_NOT_APPLICABLE
        return stored, None
    if choice in {"", "na"}:
        stored["scholarship_type"] = SCHOLARSHIP_NOT_APPLICABLE if choice == "na" else ""
        return stored, None  # "applied = Yes" without a scheme is reported by validation
    if choice == "other":
        if not other_text:
            return stored, "Enter the scholarship name when you choose Other."
        if len(other_text) > 120:
            return stored, "Please use no more than 120 characters for the scholarship name."
        stored["scholarship_type"] = f"{SCHOLARSHIP_OTHER_PREFIX}{other_text}"
        return stored, None
    if choice == "legacy":
        saved = (record.scholarship_type or "").strip()
        if record.scholarship_scheme_id or not saved:
            return stored, "Choose a scholarship from the list."
        stored["scholarship_type"] = saved
        return stored, None
    scheme = db.session.get(ScholarshipScheme, int(choice)) if choice.isdigit() else None
    if not scheme:
        return stored, "Choose a scholarship from the list."
    keeps_saved_scheme = scheme.id == record.scholarship_scheme_id and scheme.is_active
    if not keeps_saved_scheme and not scheme_available_for(
        scheme, values.get("category"), record.academic_year
    ):
        return stored, "This scholarship is not listed for the selected category."
    stored.update(
        scholarship_scheme_id=scheme.id,
        scholarship_department=scheme.department,
        scholarship_type=scheme.scheme_name,
    )
    return stored, None


def scholarship_dropdown_groups(academic_year=None):
    """Active schemes grouped by department for the dropdown, in catalogue order."""
    groups = {}
    for scheme in ScholarshipScheme.query.filter_by(is_active=True).order_by(
        ScholarshipScheme.sort_order, ScholarshipScheme.id
    ):
        if scheme.academic_year and academic_year and scheme.academic_year != academic_year:
            continue
        groups.setdefault(scheme.department or "Other schemes", []).append(scheme)
    return list(groups.items())


def parse_academic_form(form, record):
    """Read the Academic & SAC form. Returns (values to store, extra stored values, errors)."""
    values = {
        field: (form.get(field) or "").strip()
        for field in ACADEMIC_FIELDS
        if field not in ACADEMIC_COMPUTED_FIELDS
    }
    values["conversion_type"] = (form.get("conversion_type") or "").strip()
    errors = {}
    scholarship, scholarship_error = parse_scholarship_choice(form, values, record)
    values["scholarship_type"] = scholarship["scholarship_type"]
    activities, activities_error = build_activities(
        form.getlist("activities"), form.get("activities_other")
    )
    values["activities"] = activities
    errors.update(validate_academic_values(values, record.category, record.pass_status))
    if scholarship_error:
        errors["scholarship_scheme"] = scholarship_error
    if activities_error:
        errors["activities"] = activities_error
    extra = {
        "scholarship_scheme_id": scholarship["scholarship_scheme_id"],
        "scholarship_department": scholarship["scholarship_department"],
    }
    return values, extra, errors


def sppu_grade_to_percentage(value):
    """Convert SPPU CGPA/SGPA using: percentage = (grade - 0.75) x 10."""
    grade = float(value)
    if not math.isfinite(grade) or grade < 4 or grade > 10:
        raise ValueError("CGPA / SGPA must be between 4.00 and 10.00.")
    return round(max(0.0, min(100.0, (grade - 0.75) * 10)), 2)


def validate_academic_values(values, current_category=None, current_pass_status=None):
    errors = {}
    for field, max_length in ACADEMIC_MAX_LENGTHS.items():
        if len((values.get(field) or "").strip()) > max_length:
            errors[field] = f"Please use no more than {max_length} characters."

    for field in ACADEMIC_REQUIRED_FIELDS:
        if not (values.get(field) or "").strip():
            errors[field] = "कृपया सर्व आवश्यक माहिती भरा."

    category = (values.get("category") or "").strip()
    if category and category not in CATEGORIES and category != current_category:
        errors["category"] = "कृपया योग्य प्रवर्ग निवडा."

    for field in (
        "scholarship_applied",
        "spascsc_previous",
        "atkt",
    ):
        value = (values.get(field) or "").strip()
        if value and value not in {"Yes", "No"}:
            errors[field] = "कृपया योग्य माहिती निवडा."

    pass_status = (values.get("pass_status") or "").strip()
    if pass_status and pass_status not in PREVIOUS_RESULT_OPTIONS and not (
        pass_status in LEGACY_RESULT_LABELS and pass_status == current_pass_status
    ):
        errors["pass_status"] = "Choose the previous semester result: Pass, Fail, ATKT or Not Applicable."

    hostel_type = (values.get("hostel_type") or "").strip()
    if hostel_type and hostel_type not in HOSTEL_OPTIONS:
        errors["hostel_type"] = "Choose Up Down, ADT Hostel or Private Hostel."

    if values.get("scholarship_applied") == "Yes" and (
        values.get("scholarship_type") or ""
    ).strip() in {"", SCHOLARSHIP_NOT_APPLICABLE}:
        errors["scholarship_scheme"] = "Choose the scholarship scheme you applied for."
    if values.get("atkt") == "Yes" and not (values.get("failed_papers") or "").strip():
        errors["failed_papers"] = "Enter the number of failed papers."
    conversion_type = (values.get("conversion_type") or "").strip().lower()
    if conversion_type and conversion_type not in {"sgpa", "cgpa"}:
        errors["conversion_type"] = "Select SGPA or CGPA."
    elif conversion_type:
        grade_value = (values.get(conversion_type) or "").strip()
        if not grade_value:
            errors[conversion_type] = (
                f"Enter a valid {conversion_type.upper()} between 4.00 and 10.00."
            )
        else:
            try:
                converted = sppu_grade_to_percentage(grade_value)
                values["percentage"] = f"{converted:.2f}"
                values["cgpa_sgpa"] = grade_value
            except (TypeError, ValueError):
                errors[conversion_type] = (
                    f"Enter a valid {conversion_type.upper()} between 4.00 and 10.00."
                )
    else:
        if not (values.get("percentage") or "").strip() and not (
            values.get("cgpa_sgpa") or ""
        ).strip():
            errors["percentage"] = "Enter either percentage or CGPA / SGPA."
        cgpa_sgpa = (values.get("cgpa_sgpa") or "").strip()
        if cgpa_sgpa:
            try:
                converted = sppu_grade_to_percentage(cgpa_sgpa)
                values["percentage"] = f"{converted:.2f}"
            except (TypeError, ValueError):
                errors["cgpa_sgpa"] = (
                    "Enter a valid CGPA / SGPA between 4.00 and 10.00."
                )
    return errors


def student_photo_filename(student):
    if not student:
        return None
    filenames = [student.photo_filename]
    filenames.extend(
        record.student_photo for record in reversed(list(student.sac_records))
    )
    for filename in filenames:
        if stored_file_exists(filename):
            return filename
    return None


def student_has_photo(student):
    return bool(student_photo_filename(student))


def format_status_datetime(value):
    return value.strftime("%d %b %Y, %H:%M") if value else ""


def current_academic_year():
    now = datetime.now()
    start_year = now.year if now.month >= 6 else now.year - 1
    return f"{start_year}-{(start_year + 1) % 100:02d}"


def existing_sac_card(student_id, academic_year, semester):
    return SACRecord.query.filter_by(
        student_id=student_id,
        academic_year=academic_year,
        semester=semester,
    ).first()


# --------------------------------------------------
# Login and common helpers
# --------------------------------------------------

def current_user():
    user_id = session.get("user_id")
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if user and (
        not user.is_active
        or (
            user.role == "student"
            and user.student
            and user.student.is_deleted
        )
    ):
        session.clear()
        return None
    return user


@app.context_processor
def common_context():
    return {
        "trust_name": TRUST_NAME,
        "college_name": COLLEGE,
        "college_address": ADDRESS,
        "verticals": VERTICALS,
        "categories": CATEGORIES,
        "status_labels": STATUS_LABELS,
        "faculties": FACULTIES,
        "faculty_classes": FACULTY_CLASSES,
        "deletion_reasons": STUDENT_DELETION_REASONS,
        "logged_user": current_user(),
        "current_year": datetime.now().year,
        "today": datetime.now(),
        "demo_mode": DEMO_MODE,
        "pending_password_requests": pending_password_request_count(),
        "csrf_field": csrf_field,
        "csrf_token": csrf_token,
    }


def pending_password_request_count():
    staff = current_user()
    if not staff or staff.role not in {"teacher", "admin"}:
        return 0
    try:
        return staff_reset_scope_query(staff).filter(PasswordResetRequest.status == "Pending").count()
    except SQLAlchemyError:
        db.session.rollback()
        return 0


def is_teacher(user):
    return bool(user and user.role in {"teacher", "admin"})


def can_access_record(user, record):
    return bool(
        user
        and record
        and (
            (is_teacher(user) and staff_can_access_student(user, record.student))
            or (
                user.role == "student"
                and user.student
                and not user.student.is_deleted
                and record.student_id == user.student.id
            )
        )
    )


# --------------------------------------------------
# SPPU syllabus: applicable pattern and subject lists
# --------------------------------------------------

SYLLABUS_CATEGORIES = (
    "Major", "Major Practical", "Major Elective", "Minor", "Open Elective (OE)",
    "Generic Elective (GE)", "Vocational Skill (VSC)", "Skill Enhancement (SEC)",
    "Ability Enhancement (AEC)", "Value Education (VEC)", "Indian Knowledge System (IKS)",
    "Co-curricular (CC)", "Field Project (FP)", "On Job Training (OJT)",
    "Community Engagement (CEP)", "Research Project (RP)", "Core", "Discipline Specific Elective (DSE)",
    "Other",
)
SUBJECT_TYPES = ("Compulsory", "Optional")
ROMAN_SEMESTERS = {str(index + 1): name.split()[-1] for index, name in enumerate(SEMESTERS)}
FACULTY_ALIASES = {
    "bcs": "BCS / B.Sc. Computer Science",
    "b.sc. computer science": "BCS / B.Sc. Computer Science",
    "bsc computer science": "BCS / B.Sc. Computer Science",
    "bsc cs": "BCS / B.Sc. Computer Science",
    "ba": "B.A.", "b.a": "B.A.", "bcom": "B.Com.", "b.com": "B.Com.",
    "bsc": "B.Sc.", "b.sc": "B.Sc.", "bvoc": "B.Voc.", "b.voc": "B.Voc.",
    "home science": "Home Science", "bca": "BCA",
}


def normalize_faculty(value):
    text_value = (value or "").strip()
    for faculty in FACULTIES:
        if faculty.lower() == text_value.lower():
            return faculty
    key = text_value.lower().rstrip(".")
    return FACULTY_ALIASES.get(key) or FACULTY_ALIASES.get(key.replace(".", "")) or ""


def normalize_class(faculty, value):
    text_value = re.sub(r"\s+", " ", (value or "").strip()).lower()
    for class_name in FACULTY_CLASSES.get(faculty, ()):
        if class_name.lower() == text_value or class_name.lower().replace(" ", "") == text_value.replace(" ", ""):
            return class_name
    return ""


def normalize_semester(value):
    text_value = (value or "").strip()
    for semester in SEMESTERS:
        if semester.lower() == text_value.lower():
            return semester
    match = re.search(r"(\d+|[ivx]+)\s*$", text_value, re.IGNORECASE)
    if not match:
        return ""
    token = match.group(1).upper()
    roman = ROMAN_SEMESTERS.get(token, token)
    candidate = f"Semester {roman}"
    return candidate if candidate in SEMESTERS else ""


def class_year_index(class_name):
    name = (class_name or "").strip().upper()
    if name.startswith("SY"):
        return 1
    if name.startswith("TY"):
        return 2
    if name.startswith("FOURTH"):
        return 3
    return 0


def admission_year_for(class_name, academic_year):
    match = re.match(r"(\d{4})", academic_year or "")
    if not match:
        return None
    return int(match.group(1)) - class_year_index(class_name)


def applicable_syllabus_pattern(faculty, class_name, semester, academic_year, specialisation=None):
    """Latest published pattern that applies to this batch and has verified subjects."""
    if faculty == BSC_FACULTY:
        specialisation = canonical_bsc_specialisation(specialisation, enabled_only=True)
        if not specialisation:
            return None
    else:
        specialisation = None
    admission_year = admission_year_for(class_name, academic_year)
    query = SyllabusPattern.query.filter_by(status="Published")
    if admission_year:
        query = query.filter(
            SyllabusPattern.effective_from <= admission_year,
            or_(SyllabusPattern.effective_to.is_(None), SyllabusPattern.effective_to >= admission_year),
        )
    for pattern in query.order_by(SyllabusPattern.effective_from.desc()).all():
        scope = {"specialisation": specialisation if faculty == BSC_FACULTY else None}
        has_subjects = SyllabusSubject.query.filter_by(
            pattern_id=pattern.id, faculty=faculty, class_name=class_name,
            semester=semester, is_verified=True, **scope,
        ).first()
        published_scope = (faculty != BSC_FACULTY or SyllabusPublication.query.filter_by(
            pattern_id=pattern.id, faculty=faculty, specialisation=specialisation,
            class_name=class_name, semester=semester, is_published=True,
        ).first() is not None)
        if has_subjects and published_scope:
            return pattern
    return None


def syllabus_offering(faculty, class_name, semester, academic_year, specialisation=None):
    """Compulsory subjects and elective groups for one class and semester, or None."""
    if faculty == BSC_FACULTY:
        specialisation = canonical_bsc_specialisation(specialisation, enabled_only=True)
    else:
        specialisation = None
    pattern = applicable_syllabus_pattern(faculty, class_name, semester, academic_year, specialisation)
    if not pattern:
        return None
    scope = {"specialisation": specialisation if faculty == BSC_FACULTY else None}
    subjects = SyllabusSubject.query.filter_by(
        pattern_id=pattern.id, faculty=faculty, class_name=class_name,
        semester=semester, is_verified=True, **scope,
    ).order_by(SyllabusSubject.sort_order, SyllabusSubject.id).all()
    rules = {
        rule.group_key: rule
        for rule in ElectiveGroupRule.query.filter_by(
            pattern_id=pattern.id, faculty=faculty, class_name=class_name, semester=semester, **scope,
        )
    }
    compulsory, groups = [], {}
    for subject in subjects:
        if subject.subject_type == "Optional":
            key = subject.elective_group or "Optional subjects"
            rule = rules.get(key)
            group = groups.setdefault(key, {
                "key": key,
                "title": (rule.title if rule and rule.title else key),
                "choose": max(1, rule.choose_count if rule else 1),
                "subjects": [],
                "options": {},
            })
            group["subjects"].append(subject)
            option_key = f"opt:{subject.option_label}" if subject.option_label else str(subject.id)
            option = group["options"].setdefault(option_key, {
                "key": option_key,
                "label": subject.option_label or subject.name,
                "subjects": [],
            })
            option["subjects"].append(subject)
        else:
            compulsory.append(subject)
    for group in groups.values():
        group["options"] = list(group["options"].values())
    return {"pattern": pattern, "compulsory": compulsory, "groups": list(groups.values())}


def subject_identity(name, course_code):
    """(course code, name) normalised for duplicate checks."""
    return (
        re.sub(r"\s+", "", course_code or "").lower(),
        re.sub(r"\s+", " ", name or "").strip().lower(),
    )


def is_same_subject(name_a, code_a, name_b, code_b):
    """Same subject = same course code and same name (or same name when neither has a code).

    Two subjects with different course codes are never merged, even if their names match.
    """
    code_a, name_a = subject_identity(name_a, code_a)
    code_b, name_b = subject_identity(name_b, code_b)
    return name_a == name_b and code_a == code_b


def additional_class_subjects(faculty, class_name, semester, offering):
    """Active teacher/admin subjects that are not already in the official offering."""
    if faculty == BSC_FACULTY:
        # Legacy class subjects have no specialisation and cannot be safely
        # assigned to every B.Sc. student.
        return []
    class_list = active_class_subjects(faculty, class_name, semester)
    if not offering:
        return class_list
    official = list(offering["compulsory"]) + [
        subject for group in offering["groups"] for subject in group["subjects"]
    ]
    return [
        extra for extra in class_list
        if not any(
            is_same_subject(extra.subject_name, extra.course_code, item.name, item.course_code)
            for item in official
        )
    ]


def class_subject_source(subject):
    """'Admin' or 'Teacher': who added a class subject."""
    creator = getattr(subject, "created_by", None)
    return "Admin" if creator is not None and creator.role == "admin" else "Teacher"


def syllabus_status_label(faculty, class_name, semester, academic_year, specialisation=None):
    return "Published" if syllabus_offering(
        faculty, class_name, semester, academic_year, specialisation
    ) else "Pending Syllabus Verification"


def owns_record(user, record):
    return bool(
        user
        and user.role == "student"
        and user.student
        and not user.student.is_deleted
        and record
        and record.student_id == user.student.id
    )


ALL_CLASSES = "*"
LOCAL_STAFF_LOGINS = (
    ("admin", "admin@123", "admin"),
    ("teacher", "teacher@123", "teacher"),
)
DEMO_STUDENT_EMAIL = "student@demo.com"
DEMO_STUDENT_PASSWORD = "student@123"


def staff_sees_all_classes(user):
    return (getattr(user, "assigned_faculty", None) or "").strip() == ALL_CLASSES


def staff_can_access_student(user, student):
    if not is_teacher(user) or not student or student.is_deleted:
        return False
    if staff_sees_all_classes(user):
        return True
    assigned_faculty = (getattr(user, "assigned_faculty", None) or "").strip()
    assigned_class = (getattr(user, "assigned_class_name", None) or "").strip()
    assigned_spec = (getattr(user, "assigned_specialisation", None) or "").strip()
    assigned_year = (getattr(user, "assigned_academic_year", None) or "").strip()
    if not assigned_faculty or not assigned_class:
        return False
    if assigned_faculty and (student.faculty or "").strip().lower() != assigned_faculty.lower():
        return False
    if assigned_class and (student.class_name or "").strip().lower() != assigned_class.lower():
        return False
    if assigned_faculty == BSC_FACULTY and assigned_spec:
        if (student.specialisation or "").strip().lower() != assigned_spec.lower():
            return False
    if assigned_year:
        latest_years = [record.academic_year for record in student.sac_records]
        if assigned_year not in latest_years:
            return False
    return True


def staff_class_username(class_name, admin=False):
    normalized_class = class_name.replace("Fourth Year", "Fourth")
    prefix = re.sub(r"[^A-Za-z0-9]", "", normalized_class).capitalize()
    return f"{prefix}{'Admin' if admin else ''}123"


def staff_assignment_filter(query, user, student_model=Student):
    faculty = (getattr(user, "assigned_faculty", None) or "").strip()
    class_name = (getattr(user, "assigned_class_name", None) or "").strip()
    specialisation = (getattr(user, "assigned_specialisation", None) or "").strip()
    if faculty == ALL_CLASSES:
        return query
    if not faculty or not class_name:
        return query.filter(False)
    query = query.filter(
        db.func.lower(student_model.faculty) == faculty.lower(),
        db.func.lower(student_model.class_name) == class_name.lower(),
    )
    if faculty == BSC_FACULTY and specialisation:
        query = query.filter(
            db.func.lower(db.func.coalesce(student_model.specialisation, "")) == specialisation.lower()
        )
    return query


# --------------------------------------------------
# Faculty-wise and year-wise class teacher accounts
# --------------------------------------------------

def simple_class_teacher_username(class_name):
    """TYBCS -> tybcs, TY Home Science -> tyhomescience, FYBCom -> fybcom."""
    return re.sub(r"[^a-z0-9]", "", class_name.lower())


def ensure_simple_class_teachers(reset_passwords=False):
    """Ensure one class-scoped teacher login (<class> / <class>@123) exists for every stream & class."""
    created = 0
    for faculty, class_names in FACULTY_CLASSES.items():
        for class_name in class_names:
            username = simple_class_teacher_username(class_name)
            password = f"{username}@123"
            account = User.query.filter(db.func.lower(User.username) == username).first()
            if account:
                if account.role != "teacher":
                    continue
                account.assigned_faculty = faculty
                account.assigned_class_name = class_name
                account.assigned_specialisation = None
                account.assigned_academic_year = None
                if reset_passwords:
                    account.password_hash = generate_password_hash(password)
                    account.must_change_password = False
                continue
            db.session.add(User(
                username=username,
                password_hash=generate_password_hash(password),
                role="teacher",
                assigned_faculty=faculty,
                assigned_class_name=class_name,
                assigned_specialisation=None,
                assigned_academic_year=None,
                is_active=True,
                must_change_password=False,
            ))
            created += 1
    db.session.commit()
    return created


def class_teacher_username(class_name):
    """FYBCS -> fybcssac, TYBSc -> tybscsac, FY Home Science -> fyhomesciencesac."""
    return re.sub(r"[^a-z0-9]", "", class_name.lower()) + "sac"


def class_teacher_initial_password(class_name):
    """Random one-time password; the teacher must change it at first login.

    (A guessable pattern such as username + 123 would let anyone take over an
    account before its teacher logs in, because the code is public.)
    """
    return generate_temporary_password()


CLASS_TEACHER_ACCOUNTS = tuple(
    (faculty, class_name, class_teacher_username(class_name))
    for faculty, class_names in FACULTY_CLASSES.items()
    for class_name in class_names
)


STAFF_USERNAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{2,59}")


RENAME_LOGIN_ACTION = "rename_login"


def renamed_class_logins():
    """Standard class login names the admin renamed; they must not be created again."""
    names = set()
    for (details,) in db.session.query(AuditLog.details).filter(
        AuditLog.action == RENAME_LOGIN_ACTION, AuditLog.entity_type == "staff_account"
    ).all():
        try:
            names.add(json.loads(details or "{}").get("old_username", ""))
        except ValueError:
            continue
    return names


def ensure_class_teacher_accounts():
    """Create the missing class teacher logins (one per faculty and year).

    Existing accounts are never changed: their passwords, status and data stay as they are.
    Returns {username: one-time password} for the accounts that were created.
    """
    usernames = [username for _, _, username in CLASS_TEACHER_ACCOUNTS]
    existing = {
        user.username: user
        for user in User.query.filter(User.username.in_(usernames)).all()
    }
    renamed = renamed_class_logins()
    created = {}
    now = datetime.now(timezone.utc)
    for faculty, class_name, username in CLASS_TEACHER_ACCOUNTS:
        account = existing.get(username)
        if account:
            if account.role != "teacher":
                app.logger.warning("Class teacher login %s skipped: the username belongs to a %s account.", username, account.role)
            continue
        if username in renamed:
            continue  # the admin renamed this class's login; do not add a second one
        password = class_teacher_initial_password(class_name)
        db.session.add(User(
            username=username,
            password_hash=generate_password_hash(password),
            role="teacher",
            assigned_faculty=faculty,
            assigned_class_name=class_name,
            assigned_academic_year=None,
            is_active=True,
            must_change_password=True,
            created_at=now,
        ))
        created[username] = password
    if created:
        try:
            db.session.commit()
        except IntegrityError:
            # Another server instance created them at the same moment.
            db.session.rollback()
            return {}
    return created


def standard_class_teacher_username(class_name):
    """FYBCS -> fybcs, TYBSc -> tybsc, FY Home Science -> fyhomescience."""
    return re.sub(r"[^a-z0-9]", "", class_name.lower())


STANDARD_CLASS_TEACHER_ACCOUNTS = tuple(
    (faculty, class_name, standard_class_teacher_username(class_name))
    for faculty, class_names in FACULTY_CLASSES.items()
    for class_name in class_names
)


def provision_standard_class_teachers():
    """Create missing lowercase class-identifier teacher logins (<class>@123).

    Existing accounts are never modified or overwritten. Passwords are stored
    strictly as Werkzeug password hashes with must_change_password=True and are
    never logged or returned in plaintext.
    Returns (created_usernames, conflicts).
    """
    usernames = [username for _, _, username in STANDARD_CLASS_TEACHER_ACCOUNTS]
    existing = {
        user.username.lower(): user
        for user in User.query.filter(db.func.lower(User.username).in_(usernames)).all()
    }
    renamed = renamed_class_logins()
    created = []
    conflicts = []
    now = datetime.now(timezone.utc)
    for faculty, class_name, username in STANDARD_CLASS_TEACHER_ACCOUNTS:
        account = existing.get(username.lower())
        if account:
            conflicts.append((username, account.role, account.assigned_class_name or ""))
            continue
        if username in renamed:
            continue
        initial_password = f"{username}@123"
        db.session.add(User(
            username=username,
            password_hash=generate_password_hash(initial_password),
            role="teacher",
            assigned_faculty=faculty,
            assigned_class_name=class_name,
            assigned_specialisation=None,
            assigned_academic_year=None,
            is_active=True,
            must_change_password=True,
            created_at=now,
        ))
        created.append(username)
    if created:
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return [], conflicts
    return created, conflicts


def staff_can_manage_class(user, faculty, class_name, specialisation=None):
    """Whether this staff member may manage the given faculty and class (subjects, students)."""
    if not is_teacher(user):
        return False
    if staff_sees_all_classes(user):
        return True
    assigned_spec = (getattr(user, "assigned_specialisation", None) or "").strip()
    if (
        (user.assigned_faculty or "").strip() == BSC_FACULTY
        and assigned_spec
        and specialisation is not None
        and (specialisation or "").strip().lower() != assigned_spec.lower()
    ):
        return False
    return (
        (user.assigned_faculty or "").strip().lower() == (faculty or "").strip().lower()
        and (user.assigned_class_name or "").strip().lower() == (class_name or "").strip().lower()
        and bool((user.assigned_class_name or "").strip())
    )


def audit(user, action, entity_type, entity_id=None, summary="", **details):
    """Add an audit entry to the session; it is saved with the change it describes."""
    db.session.add(AuditLog(
        actor_id=getattr(user, "id", None),
        actor_username=getattr(user, "username", "") or "",
        actor_role=getattr(user, "role", "") or "",
        action=action[:40],
        entity_type=entity_type[:40],
        entity_id=entity_id,
        summary=(summary or "")[:500],
        details=json.dumps(details, default=str, ensure_ascii=False) if details else "",
        created_at=datetime.now(timezone.utc),
    ))


# --------------------------------------------------
# CSRF protection for every form that changes data
# --------------------------------------------------

CSRF_SESSION_KEY = "_csrf_token"
app.config.setdefault("CSRF_ENABLED", True)


def csrf_token():
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def csrf_field():
    return Markup(f'<input type="hidden" name="csrf_token" value="{csrf_token()}">')


@app.before_request
def csrf_protect():
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"} or not app.config.get("CSRF_ENABLED", True):
        return None
    sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
    expected = session.get(CSRF_SESSION_KEY) or ""
    if not expected or not secrets.compare_digest(sent, expected):
        flash("Your session expired or the form was out of date. Please try again.", "error")
        return redirect(request.referrer or url_for("home")), 303
    return None


@app.before_request
def enforce_staff_password_change():
    user = current_user()
    if (
        user
        and user.role in {"teacher", "admin"}
        and user.must_change_password
        and request.endpoint not in {
            "change_password", "logout", "static", "admin_login", "teacher_login"
        }
    ):
        return redirect(url_for("change_password"))
    if (
        user
        and user.role == "student"
        and user.must_change_password
        and request.endpoint not in {"student_change_password", "logout", "static", "login"}
    ):
        return redirect(url_for("student_change_password"))


class ImageValidationError(ValueError):
    pass


HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heis", b"avif")
ACCEPTED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "MPO", "HEIF", "HEIC"}


def validate_image_upload(upload):
    """Check an uploaded photo by its contents, not its filename.

    Mobile browsers often send large camera photos, files without an
    extension, WEBP images or iPhone HEIC photos, so the extension is ignored.
    """
    upload.stream.seek(0, os.SEEK_END)
    file_size = upload.stream.tell()
    upload.stream.seek(0)
    if file_size == 0:
        raise ImageValidationError("The selected image is empty. Choose the photo again.")
    if file_size > MAX_IMAGE_SIZE:
        raise ImageValidationError(
            "This image is larger than 15 MB. Choose a smaller photo or take it at a lower camera resolution."
        )

    header = upload.stream.read(16)
    upload.stream.seek(0)
    is_heif = header[4:8] == b"ftyp" and header[8:12] in HEIF_BRANDS
    if is_heif and not HEIF_SUPPORTED:
        raise ImageValidationError(
            "iPhone HEIC photos are not supported. Choose a JPG photo, or set iPhone Camera "
            "Settings → Formats → Most Compatible, then take the photo again."
        )
    try:
        with PILImage.open(upload.stream) as image:
            image_format = (image.format or "").upper()
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise ImageValidationError("This file is not a valid photo. Upload a JPG, PNG or WEBP image.")
    finally:
        upload.stream.seek(0)
    if image_format not in ACCEPTED_IMAGE_FORMATS:
        raise ImageValidationError("Upload a JPG, PNG or WEBP image.")
    return ".png" if image_format == "PNG" else ".jpg"


def safe_upload_name(filename):
    return bool(filename) and os.path.basename(filename) == filename


def stored_file_exists(filename):
    if not safe_upload_name(filename):
        return False
    if FILES_IN_DATABASE:
        return db.session.query(StoredFile.filename).filter_by(filename=filename).first() is not None
    return os.path.isfile(os.path.join(SAC_UPLOAD_DIR, filename))


def stored_file_source(filename):
    """A path or BytesIO for reading an uploaded image (PIL/ReportLab accept both)."""
    if not safe_upload_name(filename):
        return None
    if FILES_IN_DATABASE:
        row = db.session.get(StoredFile, filename)
        return BytesIO(row.content) if row else None
    path = os.path.join(SAC_UPLOAD_DIR, filename)
    return path if os.path.isfile(path) else None


def write_stored_file(filename, data, mimetype):
    if FILES_IN_DATABASE:
        db.session.add(StoredFile(
            filename=filename, content=data, mimetype=mimetype,
            created_at=datetime.now(timezone.utc),
        ))
        return
    with open(os.path.join(SAC_UPLOAD_DIR, filename), "wb") as handle:
        handle.write(data)


def send_stored_file(filename):
    if FILES_IN_DATABASE:
        row = db.session.get(StoredFile, filename) if safe_upload_name(filename) else None
        if not row:
            abort(404)
        response = Response(row.content, mimetype=row.mimetype)
        response.headers["Cache-Control"] = "no-store"
        return response
    if not safe_upload_name(filename):
        abort(404)
    return send_from_directory(directory=SAC_UPLOAD_DIR, path=filename, max_age=0)


def remove_sac_image(filename):
    if not filename or os.path.basename(filename) != filename:
        return
    if FILES_IN_DATABASE:
        row = db.session.get(StoredFile, filename)
        if row:
            db.session.delete(row)
        return
    path = os.path.join(SAC_UPLOAD_DIR, filename)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def save_uploaded_image(upload, kind="photo"):
    """Validate, auto-rotate (EXIF), downscale and store an uploaded image."""
    extension = validate_image_upload(upload)
    max_side = STORED_IMAGE_MAX_SIDE.get(kind, 1200)
    with PILImage.open(upload.stream) as source:
        image = ImageOps.exif_transpose(source)
        image.thumbnail((max_side, max_side), PILImage.LANCZOS)
        keep_png = extension == ".png" and image.mode in {"RGBA", "LA", "P"}
        if not keep_png:
            if image.mode in {"RGBA", "LA", "P"}:
                image = image.convert("RGBA")
                background = PILImage.new("RGB", image.size, "white")
                background.paste(image, mask=image.getchannel("A"))
                image = background
            elif image.mode != "RGB":
                image = image.convert("RGB")
        filename = f"{uuid.uuid4().hex}{'.png' if keep_png else '.jpg'}"
        buffer = BytesIO()
        if keep_png:
            image.save(buffer, "PNG", optimize=True)
        else:
            image.save(buffer, "JPEG", quality=88, optimize=True)
        try:
            write_stored_file(filename, buffer.getvalue(), "image/png" if keep_png else "image/jpeg")
        except OSError:
            remove_sac_image(filename)
            raise
    upload.stream.seek(0)
    return filename


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    if session.get("user_id"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.errorhandler(413)
def upload_too_large(_error):
    flash("The uploaded file is too large. Choose a photo smaller than 15 MB.", "error")
    return redirect(request.referrer or url_for("home"))


def login_required():
    user = current_user()
    if not user:
        flash("Please log in first.", "error")
        return False
    return user


def login_redirect_url():
    if request.path.startswith("/teacher"):
        return url_for("teacher_login")
    if request.path.startswith("/admin"):
        return url_for("admin_login")
    return url_for("login")


# --------------------------------------------------
# Public and authentication routes
# --------------------------------------------------

@app.route("/")
def home():
    active_students = Student.query.join(
        User, Student.user_id == User.id
    ).filter(
        Student.is_deleted.is_(False),
        User.is_active.is_(True),
    )
    active_student_ids = active_students.with_entities(Student.id)
    applications = SACRecord.query.filter(
        SACRecord.student_id.in_(active_student_ids)
    )
    home_stats = {
        "students": active_students.count(),
        "applications": applications.count(),
        "approved": applications.filter(SACRecord.status == "Approved").count(),
        "pending": applications.filter(
            SACRecord.status.in_(PENDING_STATUSES)
        ).count(),
        "faculties": active_students.with_entities(
            Student.faculty
        ).filter(
            Student.faculty.isnot(None),
            db.func.trim(Student.faculty) != "",
        ).distinct().count(),
    }
    return render_template("index.html", home_stats=home_stats)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        student_name = request.form.get("name", "").strip()

        if not student_name or len(student_name) > 150:
            flash("Enter your full name.", "error")
        elif len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            flash("Enter a valid email address.", "error")
        elif User.query.filter(db.func.lower(User.email) == email).first():
            flash("This email address is already registered.", "error")
        elif len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
        elif password != confirm_password:
            flash("The passwords do not match.", "error")
        else:
            user = User(
                username=f"student-{uuid.uuid4().hex}",
                email=email,
                role="student",
                is_active=True,
                password_hash=generate_password_hash(password)
            )
            user.student = Student(name=student_name)

            db.session.add(user)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                if User.query.filter(db.func.lower(User.email) == email).first():
                    flash("This email address is already registered.", "error")
                    return render_template("register.html")
                app.logger.exception("Student registration failed.")
                raise
            session.clear()
            session["user_id"] = user.id
            flash("Account created. Complete your profile.", "success")
            return redirect(url_for("profile"))

    return render_template("register.html")


LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_MINUTES = 15
LOCKED_MESSAGE = f"Too many wrong passwords. This account is locked for {LOGIN_LOCK_MINUTES} minutes. Try again later."


def login_is_locked(user):
    return bool(user and user.locked_until and as_utc(user.locked_until) > datetime.now(timezone.utc))


def record_login_failure(user):
    if not user:
        return
    user.failed_login_count = (user.failed_login_count or 0) + 1
    if user.failed_login_count >= LOGIN_MAX_FAILURES:
        user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=LOGIN_LOCK_MINUTES)
        user.failed_login_count = 0
        app.logger.warning("Login locked for %s after repeated wrong passwords.", user.username)
    db.session.commit()


def record_login_success(user):
    if user.failed_login_count or user.locked_until:
        user.failed_login_count = 0
        user.locked_until = None
        db.session.commit()


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identity = request.form.get("email", "").strip()
        if not identity:
            identity = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter(
            db.func.lower(User.email) == identity.lower()
        ).first()
        if not user and identity:
            user = User.query.filter(
                User.role == "student",
                db.func.lower(User.username) == identity.lower(),
            ).first()

        if (
            user
            and user.role == "student"
            and user.student
            and user.student.is_deleted
        ):
            flash(
                "This student profile has been deleted by authorized college staff. Contact the college office for assistance.",
                "error",
            )
        elif login_is_locked(user):
            flash(LOCKED_MESSAGE, "error")
        elif (
            user
            and user.is_active
            and user.role == "student"
            and check_password_hash(user.password_hash, password)
        ):
            record_login_success(user)
            session.clear()
            session["user_id"] = user.id
            flash("Login successful.", "success")
            return redirect(url_for("profile"))
        else:
            record_login_failure(user if user and user.role == "student" else None)
            flash("Invalid email or password.", "error")

    return render_template("login.html", teacher_mode=False)


# --------------------------------------------------
# Forgot password with email OTP (students)
# --------------------------------------------------

OTP_LIFETIME_SECONDS = 5 * 60
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_ATTEMPTS = 5
PASSWORD_RESET_SESSION_KEY = "password_reset"


def smtp_is_configured():
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_USERNAME") and os.getenv("SMTP_PASSWORD"))


EMAIL_LOGO_CID = "sac-college-logo"
_email_logo_cache = {}


def email_logo_bytes():
    """Small PNG of the college logo for embedding in emails (cached)."""
    if "logo" not in _email_logo_cache:
        path = os.path.join(BASE_DIR, "static", "images", "college_logo.png")
        try:
            with PILImage.open(path) as image:
                image = image.convert("RGBA")
                image.thumbnail((112, 112), PILImage.LANCZOS)
                buffer = BytesIO()
                image.save(buffer, "PNG", optimize=True)
                _email_logo_cache["logo"] = buffer.getvalue()
        except OSError:
            _email_logo_cache["logo"] = None
    return _email_logo_cache["logo"]


def render_email_html(subject, preheader, body_template, **context):
    body = render_template(body_template, **context)
    return render_template(
        "email/_layout.html", subject=subject, preheader=preheader, body=body,
        trust_name=TRUST_NAME, college_name=COLLEGE, college_address=ADDRESS,
        year=datetime.now().year, logo_cid=EMAIL_LOGO_CID if email_logo_bytes() else None,
    )


def send_email(recipient, subject, body, html=None):
    """Send an email (plain text, plus an HTML version with the college logo) via SMTP."""
    from email.utils import formataddr, make_msgid
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.getenv("MAIL_FROM") or formataddr(("SAC Portal", os.getenv("SMTP_USERNAME")))
    message["To"] = recipient
    message["Message-ID"] = make_msgid(domain="sac-portal")
    message.set_content(body)
    if html:
        message.add_alternative(html, subtype="html")
        logo = email_logo_bytes()
        if logo:
            message.get_payload()[1].add_related(
                logo, maintype="image", subtype="png", cid=f"<{EMAIL_LOGO_CID}>",
                filename="college-logo.png",
            )
    host = os.getenv("SMTP_HOST")
    port = int(os.getenv("SMTP_PORT", "587"))
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as server:
            server.login(os.getenv("SMTP_USERNAME"), os.getenv("SMTP_PASSWORD"))
            server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.starttls(context=context)
            server.login(os.getenv("SMTP_USERNAME"), os.getenv("SMTP_PASSWORD"))
            server.send_message(message)


def as_utc(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def password_strength_error(password):
    if len(password) < 8:
        return "Password must contain at least 8 characters."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "Password must contain at least one letter and one number."
    return None


def find_student_by_email(email):
    if not email:
        return None
    user = User.query.filter(db.func.lower(User.email) == email.lower()).first()
    if not user or user.role != "student" or not user.is_active:
        return None
    if user.student and user.student.is_deleted:
        return None
    return user


def issue_password_otp(user):
    """Create a fresh OTP for the user, invalidating older ones, and deliver it."""
    now = datetime.now(timezone.utc)
    PasswordResetOTP.query.filter(
        PasswordResetOTP.user_id == user.id,
        PasswordResetOTP.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)
    otp = f"{secrets.randbelow(1_000_000):06d}"
    db.session.add(PasswordResetOTP(
        user_id=user.id,
        otp_hash=generate_password_hash(otp),
        created_at=now,
        expires_at=now + timedelta(seconds=OTP_LIFETIME_SECONDS),
    ))
    db.session.commit()
    body = (
        f"Dear {user.student.name if user.student and user.student.name else 'Student'},\n\n"
        f"Your OTP to reset the SAC Management System password is: {otp}\n\n"
        "This OTP is valid for 5 minutes. Do not share it with anyone.\n"
        "If you did not request a password reset, you can ignore this email.\n\n"
        f"{COLLEGE}\nSAC Management System"
    )
    if smtp_is_configured():
        subject = f"{otp} is your SAC Portal password reset OTP"
        html = render_email_html(
            subject, f"Use OTP {otp} within 5 minutes to reset your SAC Portal password.",
            "email/otp_body.html",
            name=user.student.name if user.student and user.student.name else "Student",
            email=user.email, otp=otp, minutes=OTP_LIFETIME_SECONDS // 60,
        )
        send_email(user.email, subject, body, html=html)
        return "email"
    if IS_PRODUCTION:
        raise RuntimeError("SMTP is not configured.")
    # Development without SMTP: print to the server console only.
    app.logger.warning("Password reset OTP for %s: %s (SMTP not configured)", user.email, otp)
    print(f"[DEV] Password reset OTP for {user.email}: {otp}")
    return "console"


def latest_active_otp(user_id):
    return PasswordResetOTP.query.filter(
        PasswordResetOTP.user_id == user_id,
        PasswordResetOTP.consumed_at.is_(None),
    ).order_by(PasswordResetOTP.created_at.desc()).first()


def reset_session_user():
    state = session.get(PASSWORD_RESET_SESSION_KEY) or {}
    user = db.session.get(User, state.get("user_id")) if state.get("user_id") else None
    return state, user


def password_reset_mode():
    """'email' sends an OTP (needs SMTP); 'staff' sends the request to the class teacher/admin."""
    configured = os.getenv("PASSWORD_RESET_MODE", "").strip().lower()
    if configured in {"email", "staff"}:
        return configured
    return "email" if smtp_is_configured() else "staff"


def request_staff_password_reset(email, note):
    user = find_student_by_email(email)
    if not user:
        return
    pending = PasswordResetRequest.query.filter_by(user_id=user.id, status="Pending").first()
    if pending:
        pending.created_at = datetime.now(timezone.utc)
        pending.student_note = note or pending.student_note
    else:
        db.session.add(PasswordResetRequest(
            user_id=user.id, created_at=datetime.now(timezone.utc),
            status="Pending", student_note=note,
        ))
    db.session.commit()


def generate_temporary_password():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    letters = "".join(secrets.choice(alphabet) for _ in range(4))
    return f"SAC-{letters}-{secrets.randbelow(9000) + 1000}"


def notify_password_changed(user):
    """Security notice after a password change; failures never block the user."""
    if not smtp_is_configured() or not user.email:
        return
    name = user.student.name if user.student and user.student.name else "Student"
    when = datetime.now().strftime("%d %B %Y, %I:%M %p")
    subject = "Your SAC Portal password was changed"
    text_body = (
        f"Dear {name},\n\nThe password of your SAC Portal account {user.email} was changed on {when}.\n"
        "If this was not you, contact your class teacher or the college office immediately.\n\n"
        f"{COLLEGE}\nSAC Management System"
    )
    try:
        send_email(user.email, subject, text_body, html=render_email_html(
            subject, "Your SAC Portal password was changed.", "email/password_changed_body.html",
            name=name, email=user.email, when=when,
        ))
    except (OSError, smtplib.SMTPException):
        app.logger.exception("Could not send the password-changed notice.")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if password_reset_mode() == "staff":
        if request.method == "POST":
            email = request.form.get("email", "").strip()[:254]
            note = re.sub(r"\s+", " ", request.form.get("note", "")).strip()[:300]
            if not EMAIL_PATTERN.match(email):
                flash("Enter the email address you registered with.", "error")
                return render_template("forgot_password.html", step="staff", email=email, note=note)
            request_staff_password_reset(email, note)
            return render_template("forgot_password.html", step="staff_sent", email=email)
        return render_template("forgot_password.html", step="staff", email="", note="")
    if request.method == "POST":
        email = request.form.get("email", "").strip()[:254]
        if not EMAIL_PATTERN.match(email):
            flash("Enter a valid email address.", "error")
            return render_template("forgot_password.html", step="email", email=email)
        user = find_student_by_email(email)
        if user:
            try:
                delivery = issue_password_otp(user)
            except (OSError, smtplib.SMTPException, RuntimeError):
                app.logger.exception("Could not send password reset OTP.")
                flash("The OTP email could not be sent right now. Please try again later or contact the college office.", "error")
                return render_template("forgot_password.html", step="email", email=email)
            if delivery == "console":
                flash("Email is not configured on this server. The OTP has been printed in the server console (development only).", "warning")
            session[PASSWORD_RESET_SESSION_KEY] = {"user_id": user.id, "email": user.email}
        else:
            # Same response whether or not the email exists, so accounts cannot be discovered.
            session[PASSWORD_RESET_SESSION_KEY] = {"user_id": None, "email": email}
        flash("If this email is registered, a 6-digit OTP has been sent to it. The OTP is valid for 5 minutes.", "info")
        return redirect(url_for("verify_password_otp"))
    return render_template("forgot_password.html", step="email", email="")


@app.route("/forgot-password/verify", methods=["GET", "POST"])
def verify_password_otp():
    state, user = reset_session_user()
    if not state:
        return redirect(url_for("forgot_password"))
    otp_record = latest_active_otp(user.id) if user else None
    now = datetime.now(timezone.utc)
    resend_wait = 0
    if otp_record:
        resend_wait = max(0, OTP_RESEND_COOLDOWN_SECONDS - int((now - as_utc(otp_record.created_at)).total_seconds()))

    if request.method == "POST":
        if request.form.get("action") == "resend":
            if user and resend_wait > 0:
                flash(f"Please wait {resend_wait} seconds before requesting a new OTP.", "warning")
            elif user:
                try:
                    delivery = issue_password_otp(user)
                except (OSError, smtplib.SMTPException, RuntimeError):
                    app.logger.exception("Could not resend password reset OTP.")
                    flash("The OTP email could not be sent right now. Please try again later.", "error")
                    return redirect(url_for("verify_password_otp"))
                if delivery == "console":
                    flash("Email is not configured. The new OTP is printed in the server console (development only).", "warning")
                flash("A new OTP has been sent. Earlier OTPs no longer work.", "success")
            else:
                flash("If this email is registered, a new OTP has been sent.", "info")
            return redirect(url_for("verify_password_otp"))

        entered = re.sub(r"\s", "", request.form.get("otp", ""))
        if not re.fullmatch(r"\d{6}", entered):
            flash("Enter the 6-digit OTP sent to your email.", "error")
        elif not otp_record or now > as_utc(otp_record.expires_at):
            flash("This OTP has expired. Request a new OTP.", "error")
        elif otp_record.attempts >= OTP_MAX_ATTEMPTS:
            otp_record.consumed_at = now
            db.session.commit()
            flash("Too many incorrect attempts. Request a new OTP.", "error")
        elif not check_password_hash(otp_record.otp_hash, entered):
            otp_record.attempts += 1
            remaining = OTP_MAX_ATTEMPTS - otp_record.attempts
            if remaining <= 0:
                otp_record.consumed_at = now
                flash("Too many incorrect attempts. Request a new OTP.", "error")
            else:
                flash(f"Incorrect OTP. {remaining} attempt(s) left.", "error")
            db.session.commit()
        else:
            otp_record.verified_at = now
            db.session.commit()
            reset_token = secrets.token_urlsafe(24)
            session[PASSWORD_RESET_SESSION_KEY] = {
                **state,
                "otp_id": otp_record.id,
                "token": reset_token,
            }
            return redirect(url_for("reset_password"))

    return render_template(
        "forgot_password.html",
        step="otp",
        email=state.get("email", ""),
        resend_wait=resend_wait,
    )


@app.route("/forgot-password/reset", methods=["GET", "POST"])
def reset_password():
    state, user = reset_session_user()
    otp_record = db.session.get(PasswordResetOTP, state.get("otp_id")) if state.get("otp_id") else None
    now = datetime.now(timezone.utc)
    if (
        not user
        or not otp_record
        or otp_record.user_id != user.id
        or not otp_record.verified_at
        or otp_record.consumed_at
        or now > as_utc(otp_record.expires_at) + timedelta(minutes=10)
    ):
        flash("Your password reset session has expired. Start again.", "error")
        session.pop(PASSWORD_RESET_SESSION_KEY, None)
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        error = password_strength_error(password)
        if error:
            flash(error, "error")
        elif password != confirm:
            flash("The passwords do not match.", "error")
        elif check_password_hash(user.password_hash, password):
            flash("Choose a password different from your previous password.", "error")
        else:
            user.password_hash = generate_password_hash(password)
            otp_record.consumed_at = now
            db.session.commit()
            session.pop(PASSWORD_RESET_SESSION_KEY, None)
            notify_password_changed(user)
            flash("Your password has been changed. Log in with your new password.", "success")
            return redirect(url_for("login"))

    return render_template("forgot_password.html", step="reset", email=user.email)


@app.route("/account/password", methods=["GET", "POST"])
def student_change_password():
    user = login_required()
    if not user:
        return redirect(url_for("login"))
    if user.role != "student":
        return redirect(url_for("change_password"))
    if request.method == "POST":
        current = request.form.get("current_password", "")
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        error = password_strength_error(password)
        if not check_password_hash(user.password_hash, current):
            flash("The current (temporary) password is incorrect.", "error")
        elif error:
            flash(error, "error")
        elif password != confirm:
            flash("The passwords do not match.", "error")
        elif password == current:
            flash("Choose a new password, not the temporary one.", "error")
        else:
            user.password_hash = generate_password_hash(password)
            user.must_change_password = False
            db.session.commit()
            flash("Your new password is saved.", "success")
            return redirect(url_for("profile"))
    return render_template("student_change_password.html", forced=user.must_change_password)


def staff_reset_scope_query(staff):
    query = (
        PasswordResetRequest.query.join(User, PasswordResetRequest.user_id == User.id)
        .join(Student, Student.user_id == User.id)
        .filter(Student.is_deleted.is_(False))
    )
    return staff_assignment_filter(query, staff)


@app.route("/staff/password-requests", methods=["GET", "POST"])
def staff_password_requests():
    staff = login_required()
    if not staff:
        return redirect(login_redirect_url())
    if not is_teacher(staff):
        abort(403)
    temporary = None
    if request.method == "POST":
        action = request.form.get("action")
        reset_request = db.session.get(PasswordResetRequest, request.form.get("request_id", type=int))
        student_user = (
            reset_request.user if reset_request
            else db.session.get(User, request.form.get("user_id", type=int))
        )
        if (
            not student_user or student_user.role != "student" or not student_user.student
            or not staff_can_access_student(staff, student_user.student)
        ):
            abort(404)
        now = datetime.now(timezone.utc)
        if action == "reset":
            temporary_password = generate_temporary_password()
            student_user.password_hash = generate_password_hash(temporary_password)
            student_user.must_change_password = True
            for pending in PasswordResetRequest.query.filter_by(user_id=student_user.id, status="Pending"):
                pending.status = "Resolved"
                pending.resolved_at = now
                pending.resolved_by_id = staff.id
            db.session.commit()
            temporary = {
                "name": student_user.student.name or student_user.email,
                "email": student_user.email,
                "password": temporary_password,
            }
        elif action == "dismiss" and reset_request:
            reset_request.status = "Dismissed"
            reset_request.resolved_at = now
            reset_request.resolved_by_id = staff.id
            db.session.commit()
            flash("Request dismissed.", "success")
            return redirect(url_for("staff_password_requests"))
    pending = staff_reset_scope_query(staff).filter(PasswordResetRequest.status == "Pending").order_by(
        PasswordResetRequest.created_at.desc()
    ).all()
    recent = staff_reset_scope_query(staff).filter(PasswordResetRequest.status != "Pending").order_by(
        PasswordResetRequest.resolved_at.desc().nulls_last()
    ).limit(15).all()
    return render_template(
        "staff_password_requests.html", pending=pending, recent=recent, temporary=temporary,
    )


@app.route("/teacher/login", methods=["GET", "POST"])
@app.route("/admin/login", methods=["GET", "POST"], endpoint="admin_login")
def teacher_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = User.query.filter(db.func.lower(User.username) == username.lower()).first() if username else None
        role_allowed = (
            user.role == "admin"
            if request.endpoint == "admin_login"
            else user.role == "teacher"
        ) if user else False
        if role_allowed and login_is_locked(user):
            flash(LOCKED_MESSAGE, "error")
            return render_template(
                "login.html", teacher_mode=True, admin_mode=request.endpoint == "admin_login",
            )
        if (
            role_allowed
            and user.is_active
            and check_password_hash(user.password_hash, password)
        ):
            record_login_success(user)
            session.clear()
            session["user_id"] = user.id
            flash("Login successful.", "success")
            return redirect(
                url_for("admin_dashboard" if user.role == "admin" else "teacher_dashboard")
            )

        if role_allowed:
            record_login_failure(user)
        flash(
            "Invalid admin username or password."
            if request.endpoint == "admin_login"
            else "Invalid teacher username or password.",
            "error",
        )

    return render_template(
        "login.html",
        teacher_mode=True,
        admin_mode=request.endpoint == "admin_login",
    )

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


# --------------------------------------------------
# Student dashboard and profile
# --------------------------------------------------

@app.route("/dashboard")
def dashboard():
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    if is_teacher(user):
        return redirect(
            url_for("admin_dashboard" if user.role == "admin" else "teacher_dashboard")
        )

    if user.role != "student":
        flash("Student access only.", "error")
        return redirect(url_for("home"))

    return redirect(url_for("profile"))


@app.route("/profile", methods=["GET", "POST"])
def profile():
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    if user.role != "student":
        return redirect(url_for("admin_dashboard"))

    student = user.student
    if not student:
        student = Student(name="")
        user.student = student

    records = (
        SACRecord.query
        .filter_by(student_id=student.id)
        .order_by(SACRecord.created_at.desc())
        .all()
    )

    if request.method == "POST":
        form_values = {
            field: (
                request.form.get(field, student.aadhaar_number or "")
                if field == "aadhaar_number"
                else request.form.get(field, "").strip()
            )
            for field in PROFILE_FIELDS
        }
        # Preserve and migrate older profile submissions that predate the dropdowns.
        if form_values["faculty"] not in FACULTIES:
            form_values["faculty"] = "B.Sc."
        if not form_values["faculty"]:
            form_values["faculty"] = student.faculty if student.faculty in FACULTIES else "B.Sc."
        if not form_values["class_name"]:
            form_values["class_name"] = (
                student.class_name
                if student.class_name in FACULTY_CLASSES.get(form_values["faculty"], ())
                else FACULTY_CLASSES[form_values["faculty"]][0]
            )
        if form_values["class_name"] not in FACULTY_CLASSES.get(form_values["faculty"], ()):
            form_values["class_name"] = FACULTY_CLASSES[form_values["faculty"]][0]
        if form_values["faculty"] != BSC_FACULTY:
            form_values["specialisation"] = ""
        upload = request.files.get("student_photo")
        has_upload = bool(upload and upload.filename)
        photo_available = bool(
            has_upload
            or (
                student_has_photo(student)
                and request.form.get("remove_photo") != "1"
            )
        )
        require_photo = request.args.get("complete") == "1"
        field_errors = validate_profile_values(
            form_values, photo_available, require_photo=require_photo, student=student
        )
        try:
            if has_upload:
                validate_image_upload(upload)
        except ImageValidationError as error:
            field_errors["student_photo"] = str(error)

        if field_errors:
            completion_errors = validate_profile_values(
                form_values,
                photo_available,
                require_photo=True,
                student=student,
            )
            return render_template(
                "profile.html",
                student=student,
                form_values=form_values,
                field_errors=field_errors,
                photo_available=photo_available,
                require_photo=require_photo,
                completion_errors=completion_errors,
                profile_field_labels=PROFILE_FIELD_LABELS,
                records=records,
                bsc_specialisations=enabled_bsc_specialisations(),
            )

        old_photo = student.photo_filename
        new_photo = save_uploaded_image(upload) if has_upload else None
        for field in PROFILE_FIELDS:
            setattr(student, field, form_values[field])

        if new_photo:
            student.photo_filename = new_photo
        elif request.form.get("remove_photo") == "1":
            student.photo_filename = None

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            if new_photo:
                remove_sac_image(new_photo)
            raise

        if (
            old_photo
            and old_photo != student.photo_filename
            and not SACRecord.query.filter_by(student_photo=old_photo).first()
        ):
            remove_sac_image(old_photo)
        completion_errors = validate_profile_values(
            profile_form_values(student),
            student_has_photo(student),
            require_photo=True,
            student=student,
        )
        if completion_errors:
            flash(
                "Profile saved. Complete the missing required information and upload your photo to create a SAC Card.",
                "success",
            )
        else:
            flash(
                "Profile completed successfully! You can now create your SAC Card.",
                "success",
            )
        section_id = (
            "profile-completion-title"
            if completion_errors
            else "create-sac-card-title"
        )
        return redirect(url_for("profile", _anchor=section_id))

    form_values = profile_form_values(student)
    field_errors = {}
    require_photo = request.args.get("complete") == "1"
    if require_photo:
        field_errors = validate_profile_values(
            form_values,
            student_has_photo(student),
            require_photo=True,
            student=user.student,
        )
    completion_errors = validate_profile_values(
        form_values,
        student_has_photo(student),
        require_photo=True,
        student=student,
    )
    return render_template(
        "profile.html",
        student=student,
        form_values=form_values,
        field_errors=field_errors,
        photo_available=student_has_photo(student),
        require_photo=require_photo,
        completion_errors=completion_errors,
        profile_field_labels=PROFILE_FIELD_LABELS,
        records=records,
        bsc_specialisations=enabled_bsc_specialisations(),
    )


@app.route("/profile/photo")
def profile_photo():
    user = login_required()
    if not user:
        return redirect(url_for("login"))
    if user.role != "student" or not user.student:
        abort(404)
    filename = student_photo_filename(user.student)
    if not filename:
        abort(404)
    return send_stored_file(filename)


# --------------------------------------------------
# SAC creation and academic details
# --------------------------------------------------

@app.route("/sac/new", methods=["GET", "POST"])
def new_sac():
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    if user.role != "student":
        return redirect(url_for("admin_dashboard"))

    if not user.student:
        user.student = Student(name="")
        db.session.commit()

    profile_errors = validate_profile_values(
        profile_form_values(user.student),
        student_has_photo(user.student),
        require_photo=True,
        student=user.student,
    )
    if profile_errors:
        flash("Complete the highlighted personal information and upload a photo first.", "error")
        return redirect(url_for("profile", complete="1"))

    try:
        academic_year_options = {current_academic_year()}
        academic_year_options.update(
            year for (year,) in db.session.query(SACRecord.academic_year)
            .filter_by(student_id=user.student.id)
            .distinct()
            .all()
            if year
        )
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception(
            "Could not load academic years for the student SAC creation form."
        )
        raise
    academic_year_options = sorted(academic_year_options, reverse=True)

    if request.method == "POST":
        form_values = {
            "academic_year": request.form.get("academic_year", "").strip(),
            "semester": request.form.get("semester", "").strip(),
            "faculty": request.form.get("faculty", "").strip(),
            "class_name": request.form.get("class_name", "").strip(),
            "specialisation": request.form.get("specialisation", "").strip(),
        }
        if not form_values["faculty"]:
            form_values["faculty"] = (
                user.student.faculty if user.student.faculty in FACULTIES else "B.Sc."
            )
        if form_values["faculty"] not in FACULTIES:
            form_values["faculty"] = "B.Sc."
        if form_values["faculty"] == BSC_FACULTY:
            if not form_values["specialisation"]:
                form_values["specialisation"] = (user.student.specialisation or "").strip()
        else:
            form_values["specialisation"] = ""
        if not form_values["class_name"]:
            form_values["class_name"] = (
                user.student.class_name
                if user.student.class_name in FACULTY_CLASSES.get(form_values["faculty"], ())
                else FACULTY_CLASSES[form_values["faculty"]][0]
            )
        if form_values["class_name"] not in FACULTY_CLASSES.get(form_values["faculty"], ()):
            form_values["class_name"] = FACULTY_CLASSES[form_values["faculty"]][0]
        field_errors = {}
        if not form_values["academic_year"]:
            field_errors["academic_year"] = "Please enter the academic year."
        elif len(form_values["academic_year"]) > 20:
            field_errors["academic_year"] = "Academic year must be 20 characters or fewer."
        elif form_values["academic_year"] not in academic_year_options:
            field_errors["academic_year"] = "Please choose an available academic year."
        if form_values["semester"] not in class_semesters(form_values["class_name"]):
            allowed = " or ".join(semester_label(item) for item in class_semesters(form_values["class_name"]))
            field_errors["semester"] = f"For {form_values['class_name']}, choose {allowed}."
        if form_values["faculty"] not in FACULTIES:
            field_errors["faculty"] = "Please choose a valid faculty."
        if form_values["class_name"] not in FACULTY_CLASSES.get(form_values["faculty"], ()):
            field_errors["class_name"] = "Please choose a valid class."
        if form_values["faculty"] == BSC_FACULTY:
            spec = form_values["specialisation"]
            canonical_spec = canonical_bsc_specialisation(spec, enabled_only=True)
            if spec and not canonical_spec:
                field_errors["specialisation"] = "Choose a college-approved B.Sc. specialisation."
            elif not spec and enabled_bsc_specialisations():
                field_errors["specialisation"] = "Choose your B.Sc. specialisation."
            elif canonical_spec:
                form_values["specialisation"] = canonical_spec
        if field_errors:
            return render_template(
                "new_sac.html",
                form_values=form_values,
                field_errors=field_errors,
                class_semester_options=class_semester_map(),
                faculties=FACULTIES,
                academic_year_options=academic_year_options,
                bsc_specialisations=enabled_bsc_specialisations(),
            )

        try:
            existing_record = existing_sac_card(
                user.student.id,
                form_values["academic_year"],
                form_values["semester"],
            )
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception(
                "Could not check for a duplicate student SAC card."
            )
            raise
        if existing_record:
            flash(
                f"A SAC card for {form_values['academic_year']} "
                f"{form_values['semester']} already exists.",
                "error",
            )
            return redirect(url_for("profile"))

        record = SACRecord(
            student_id=user.student.id,
            academic_year=form_values["academic_year"],
            semester=form_values["semester"],
            course_name=form_values["faculty"],
            faculty=form_values["faculty"],
            class_name=form_values["class_name"],
            specialisation=form_values["specialisation"] or None,
            student_photo=student_photo_filename(user.student),
        )
        user.student.faculty = form_values["faculty"]
        user.student.class_name = form_values["class_name"]
        user.student.specialisation = form_values["specialisation"] or None
        user.student.current_semester = form_values["semester"]

        db.session.add(record)
        db.session.flush()
        # The semester's university and class subjects are copied automatically.
        fill_card_subjects(record)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            try:
                existing_record = existing_sac_card(
                    user.student.id,
                    form_values["academic_year"],
                    form_values["semester"],
                )
            except SQLAlchemyError:
                db.session.rollback()
                app.logger.exception(
                    "Could not verify the student SAC card after a database conflict."
                )
                raise
            if existing_record:
                flash(
                    f"A SAC card for {form_values['academic_year']} "
                    f"{form_values['semester']} already exists.",
                    "error",
                )
                return redirect(url_for("profile"))
            app.logger.exception("Could not save the requested student SAC card.")
            flash(
                "The SAC card could not be saved because of a database conflict.",
                "error",
            )
            return redirect(url_for("new_sac"))
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Could not save the requested student SAC card.")
            flash(
                "The SAC card could not be saved. Please try again or contact support.",
                "error",
            )
            return redirect(url_for("new_sac"))
        flash(
            f"Created a new SAC card for {record.academic_year} {record.semester}.",
            "success",
        )
        return redirect(url_for("edit_sac", sac_id=record.id))

    return render_template(
        "new_sac.html",
        form_values={
            "academic_year": current_academic_year(),
            "semester": (class_semesters(user.student.class_name) or ("",))[0],
            "faculty": user.student.faculty,
            "class_name": user.student.class_name,
            "specialisation": user.student.specialisation or "",
        },
        field_errors={},
        class_semester_options=class_semester_map(),
        faculties=FACULTIES,
        academic_year_options=academic_year_options,
        bsc_specialisations=enabled_bsc_specialisations(),
    )


@app.route("/sac/<int:sac_id>/edit", methods=["GET", "POST"])
def edit_sac(sac_id):
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    record = db.session.get(SACRecord, sac_id)

    if not owns_record(user, record):
        flash("Record not found or access denied.", "error")
        return redirect(url_for("profile"))

    if record.status not in {"Draft", "Correction Required", "Rejected"}:
        flash("This SAC is locked while it awaits teacher review or after approval.", "error")
        return redirect(url_for("profile"))

    if request.method == "POST":
        form_values, scholarship_values, field_errors = parse_academic_form(request.form, record)
        uploads = {}
        try:
            for field in IMAGE_COLUMNS.values():
                upload = request.files.get(field)
                if upload and upload.filename:
                    validate_image_upload(upload)
                    uploads[field] = upload
        except ImageValidationError as error:
            field_errors["student_signature"] = str(error)

        if field_errors:
            return render_academic_form(record, form_values, field_errors, request.form)

        for field in ACADEMIC_FIELDS:
            setattr(record, field, form_values[field])
        for field, value in scholarship_values.items():
            setattr(record, field, value)

        old_images = []
        new_images = []
        try:
            for image_type, field in IMAGE_COLUMNS.items():
                if request.form.get(f"remove_{image_type}") == "1":
                    old_filename = getattr(record, field)
                    if old_filename:
                        old_images.append(old_filename)
                    setattr(record, field, None)

                if field in uploads:
                    upload = uploads[field]
                    old_filename = getattr(record, field)
                    if old_filename:
                        old_images.append(old_filename)
                    filename = save_uploaded_image(upload, kind=image_type)
                    new_images.append(filename)
                    setattr(record, field, filename)
        except OSError:
            for filename in new_images:
                remove_sac_image(filename)
            raise

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            for filename in new_images:
                remove_sac_image(filename)
            raise

        for filename in set(old_images):
            remove_sac_image(filename)

        flash("SAC details saved.", "success")
        return redirect(url_for("edit_sac", sac_id=record.id))

    form_values = academic_form_values(record)
    field_errors = {}
    if request.args.get("complete") == "1":
        field_errors = record_academic_errors(record)
    return render_academic_form(record, form_values, field_errors)


def render_academic_form(record, form_values, field_errors, submitted=None):
    """Academic & SAC form with the category-wise scholarship and activity choices."""
    if submitted is not None:
        scholarship_choice = (submitted.get("scholarship_scheme") or "").strip()
        scholarship_other = (submitted.get("scholarship_other") or "").strip()
        activity_selected = submitted.getlist("activities")
        activity_other = (submitted.get("activities_other") or "").strip()
    else:
        scholarship_choice, scholarship_other = scholarship_form_state(record)
        activity_selected, activity_other = parse_activities(record.activities)
    pass_status = form_values.get("pass_status", record.pass_status or "")
    if submitted is None and pass_status == "Yes":
        pass_status = "Pass"  # older "Pass? Yes" answer shown as Pass
    return render_template(
        "academic.html",
        record=record,
        form_values=form_values,
        field_errors=field_errors,
        scholarship_groups=scholarship_dropdown_groups(record.academic_year),
        scholarship_choice=scholarship_choice,
        scholarship_other=scholarship_other,
        scholarship_note=SCHOLARSHIP_ELIGIBILITY_NOTE,
        category_scheme_keys=CATEGORY_SCHEME_KEY,
        scheme_category_keys=scheme_category_keys,
        activity_selected=activity_selected,
        activity_other=activity_other,
        activity_options=ACTIVITY_OPTIONS,
        hostel_options=HOSTEL_OPTIONS,
        previous_result_options=PREVIOUS_RESULT_OPTIONS,
        pass_status_value=pass_status,
    )


@app.route("/sac/<int:sac_id>/image/<image_type>")
def sac_image(sac_id, image_type):
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    record = db.session.get(SACRecord, sac_id)
    if not can_access_record(user, record):
        abort(404)

    if image_type == "photo":
        filename = student_photo_filename(record.student) or record.student_photo
    elif image_type in IMAGE_COLUMNS:
        filename = getattr(record, IMAGE_COLUMNS[image_type])
    else:
        abort(404)

    if not filename:
        abort(404)

    return send_stored_file(filename)


# --------------------------------------------------
# Subject basket entry V1 to V6
# --------------------------------------------------

@app.route("/sac/<int:sac_id>/subjects", methods=["GET", "POST"])
def subjects(sac_id):
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    record = db.session.get(SACRecord, sac_id)

    if not owns_record(user, record):
        flash("Record not found or access denied.", "error")
        return redirect(url_for("profile"))

    if record.status not in {"Draft", "Correction Required", "Rejected"}:
        flash("This SAC is locked while it awaits teacher review or after approval.", "error")
        return redirect(url_for("sac_preview", sac_id=record.id))

    if record_academic_errors(record):
        flash("Complete the required academic information before continuing.", "error")
        return redirect(url_for("edit_sac", sac_id=record.id, complete="1"))

    student = record.student
    faculty, class_name = record_class(record)
    specialisation = record_specialisation(record)
    # University official subjects, plus the extra subjects the class teacher or
    # admin added for this exact class and semester (duplicates shown once).
    offering = syllabus_offering(
        faculty, class_name, record.semester, record.academic_year, specialisation
    )
    extras = additional_class_subjects(faculty, class_name, record.semester, offering)
    if offering:
        return catalog_subjects_page(record, offering, extras)
    if extras:
        return class_subjects_page(record, extras)

    if request.method == "POST":
        entries = []
        seen_ids = set()
        existing_subjects = {subject.id: subject for subject in record.subjects}

        for i in range(1, 13):
            name = request.form.get(f"name_{i}", "").strip()
            vertical = request.form.get(f"vertical_{i}", "V1").strip()
            subject_id = request.form.get(f"subject_id_{i}", "").strip()
            subject = None

            if subject_id:
                try:
                    subject_id = int(subject_id)
                except ValueError:
                    flash("Invalid subject entry.", "error")
                    return redirect(url_for("subjects", sac_id=record.id))

                subject = existing_subjects.get(subject_id)
                if not subject or subject_id in seen_ids:
                    flash("Invalid subject entry.", "error")
                    return redirect(url_for("subjects", sac_id=record.id))
                seen_ids.add(subject_id)

            if name and vertical not in VERTICALS:
                flash("Choose a valid subject vertical.", "error")
                return redirect(url_for("subjects", sac_id=record.id))

            entries.append(
                (
                    subject,
                    name,
                    vertical,
                    request.form.get(f"course_{i}", "").strip(),
                    request.form.get(f"credits_{i}", "").strip(),
                )
            )

        for subject, name, vertical, course_code, credits in entries:
            if not name:
                if subject:
                    db.session.delete(subject)
                continue

            if not subject:
                subject = StudentSubject(
                    sac_id=record.id,
                    vertical=vertical,
                    name=name,
                )
                db.session.add(subject)

            subject.vertical = vertical
            subject.name = name
            subject.course_code = course_code
            subject.credits = credits

        db.session.commit()
        flash("Subject entries saved.", "success")
        return redirect(url_for("sac_preview", sac_id=record.id))

    return render_template(
        "subjects.html",
        record=record,
        syllabus_pending=True,
        student=student,
    )


def record_class(record):
    """Faculty and class a card belongs to (its snapshot, else the student's profile)."""
    student = record.student
    return (
        record.faculty or (student.faculty if student else "") or "",
        record.class_name or (student.class_name if student else "") or "",
    )


def active_class_subjects(faculty, class_name, semester):
    """Active subjects the class teacher set for this exact faculty, class and semester."""
    if not (faculty and class_name and semester) or semester not in class_semesters(class_name):
        return []
    return ClassSubject.query.filter_by(
        faculty=faculty, class_name=class_name, semester=semester, is_active=True,
    ).order_by(ClassSubject.sort_order, ClassSubject.id).all()


def save_card_subjects(record, official=(), extras=()):
    """Replace a card's subjects with a snapshot of official and class subjects.

    The card keeps its own copy of name, course code and credits, so later catalogue
    changes never alter a saved, submitted or approved card.
    """
    for subject in list(record.subjects):
        db.session.delete(subject)
    db.session.flush()
    for catalog in official:
        db.session.add(StudentSubject(
            sac_id=record.id,
            vertical=catalog.category or "",
            name=catalog.name,
            basket_title=catalog.category or "",
            course_code=catalog.course_code or "",
            credits=catalog.credits or "",
            catalog_subject_id=catalog.id,
            subject_type=catalog.subject_type,
        ))
    for class_subject in extras:
        db.session.add(StudentSubject(
            sac_id=record.id,
            vertical="",
            name=class_subject.subject_name,
            basket_title="",
            course_code=class_subject.course_code or "",
            credits=class_subject.credits or "",
            class_subject_id=class_subject.id,
            subject_type="Compulsory",
        ))
    db.session.flush()
    db.session.expire(record, ["subjects"])


def copy_class_subjects(record, class_subjects):
    """Replace a card's subjects with a copy of the class list (name, code and credits)."""
    if not class_subjects:
        return False
    save_card_subjects(record, (), class_subjects)
    return True


def card_needs_elective_choice(record):
    faculty, class_name = record_class(record)
    offering = syllabus_offering(
        faculty, class_name, record.semester, record.academic_year, record_specialisation(record)
    )
    return bool(offering and offering["groups"])


def fill_card_subjects(record):
    """Give a card its semester's subjects automatically when no choice is needed.

    Returns False when the official syllabus has elective groups: the student then
    picks the electives on the subjects page.
    """
    faculty, class_name = record_class(record)
    offering = syllabus_offering(
        faculty, class_name, record.semester, record.academic_year, record_specialisation(record)
    )
    extras = additional_class_subjects(faculty, class_name, record.semester, offering)
    if offering and offering["groups"]:
        return False
    if offering:
        save_card_subjects(record, offering["compulsory"], extras)
        return True
    return copy_class_subjects(record, extras)


def subject_signature(items):
    return [
        ((name or "").strip().lower(), (code or "").strip().lower(), (credits or "").strip())
        for name, code, credits in items
    ]


def class_subjects_page(record, class_list):
    """Subjects fetched automatically from the class teacher's list for this semester."""
    if request.method == "POST":
        copy_class_subjects(record, class_list)
        db.session.commit()
        flash("Subjects saved from your class subject list.", "success")
        return redirect(url_for("sac_preview", sac_id=record.id))
    saved = subject_signature((s.name, s.course_code, s.credits) for s in record.subjects)
    current = subject_signature((s.subject_name, s.course_code, s.credits) for s in class_list)
    total_credits = sum(
        float(subject.credits) for subject in class_list
        if re.fullmatch(r"\d+(\.\d+)?", subject.credits or "")
    )
    return render_template(
        "subjects_class.html",
        record=record,
        class_list=class_list,
        list_changed=bool(saved) and saved != current,
        already_saved=bool(saved) and saved == current,
        total_credits=total_credits,
    )


def catalog_subjects_page(record, offering, extras=()):
    """Official-syllabus subject selection: compulsory subjects plus elective choices."""
    saved_ids = {
        subject.catalog_subject_id for subject in record.subjects if subject.catalog_subject_id
    }
    selected_keys = {
        option["key"]
        for group in offering["groups"]
        for option in group["options"]
        if any(subject.id in saved_ids for subject in option["subjects"])
    }
    errors = {}
    if request.method == "POST":
        chosen = {}
        for group in offering["groups"]:
            allowed = {option["key"]: option for option in group["options"]}
            picked_options = []
            for value in request.form.getlist(f"group_{group['key']}"):
                if value in allowed and allowed[value] not in picked_options:
                    picked_options.append(allowed[value])
            picked = [subject for option in picked_options for subject in option["subjects"]]
            if len(picked_options) != group["choose"]:
                errors[group["key"]] = (
                    f"Select exactly one subject from {group['title']}."
                    if group["choose"] == 1
                    else f"Select exactly {group['choose']} subjects from {group['title']}."
                )
            chosen[group["key"]] = picked
        if not errors:
            final = list(offering["compulsory"]) + [
                subject for group in offering["groups"] for subject in chosen[group["key"]]
            ]
            save_card_subjects(record, final, extras)
            db.session.commit()
            flash("Subjects saved from the official syllabus.", "success")
            return redirect(url_for("sac_preview", sac_id=record.id))
        selected_keys = {
            value
            for group in offering["groups"]
            for value in request.form.getlist(f"group_{group['key']}")
        }
    total_credits = sum(
        float(credits) for credits in
        [subject.credits for subject in offering["compulsory"]] + [subject.credits for subject in extras]
        if re.fullmatch(r"\d+(\.\d+)?", credits or "")
    )
    return render_template(
        "subjects_catalog.html",
        record=record,
        offering=offering,
        extras=extras,
        subject_source=class_subject_source,
        selected_keys=selected_keys,
        errors=errors,
        compulsory_credits=total_credits,
    ), (400 if errors else 200)


@app.route("/api/syllabus")
def syllabus_api():
    """Subjects offered for a faculty, class, semester and academic year (for live previews)."""
    if not login_required():
        abort(401)
    faculty = request.args.get("faculty", "")
    class_name = request.args.get("class_name", "")
    semester = request.args.get("semester", "")
    academic_year = request.args.get("academic_year", "")
    specialisation = request.args.get("specialisation", "").strip() or None
    if faculty != BSC_FACULTY:
        specialisation = None
    offering = syllabus_offering(faculty, class_name, semester, academic_year, specialisation)
    extras = additional_class_subjects(faculty, class_name, semester, offering)
    extra_dicts = [
        {"name": subject.subject_name, "course_code": subject.course_code,
         "credits": subject.credits, "source": class_subject_source(subject)}
        for subject in extras
    ]
    if not offering and extras:
        return jsonify({"status": "class", "subjects": extra_dicts})
    if not offering:
        return jsonify({"status": "pending", "message": "Pending Syllabus Verification"})

    def as_dict(subject):
        return {
            "id": subject.id, "name": subject.name, "course_code": subject.course_code,
            "credits": subject.credits, "category": subject.category,
        }
    return jsonify({
        "status": "published",
        "pattern": offering["pattern"].name,
        "compulsory": [as_dict(subject) for subject in offering["compulsory"]],
        "additional": extra_dicts,
        "groups": [
            {"title": group["title"], "choose": group["choose"],
             "options": [
                 {"label": option["label"], "subjects": [as_dict(s) for s in option["subjects"]]}
                 for option in group["options"]
             ]}
            for group in offering["groups"]
        ],
    })


# --------------------------------------------------
# SAC preview, submission and printing
# --------------------------------------------------

@app.route("/sac/<int:sac_id>/preview")
def sac_preview(sac_id):
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    record = db.session.get(SACRecord, sac_id)

    if not can_access_record(user, record):
        flash("Record not found or access denied.", "error")
        return redirect(url_for("profile"))

    return render_template("sac_preview.html", record=record)


@app.route("/sac/<int:sac_id>/status")
def sac_status(sac_id):
    user = login_required()
    if not user:
        return jsonify({"error": "Authentication required."}), 401

    record = db.session.get(SACRecord, sac_id)
    if not can_access_record(user, record):
        return jsonify({"error": "Record not found."}), 404

    return jsonify({
        "status": record.status,
        "label": STATUS_LABELS.get(record.status, record.status),
        "remarks": record.remarks or "",
        "submitted_at": format_status_datetime(
            record.submitted_at
            or (record.created_at if record.status != "Draft" else None)
        ),
        "approved_at": format_status_datetime(
            record.approved_at
            or (record.teacher_approved_at if record.status == "Teacher Approved" else None)
        ),
        "rejected_at": format_status_datetime(record.rejected_at),
        "rejected_by": (
            record.rejected_by.username if record.rejected_by else ""
        ),
    })


@app.route("/sac/<int:sac_id>/submit", methods=["POST"])
def submit_sac(sac_id):
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    record = db.session.get(SACRecord, sac_id)

    if (
        user.role != "student"
        or not user.student
        or not record
        or record.student_id != user.student.id
    ):
        flash("Record not found or access denied.", "error")
        return redirect(url_for("profile"))

    if record.status not in {"Draft", "Correction Required", "Rejected"}:
        flash("This application cannot be resubmitted in its current status.", "error")
        return redirect(url_for("profile"))

    profile_errors = validate_profile_values(
        profile_form_values(user.student),
        student_has_photo(user.student),
        require_photo=True,
        student=user.student,
    )
    if profile_errors:
        flash("Complete the highlighted personal information and upload a photo first.", "error")
        return redirect(url_for("profile", complete="1"))

    academic_errors = record_academic_errors(record)
    if academic_errors:
        flash("Complete the highlighted academic information before submitting.", "error")
        return redirect(url_for("edit_sac", sac_id=record.id, complete="1"))

    if not record.subjects and not fill_card_subjects(record) and card_needs_elective_choice(record):
        flash("Choose your elective subjects before submitting.", "error")
        return redirect(url_for("subjects", sac_id=record.id))
    if not record.faculty or not record.class_name:
        record.faculty, record.class_name = record_class(record)
    record.status = "Submitted"
    record.approved_by_id = None
    record.approved_at = None
    record.submitted_at = datetime.now(timezone.utc)
    db.session.commit()

    flash("SAC submitted for verification.", "success")
    return redirect(url_for("profile"))


@app.route("/sac/<int:sac_id>/download")
@app.route("/download-sample-sac/<int:sac_id>")
def download_sac(sac_id):
    user = login_required()
    if not user:
        return redirect(url_for("login"))

    record = db.session.get(SACRecord, sac_id)

    if not can_access_record(user, record):
        return redirect(url_for("profile"))

    buffer = BytesIO()
    styles = getSampleStyleSheet()
    styles["Title"].alignment = TA_CENTER
    styles["Title"].textColor = colors.HexColor("#174f35")
    styles["Heading2"].textColor = colors.HexColor("#174f35")
    styles["Heading3"].textColor = colors.HexColor("#174f35")
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=28,
        leftMargin=28,
        topMargin=24,
        bottomMargin=28,
        title=f"SAC Card - {record.student.name or 'Student'}",
    )
    story = []
    student = record.student

    logo_path = os.path.join(BASE_DIR, "static", "images", "college_logo.png")
    logo = RLImage(logo_path, width=82, height=82) if os.path.isfile(logo_path) else Paragraph("", styles["Normal"])
    header_text = [
        Paragraph(TRUST_NAME, ParagraphStyle(name="Trust", parent=styles["Normal"], fontSize=8, alignment=TA_CENTER)),
        Paragraph(COLLEGE, ParagraphStyle(name="College", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=15, leading=18, alignment=TA_CENTER)),
        Paragraph(ADDRESS, ParagraphStyle(name="Address", parent=styles["Normal"], fontSize=8, alignment=TA_CENTER)),
        Spacer(1, 4),
        Paragraph("STUDENT ACADEMIC CARD / SAC MEMBERSHIP CARD",
                  ParagraphStyle(name="CardTitle", parent=styles["Heading2"], fontSize=12, alignment=TA_CENTER)),
    ]
    header = Table([[logo, header_text]], colWidths=[92, 395], hAlign="CENTER")
    header.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#174f35")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f7faf8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(header)
    story.append(Spacer(1, 8))

    photo_filename = student_photo_filename(student) or record.student_photo
    photo = None
    if photo_filename:
        photo_path = stored_file_source(photo_filename)
        if photo_path is not None:
            with PILImage.open(photo_path) as pil_image:
                width, height = pil_image.size
            if hasattr(photo_path, "seek"):
                photo_path.seek(0)
            target_w, target_h = 82, 104
            scale = min(target_w / width, target_h / height)
            photo = RLImage(photo_path, width=width * scale, height=height * scale)
    if photo is None:
        photo = Paragraph("Photo", ParagraphStyle(name="PhotoPlaceholder", parent=styles["Normal"], alignment=TA_CENTER))

    card_no = f"SAC-{record.academic_year.replace('-', '')}-{record.id:05d}"
    personal_pairs = [
        ("SAC Card Number", card_no),
        ("Student Full Name", student.name or "-"),
        ("Marathi Name", student.devanagari_name or "-"),
        ("Father Name", student.father_name or "-"),
        ("Mother Name", student.mother_name or "-"),
        ("Date of Birth", student.date_of_birth or "-"),
        ("Gender", student.gender or "-"),
        ("Email", student.user.email or "-"),
        ("Mobile Number", student.mobile or "-"),
        ("Address", student.address or "-"),
    ]
    personal_rows = []
    for label, value in personal_pairs:
        personal_rows.append([
            Paragraph(label, ParagraphStyle(name="Label", parent=styles["Normal"], fontName="Helvetica-Bold", textColor=colors.HexColor("#174f35"), fontSize=8)),
            sac_pdf_value_paragraph(value, styles, fontSize=9),
        ])
    personal_table = Table(personal_rows, colWidths=[112, 278], repeatRows=0)
    personal_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#a9b9af")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf4f0")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    photo_cell = Table([
        [photo],
        [Paragraph("STUDENT PHOTOGRAPH", ParagraphStyle(name="PhotoCaption", parent=styles["Normal"], fontSize=7, alignment=TA_CENTER))],
    ], colWidths=[96], rowHeights=[112, 18])
    photo_cell.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, 0), 1, colors.HexColor("#174f35")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    profile_section = Table([[personal_table, photo_cell]], colWidths=[405, 108])
    profile_section.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))
    story.append(profile_section)
    story.append(Spacer(1, 8))

    story.append(Paragraph("Academic Information", styles["Heading2"]))
    academic_pairs = [
        ("College", COLLEGE),
        ("Faculty / Stream", record.faculty or student.faculty or "-"),
        ("Course Name", record.course_name or student.faculty or "-"),
        ("Class / Academic Year", record.class_name or student.class_name or "-"),
        ("Semester", semester_label(record.semester)),
        ("Roll Number", student.roll_no or "-"),
        ("SPPU PRN", student.prn or "-"),
        ("Academic Year", record.academic_year),
        ("Previous Semester Result", previous_result_label(record.pass_status) or "-"),
    ]
    academic_rows = []
    for index in range(0, len(academic_pairs), 2):
        left = academic_pairs[index]
        right = academic_pairs[index + 1] if index + 1 < len(academic_pairs) else ("", "")
        academic_rows.append([
            Paragraph(left[0], styles["Normal"]),
            sac_pdf_value_paragraph(left[1], styles),
            Paragraph(right[0], styles["Normal"]),
            sac_pdf_value_paragraph(right[1], styles),
        ])
    academic_table = Table(academic_rows, colWidths=[82, 180, 82, 180])
    academic_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#a9b9af")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fbfcfb")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#174f35")),
        ("TEXTCOLOR", (2, 0), (2, -1), colors.HexColor("#174f35")),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(academic_table)
    story.append(Spacer(1, 8))

    story.append(Paragraph("Academic Performance", styles["Heading2"]))
    performance_rows = [
        ["SGPA", "CGPA", "Percentage", "Grade"],
        [
            sac_pdf_table_value(value, styles)
            for value in (
                record.sgpa or record.cgpa_sgpa or "-",
                record.cgpa or "-",
                record.percentage or "-",
                record.grade or "-",
            )
        ],
    ]
    performance = Table(performance_rows, colWidths=[130] * 4)
    performance.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#174f35")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#174f35")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(performance)
    story.append(Spacer(1, 8))

    story.append(Paragraph("Scholarship, Hostel &amp; Activities", styles["Heading2"]))
    other_pairs = [
        ("Category", record.category or "-"),
        ("Scholarship Applied", record.scholarship_applied or "-"),
        ("Scholarship Scheme", record.scholarship_type or "-"),
        ("Scheme Department", record.scholarship_department or "-"),
        ("Hostel / Residence", record.hostel_type or "-"),
        ("Hostel Name / Room", record.hostel_name_room or "-"),
        ("NSS / NCC / Earn &amp; Learn / Clubs", record.activities or "-"),
        ("", ""),
    ]
    other_rows = []
    for index in range(0, len(other_pairs), 2):
        left, right = other_pairs[index], other_pairs[index + 1]
        other_rows.append([
            Paragraph(left[0], styles["Normal"]),
            sac_pdf_value_paragraph(html_escape(str(left[1])), styles),
            Paragraph(right[0], styles["Normal"]),
            sac_pdf_value_paragraph(html_escape(str(right[1])), styles),
        ])
    other_table = Table(other_rows, colWidths=[82, 180, 82, 180])
    other_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#a9b9af")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fbfcfb")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#174f35")),
        ("TEXTCOLOR", (2, 0), (2, -1), colors.HexColor("#174f35")),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(other_table)
    story.append(Spacer(1, 8))

    story.append(Paragraph("Subject Details", styles["Heading2"]))
    subject_rows = [[
        Paragraph("Sr.", styles["Normal"]),
        Paragraph("Course Code", styles["Normal"]),
        Paragraph("Subject Name", styles["Normal"]),
        Paragraph("Credits", styles["Normal"]),
    ]]
    total_credits = 0.0
    for index, subject in enumerate(record.subjects, start=1):
        name = subject.name or "-"
        if subject.subject_type == "Optional":
            name = f"{name} (Optional)"
        subject_rows.append([
            str(index),
            sac_pdf_table_value(subject.course_code or subject.code or "-", styles),
            sac_pdf_value_paragraph(name, styles, fontSize=8, leading=10),
            subject.credits or "-",
        ])
        if re.fullmatch(r"\d+(\.\d+)?", subject.credits or ""):
            total_credits += float(subject.credits)
    if len(subject_rows) == 1:
        subject_rows.append(["-", "-", "No subject data available", "-"])
    elif total_credits:
        subject_rows.append(["", "", Paragraph("<b>Total credits</b>", styles["Normal"]),
                             f"{total_credits:g}"])
    subject_table = LongTable(subject_rows, colWidths=[30, 110, 300, 54], repeatRows=1)
    subject_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#174f35")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#91a59a")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f7f5")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (0, 1), (0, -1), "CENTER"),
        ("ALIGN", (3, 1), (3, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(subject_table)
    story.append(Spacer(1, 10))

    signature = None
    if record.student_signature:
        signature_path = stored_file_source(record.student_signature)
        if signature_path is not None:
            with PILImage.open(signature_path) as pil_image:
                width, height = pil_image.size
            if hasattr(signature_path, "seek"):
                signature_path.seek(0)
            scale = min(120 / width, 42 / height)
            signature = RLImage(signature_path, width=width * scale, height=height * scale)
    approval_text = STATUS_LABELS.get(record.status, record.status)
    if record.status == "Approved":
        approval_text = "Final Approved by Administrator"
    elif record.status == "Teacher Approved":
        approval_text = "Approved by Teacher - Pending Final Approval"
    signature_table = Table([
        [Paragraph("Student Signature", styles["Normal"]), Paragraph("Approval Status", styles["Normal"])],
        [signature or Paragraph("-", styles["Normal"]), Paragraph(approval_text, styles["Normal"])],
    ], colWidths=[260, 260])
    signature_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#174f35")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#edf4f0")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(signature_table)

    document.build(story)
    pdf = buffer.getvalue()
    buffer.close()
    kind = "final" if record.status == "Approved" else "provisional"
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="SAC-{kind}-{record.id}.pdf"'
        },
    )


# --------------------------------------------------
# Admin dashboard and SAC verification
# --------------------------------------------------

@app.route("/admin")
def admin_dashboard():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())

    if user.role != "admin":
        abort(403)

    return render_admin_applications("all")


TEACHER_DASHBOARD_STATUSES = {
    "submitted": "All submitted", "pending": "Pending", "approved": "Approved",
    "rejected": "Rejected", "correction": "Correction required",
    "all": "All", "draft": "Draft", "none": "No application",
}
TEACHER_SUBMITTED_DASHBOARD_STATUSES = {
    "submitted": "All submitted", "pending": "Pending", "approved": "Approved",
    "rejected": "Rejected", "correction": "Correction required",
}


@app.route("/teacher/dashboard")
def teacher_dashboard():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if user.role != "teacher":
        abort(403)

    sees_all = staff_sees_all_classes(user)
    available_statuses = TEACHER_DASHBOARD_STATUSES if sees_all else TEACHER_SUBMITTED_DASHBOARD_STATUSES
    default_status = "all" if sees_all else "submitted"
    search = request.args.get("q", "").strip()[:120]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    status = request.args.get("status", default_status).strip().lower()
    if status not in available_statuses:
        status = default_status
    selected_faculty = request.args.get("faculty", "").strip() if sees_all else ""
    if selected_faculty not in FACULTIES:
        selected_faculty = ""
    selected_class = request.args.get("class_name", "").strip() if sees_all else ""
    if selected_class not in FACULTY_CLASSES.get(selected_faculty, ()) and not (
        not selected_faculty and any(selected_class in classes for classes in FACULTY_CLASSES.values())
    ):
        selected_class = ""
    if sees_all:
        semester_options = list(SEMESTERS)
    else:
        semester_options = list(class_semesters(user.assigned_class_name))
    selected_semester = request.args.get("semester", "").strip()
    if selected_semester not in semester_options:
        selected_semester = ""
    selected_year = request.args.get("academic_year", "").strip()[:20]

    # Class scope comes from the teacher's account (session), never from the URL.
    students = staff_assignment_filter(
        Student.query.join(User, Student.user_id == User.id), user
    ).filter(Student.is_deleted.is_(False))
    if selected_faculty:
        students = students.filter(Student.faculty == selected_faculty)
    if selected_class:
        students = students.filter(Student.class_name == selected_class)

    record_conditions = [SACRecord.is_archived.is_(False)]
    assigned_year = (user.assigned_academic_year or "").strip()
    if assigned_year:
        record_conditions.append(SACRecord.academic_year == assigned_year)
        students = students.filter(Student.sac_records.any(SACRecord.academic_year == assigned_year))
    if selected_year:
        record_conditions.append(SACRecord.academic_year == selected_year)
    if selected_semester:
        record_conditions.append(SACRecord.semester == selected_semester)
    scope_record_conditions = list(record_conditions)
    if status in TEACHER_STATUS_FILTERS:
        record_conditions.append(SACRecord.status.in_(TEACHER_STATUS_FILTERS[status]))
    elif not sees_all:
        record_conditions.append(SACRecord.status.in_(SUBMITTED_SAC_STATUSES))

    if status == "none" and sees_all:
        students = students.filter(~Student.sac_records.any(db.and_(*record_conditions)))
    elif len(record_conditions) > 1:
        students = students.filter(Student.sac_records.any(db.and_(*record_conditions)))
    if search:
        term = f"%{search}%"
        students = students.filter(or_(
            Student.name.ilike(term),
            User.email.ilike(term),
            Student.prn.ilike(term),
            Student.roll_no.ilike(term),
        ))
    pagination = students.order_by(Student.name, Student.id).paginate(
        page=page, per_page=20, error_out=False
    )

    student_ids = [student.id for student in pagination.items]
    latest_records = {}
    approved_student_ids = set()
    if student_ids:
        if status == "none" and sees_all:
            matching = []
        else:
            matching = SACRecord.query.filter(
                SACRecord.student_id.in_(student_ids), *record_conditions
            ).order_by(SACRecord.created_at.desc().nulls_last(), SACRecord.id.desc()).all()
        for record in matching:
            latest_records.setdefault(record.student_id, record)
        approved_student_ids = {
            student_id for (student_id,) in db.session.query(SACRecord.student_id).filter(
                SACRecord.student_id.in_(student_ids), SACRecord.status == "Approved"
            )
        }

    scope_students = staff_assignment_filter(Student.query, user).filter(Student.is_deleted.is_(False))
    scope_records = staff_assignment_filter(
        SACRecord.query.join(Student, SACRecord.student_id == Student.id), user
    ).filter(Student.is_deleted.is_(False), *scope_record_conditions)
    if selected_faculty:
        scope_students = scope_students.filter(Student.faculty == selected_faculty)
        scope_records = scope_records.filter(Student.faculty == selected_faculty)
    if selected_class:
        scope_students = scope_students.filter(Student.class_name == selected_class)
        scope_records = scope_records.filter(Student.class_name == selected_class)
    stats = {
        "students": scope_students.count(),
        "submitted": scope_records.filter(SACRecord.status.in_(SUBMITTED_SAC_STATUSES)).count(),
        "pending": scope_records.filter(SACRecord.status.in_(TEACHER_STATUS_FILTERS["pending"])).count(),
        "approved": scope_records.filter(SACRecord.status.in_(TEACHER_STATUS_FILTERS["approved"])).count(),
        "rejected": scope_records.filter(SACRecord.status.in_(TEACHER_STATUS_FILTERS["rejected"])).count(),
    }
    academic_years = [
        year for (year,) in staff_assignment_filter(
            db.session.query(SACRecord.academic_year).join(Student, SACRecord.student_id == Student.id), user
        ).filter(Student.is_deleted.is_(False)).distinct().order_by(SACRecord.academic_year.desc()).all()
        if year
    ]
    filter_args = {
        "q": search, "status": status, "semester": selected_semester,
        "academic_year": selected_year, "faculty": selected_faculty, "class_name": selected_class,
    }
    return render_template(
        "teacher_dashboard.html",
        pagination=pagination,
        latest_records=latest_records,
        approved_student_ids=approved_student_ids,
        search=search,
        stats=stats,
        sees_all=sees_all,
        status_options=available_statuses,
        selected_status=status,
        semester_options=semester_options,
        selected_semester=selected_semester,
        academic_years=academic_years,
        selected_year=selected_year,
        selected_faculty=selected_faculty,
        selected_class=selected_class,
        filter_args={key: value for key, value in filter_args.items() if value and value != default_status},
    )


@app.route("/teacher/students/<int:student_id>/delete", methods=["POST"])
def delete_student_profile(student_id):
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if user.role != "teacher":
        abort(403)

    student = db.session.get(Student, student_id)
    if not student or student.is_deleted or not staff_can_access_student(user, student):
        abort(404)

    reason = request.form.get("deletion_reason", "").strip()
    note = request.form.get("deletion_note", "").strip()
    if reason not in STUDENT_DELETION_REASONS:
        flash("Choose a valid reason before deleting this profile.", "error")
        return redirect(url_for("teacher_dashboard"))
    if reason == "Other" and not note:
        flash("Enter a reason when selecting Other.", "error")
        return redirect(url_for("teacher_dashboard"))
    if len(note) > 1000:
        flash("The deletion note must be 1,000 characters or fewer.", "error")
        return redirect(url_for("teacher_dashboard"))

    records = SACRecord.query.filter_by(student_id=student.id).all()
    has_approved_card = any(record.status == "Approved" for record in records)
    if has_approved_card and request.form.get("confirm_approved") != "yes":
        flash("Confirm the approved SAC card deletion before continuing.", "error")
        return redirect(url_for("teacher_dashboard"))

    now = datetime.now(timezone.utc)
    student.is_deleted = True
    student.deleted_at = now
    student.deleted_by_id = user.id
    student.deletion_reason = reason
    student.deletion_note = note if reason == "Other" else None
    student.user.is_active = False

    db.session.add(StudentDeletionLog(
        student_id=student.id,
        student_name=student.name or student.user.username,
        student_email=student.user.email,
        student_prn=student.prn,
        faculty=student.faculty or "",
        class_name=student.class_name or "",
        teacher_id=user.id,
        teacher_username=user.username,
        deletion_reason=reason,
        deletion_note=note if reason == "Other" else None,
        deleted_at=now,
        sac_record_count=len(records),
        sac_card_statuses=", ".join(record.status for record in records),
        had_photo=bool(student.photo_filename or any(record.student_photo for record in records)),
        had_signature=any(record.student_signature for record in records),
        related_subject_count=sum(len(record.subjects) for record in records),
    ))
    db.session.commit()
    flash("Student profile was archived and removed from active records.", "success")
    return redirect(url_for("teacher_dashboard"))


def application_list_filters():
    """Read and sanitise the list filters shared by the table and its exports."""
    status_filter = request.args.get("status", "all").lower()
    if status_filter not in APPLICATION_FILTERS:
        abort(400)
    selected_semester = request.args.get("semester", "").strip()
    if selected_semester and selected_semester not in SEMESTERS:
        selected_semester = ""
    return {
        "status": status_filter,
        "search": request.args.get("q", "").strip()[:120],
        "academic_year": request.args.get("academic_year", "").strip()[:20],
        "semester": selected_semester,
    }


def application_list_query(staff, filters):
    """Student/application rows visible to this staff member for the given filters."""
    status_filter = filters["status"]
    query = (
        db.session.query(Student, SACRecord)
        .join(User, Student.user_id == User.id)
        .outerjoin(SACRecord, SACRecord.student_id == Student.id)
        .filter(Student.is_deleted.is_(False))
    )
    assigned_year = (getattr(staff, "assigned_academic_year", None) or "").strip()
    query = staff_assignment_filter(query, staff)
    if status_filter == "archived":
        query = query.filter(SACRecord.is_archived.is_(True))
    else:
        query = query.filter(or_(
            SACRecord.id.is_(None),
            SACRecord.is_archived.is_(False),
        ))
    if assigned_year:
        query = query.filter(SACRecord.academic_year == assigned_year)
    if filters["academic_year"]:
        query = query.filter(SACRecord.academic_year == filters["academic_year"])
    if filters["semester"]:
        query = query.filter(SACRecord.semester == filters["semester"])
    if status_filter_values(staff, status_filter):
        query = query.filter(SACRecord.status.in_(status_filter_values(staff, status_filter)))
    if filters["search"]:
        term = f"%{filters['search']}%"
        query = query.filter(or_(
            Student.name.ilike(term),
            User.email.ilike(term),
            Student.faculty.ilike(term),
            Student.class_name.ilike(term),
            Student.roll_no.ilike(term),
            Student.prn.ilike(term),
        ))
    return query.order_by(
        SACRecord.created_at.desc().nulls_last(),
        Student.id.desc(),
    )


def render_admin_applications(status_filter):
    if status_filter not in APPLICATION_FILTERS:
        abort(400)

    filters = application_list_filters()
    filters["status"] = status_filter
    search = filters["search"]
    selected_academic_year = filters["academic_year"]
    selected_semester = filters["semester"]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    staff = current_user()
    assigned_year = (getattr(staff, "assigned_academic_year", None) or "").strip()
    pagination = application_list_query(staff, filters).paginate(
        page=page, per_page=20, error_out=False
    )
    scoped_students = staff_assignment_filter(Student.query, staff).filter(
        Student.is_deleted.is_(False)
    )
    scoped_records = staff_assignment_filter(
        SACRecord.query.join(Student), staff
    ).filter(Student.is_deleted.is_(False))
    if assigned_year:
        scoped_records = scoped_records.filter(SACRecord.academic_year == assigned_year)
    archived_count = scoped_records.filter(SACRecord.is_archived.is_(True)).count()
    scoped_records = scoped_records.filter(SACRecord.is_archived.is_(False))
    available_years = [
        year for (year,) in scoped_records.with_entities(
            SACRecord.academic_year
        ).distinct().order_by(SACRecord.academic_year).all()
        if year
    ]
    existing_semesters = {
        semester for (semester,) in scoped_records.with_entities(
            SACRecord.semester
        ).distinct().all()
        if semester
    }
    semester_options = [
        semester for semester in SEMESTERS if semester in existing_semesters
    ]
    semester_options.extend(sorted(existing_semesters.difference(SEMESTERS)))
    if not semester_options:
        semester_options = list(SEMESTERS)

    if selected_academic_year:
        scoped_records = scoped_records.filter(
            SACRecord.academic_year == selected_academic_year
        )
    if selected_semester:
        scoped_records = scoped_records.filter(
            SACRecord.semester == selected_semester
        )
    stats = {
        "students": scoped_students.count(),
        "applications": scoped_records.count(),
        "pending": scoped_records.filter(SACRecord.status.in_(status_filter_values(staff, "pending"))).count(),
        "approved": scoped_records.filter(SACRecord.status.in_(status_filter_values(staff, "approved"))).count(),
        "rejected": scoped_records.filter(SACRecord.status.in_(status_filter_values(staff, "rejected"))).count(),
        "archived": archived_count,
    }
    return render_template(
        "admin_dashboard.html",
        pagination=pagination,
        stats=stats,
        search=search,
        selected_status=status_filter,
        academic_years=available_years,
        selected_academic_year=selected_academic_year,
        semesters=semester_options,
        selected_semester=selected_semester,
    )


@app.route("/admin/applications")
def admin_applications():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)
    status_filter = request.args.get("status", "all").lower()
    return render_admin_applications(status_filter)


def sac_card_id(record):
    if not record:
        return ""
    return f"SAC-{(record.academic_year or '').replace('-', '')}-{record.id:05d}"


def format_export_datetime(value):
    return value.strftime("%d-%m-%Y %H:%M") if value else ""


def safe_spreadsheet_value(value):
    """Prevent spreadsheet formula injection from user-entered text."""
    if value is None:
        return ""
    text_value = str(value)
    if text_value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text_value
    return text_value


def application_export_rows(staff, filters):
    rows = []
    for index, (student, record) in enumerate(
        application_list_query(staff, filters).all(), start=1
    ):
        if record:
            if record.status == "Approved":
                reviewed_at, reviewed_by = record.approved_at, record.approved_by
            elif record.status == "Rejected":
                reviewed_at, reviewed_by = record.rejected_at, record.rejected_by
            elif record.status == "Teacher Approved":
                reviewed_at, reviewed_by = record.teacher_approved_at, record.teacher_approved_by
            else:
                reviewed_at, reviewed_by = None, None
            status = STATUS_LABELS.get(record.status, record.status)
        else:
            reviewed_at, reviewed_by, status = None, None, "No application"
        rows.append({
            "sr": index,
            "card_id": sac_card_id(record),
            "name": student.name or student.user.username,
            "marathi_name": student.devanagari_name or "",
            "email": student.user.email or "",
            "mobile": student.mobile or "",
            "faculty": student.faculty or "",
            "class_name": student.class_name or "",
            "roll_no": student.roll_no or "",
            "prn": student.prn or "",
            "academic_year": record.academic_year if record else "",
            "semester": record.semester if record else "",
            "category": record.category if record else "",
            "status": status,
            "submitted": format_export_datetime(record.submitted_at if record else None),
            "reviewed": format_export_datetime(reviewed_at),
            "reviewed_by": reviewed_by.username if reviewed_by else "",
            "remarks": (record.remarks or "") if record else "",
            "archived": "Yes" if record and record.is_archived else "No",
        })
    return rows


APPLICATION_EXPORT_COLUMNS = (
    ("sr", "Sr. No.", 8),
    ("card_id", "Card ID", 20),
    ("name", "Student Name", 28),
    ("marathi_name", "Student Name (Marathi)", 28),
    ("email", "Email ID", 30),
    ("mobile", "Mobile", 14),
    ("faculty", "Faculty", 22),
    ("class_name", "Class", 14),
    ("roll_no", "Roll No.", 10),
    ("prn", "PRN", 16),
    ("academic_year", "Academic Year", 14),
    ("semester", "Semester", 14),
    ("category", "Category", 24),
    ("status", "Status", 20),
    ("submitted", "Submitted On", 18),
    ("reviewed", "Reviewed On", 18),
    ("reviewed_by", "Reviewed By", 16),
    ("remarks", "Remarks", 36),
    ("archived", "Archived", 10),
)


def describe_list_filters(filters):
    parts = [f"Status: {filters['status'].title()}"]
    if filters["academic_year"]:
        parts.append(f"Academic year: {filters['academic_year']}")
    if filters["semester"]:
        parts.append(f"Semester: {filters['semester']}")
    if filters["search"]:
        parts.append(f"Search: {filters['search']}")
    return " | ".join(parts)


def build_excel_report(title, subtitle, columns, rows, staff):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = title[:31]
    navy = "10264A"
    last_column = get_column_letter(len(columns))
    sheet.merge_cells(f"A1:{last_column}1")
    sheet["A1"] = COLLEGE
    sheet["A1"].font = Font(bold=True, size=14, color=navy)
    sheet.merge_cells(f"A2:{last_column}2")
    sheet["A2"] = title
    sheet["A2"].font = Font(bold=True, size=12)
    sheet.merge_cells(f"A3:{last_column}3")
    sheet["A3"] = (
        f"{subtitle}  |  Class: {'All classes' if staff_sees_all_classes(staff) else (staff.assigned_faculty or '-') + ' / ' + (staff.assigned_class_name or '-')}"
        f"  |  Generated by {staff.username} on "
        f"{datetime.now().strftime('%d-%m-%Y %H:%M')}"
    )
    sheet["A3"].font = Font(italic=True, size=9, color="5A6476")

    header_row = 5
    thin = Side(style="thin", color="DCE1E9")
    for column_index, (_, label, width) in enumerate(columns, start=1):
        cell = sheet.cell(row=header_row, column=column_index, value=label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=navy)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin)
        sheet.column_dimensions[get_column_letter(column_index)].width = width
    sheet.row_dimensions[header_row].height = 28

    stripe = PatternFill("solid", fgColor="F4F6FA")
    for row_offset, row in enumerate(rows, start=1):
        excel_row = header_row + row_offset
        for column_index, (key, _, _) in enumerate(columns, start=1):
            value = row[key]
            cell = sheet.cell(
                row=excel_row,
                column=column_index,
                value=value if isinstance(value, int) else safe_spreadsheet_value(value),
            )
            cell.alignment = Alignment(vertical="top", wrap_text=key in {"remarks", "category"})
            cell.border = Border(bottom=thin)
            if row_offset % 2 == 0:
                cell.fill = stripe

    sheet.freeze_panes = sheet.cell(row=header_row + 1, column=3)
    if rows:
        sheet.auto_filter.ref = f"A{header_row}:{last_column}{header_row + len(rows)}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.print_title_rows = f"{header_row}:{header_row}"

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def export_filename(stem, staff, extension):
    class_part = "All-Classes" if staff_sees_all_classes(staff) else re.sub(
        r"[^A-Za-z0-9]+", "-", staff.assigned_class_name or "class"
    ).strip("-")
    return f"{stem}_{class_part}_{datetime.now().strftime('%Y%m%d_%H%M')}.{extension}"


def file_download_response(data, filename, mimetype):
    response = Response(data, mimetype=mimetype)
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    return response


def build_applications_pdf(rows, filters, staff):
    output = BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        leftMargin=28,
        rightMargin=28,
        topMargin=28,
        bottomMargin=30,
        title="SAC Applications Report",
        author=COLLEGE,
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor("#10264A")
    heading = ParagraphStyle("ReportCollege", parent=styles["Title"], fontSize=15, textColor=navy, spaceAfter=2)
    sub = ParagraphStyle("ReportSub", parent=styles["Normal"], fontSize=9, alignment=TA_CENTER, textColor=colors.HexColor("#5A6476"))
    cell_style = ParagraphStyle("ReportCell", parent=styles["Normal"], fontSize=8, leading=10)

    story = [
        Paragraph(COLLEGE, heading),
        Paragraph(ADDRESS, sub),
        Spacer(1, 6),
        Paragraph("<b>SAC Applications Report</b>", ParagraphStyle("ReportTitle", parent=styles["Normal"], fontSize=12, alignment=TA_CENTER, textColor=navy)),
        Paragraph(
            f"{describe_list_filters(filters)} &nbsp;|&nbsp; Class: {'All classes' if staff_sees_all_classes(staff) else (staff.assigned_class_name or '-')}"
            f" &nbsp;|&nbsp; Generated {datetime.now().strftime('%d-%m-%Y %H:%M')} by {staff.username}"
            f" &nbsp;|&nbsp; Records: {len(rows)}",
            sub,
        ),
        Spacer(1, 10),
    ]

    def cell(value):
        text_value = str(value or "-")
        if re.search(r"[ऀ-ॿ]", text_value):
            return sac_pdf_value_paragraph(text_value, styles, fontSize=8, leading=10)
        return Paragraph(
            text_value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"),
            cell_style,
        )

    header = ["Sr.", "Card ID", "Student Name", "Class", "Roll", "Year", "Semester", "Status", "Submitted", "Reviewed", "Remarks"]
    data = [header]
    for row in rows:
        data.append([
            row["sr"], cell(row["card_id"]), cell(row["name"]), cell(row["class_name"]),
            cell(row["roll_no"]), cell(row["academic_year"]), cell(row["semester"]),
            cell(row["status"]), cell(row["submitted"][:10]), cell(row["reviewed"][:10]),
            cell(row["remarks"]),
        ])
    if not rows:
        data.append(["", "No records match these filters."] + [""] * 9)
    table = LongTable(
        data,
        colWidths=[26, 92, 120, 58, 36, 50, 60, 80, 58, 58, 148],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F6FA")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#DCE1E9")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(table)

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#5A6476"))
        canvas.drawString(28, 16, "SAC Management System - computer generated report")
        canvas.drawRightString(doc.pagesize[0] - 28, 16, f"Page {doc.page}")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    output.seek(0)
    return output.getvalue()


@app.route("/admin/applications/export/<export_format>")
def export_applications(export_format):
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)
    if export_format not in {"xlsx", "pdf"}:
        abort(404)
    filters = application_list_filters()
    rows = application_export_rows(user, filters)
    if export_format == "xlsx":
        data = build_excel_report(
            "SAC Applications", describe_list_filters(filters),
            APPLICATION_EXPORT_COLUMNS, rows, user,
        ).getvalue()
        return file_download_response(
            data,
            export_filename("SAC_Applications", user, "xlsx"),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    return file_download_response(
        build_applications_pdf(rows, filters, user),
        export_filename("SAC_Applications", user, "pdf"),
        "application/pdf",
    )


STUDENT_EXPORT_COLUMNS = (
    ("sr", "Sr. No.", 8),
    ("name", "Student Name", 28),
    ("marathi_name", "Student Name (Marathi)", 28),
    ("email", "Email ID", 30),
    ("mobile", "Mobile", 14),
    ("parent_mobile", "Parent Mobile", 14),
    ("gender", "Gender", 10),
    ("date_of_birth", "Date of Birth", 14),
    ("faculty", "Faculty", 22),
    ("class_name", "Class", 14),
    ("roll_no", "Roll No.", 10),
    ("prn", "PRN", 16),
    ("abc_id", "ABC ID", 16),
    ("cards", "SAC Cards", 10),
    ("latest_status", "Latest Card Status", 20),
)


@app.route("/admin/students/export.xlsx")
def export_students():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)
    query = Student.query.join(User, Student.user_id == User.id).filter(
        Student.is_deleted.is_(False)
    )
    query = staff_assignment_filter(query, user)
    search = request.args.get("q", "").strip()[:120]
    if search:
        term = f"%{search}%"
        query = query.filter(or_(
            Student.name.ilike(term), User.email.ilike(term),
            Student.roll_no.ilike(term), Student.prn.ilike(term),
        ))
    rows = []
    for index, student in enumerate(query.order_by(Student.roll_no, Student.name).all(), start=1):
        records = sorted(
            (record for record in student.sac_records if not record.is_archived),
            key=lambda record: (record.created_at or datetime.min, record.id),
        )
        latest = records[-1] if records else None
        rows.append({
            "sr": index,
            "name": student.name or student.user.username,
            "marathi_name": student.devanagari_name or "",
            "email": student.user.email or "",
            "mobile": student.mobile or "",
            "parent_mobile": student.parent_mobile or "",
            "gender": student.gender or "",
            "date_of_birth": student.date_of_birth or "",
            "faculty": student.faculty or "",
            "class_name": student.class_name or "",
            "roll_no": student.roll_no or "",
            "prn": student.prn or "",
            "abc_id": student.abc_id or "",
            "cards": len(records),
            "latest_status": STATUS_LABELS.get(latest.status, latest.status) if latest else "No application",
        })
    data = build_excel_report(
        "Student Records", f"Search: {search}" if search else "All active students",
        STUDENT_EXPORT_COLUMNS, rows, user,
    ).getvalue()
    return file_download_response(
        data,
        export_filename("Student_Records", user, "xlsx"),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def remove_unreferenced_record_images(record):
    """Delete a removed card's private image files unless another record still uses them."""
    for filename in {record.student_photo, record.student_signature}:
        if not filename:
            continue
        still_used = (
            SACRecord.query.filter(
                SACRecord.id != record.id,
                or_(SACRecord.student_photo == filename, SACRecord.student_signature == filename),
            ).first()
            or Student.query.filter(Student.photo_filename == filename).first()
        )
        if not still_used:
            remove_sac_image(filename)


def apply_record_management_action(user, record, action):
    if action == "archive":
        if record.is_archived:
            return False
        record.is_archived = True
        record.archived_at = datetime.now(timezone.utc)
        record.archived_by_id = user.id
    elif action == "restore":
        if not record.is_archived:
            return False
        record.is_archived = False
        record.archived_at = None
        record.archived_by_id = None
    elif action == "delete":
        if not record.is_archived:
            return False
        remove_unreferenced_record_images(record)
        db.session.delete(record)
    else:
        abort(404)
    return True


RECORD_ACTION_MESSAGES = {
    "archive": "{count} SAC card(s) moved to the archive.",
    "restore": "{count} SAC card(s) restored to the active list.",
    "delete": "{count} archived SAC card(s) permanently deleted.",
}


@app.route("/admin/applications/manage", methods=["POST"])
def manage_applications():
    """Archive, restore or permanently delete one or more SAC cards (admin only)."""
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if user.role != "admin":
        abort(403)
    action = request.form.get("action", "")
    if action not in RECORD_ACTION_MESSAGES:
        abort(400)
    if action == "delete" and request.form.get("confirm_delete") != "yes":
        flash("Confirm permanent deletion before continuing.", "error")
        return redirect(url_for("admin_applications", status="archived"))
    record_ids = {
        int(value) for value in request.form.getlist("record_ids") if value.isdigit()
    }
    if not record_ids:
        flash("Select at least one SAC card first.", "warning")
        return redirect(request.referrer or url_for("admin_dashboard"))

    changed = 0
    for record in SACRecord.query.filter(SACRecord.id.in_(record_ids)).all():
        if not staff_can_access_student(user, record.student):
            continue
        if apply_record_management_action(user, record, action):
            changed += 1
    db.session.commit()
    if changed:
        flash(RECORD_ACTION_MESSAGES[action].format(count=changed), "success")
    else:
        flash("No selected SAC cards could be changed.", "warning")
    return redirect(url_for(
        "admin_applications",
        status=request.form.get("status", "all"),
        q=request.form.get("q", ""),
        academic_year=request.form.get("academic_year", ""),
        semester=request.form.get("semester", ""),
    ))


@app.route("/admin/students")
def admin_students():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)

    search = request.args.get("q", "").strip()[:120]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    query = Student.query.join(User, Student.user_id == User.id)
    query = query.filter(Student.is_deleted.is_(False))
    assigned_year = (getattr(user, "assigned_academic_year", None) or "").strip()
    query = staff_assignment_filter(query, user)
    if user.role == "teacher" and not staff_sees_all_classes(user):
        query = query.filter(Student.sac_records.any(db.and_(
            SACRecord.is_archived.is_(False),
            SACRecord.status.in_(SUBMITTED_SAC_STATUSES),
        )))
    if assigned_year:
        query = query.filter(Student.sac_records.any(SACRecord.academic_year == assigned_year))
    if search:
        term = f"%{search}%"
        query = query.filter(or_(
            Student.name.ilike(term),
            User.email.ilike(term),
            Student.faculty.ilike(term),
            Student.class_name.ilike(term),
            Student.roll_no.ilike(term),
        ))
    pagination = query.order_by(Student.name, Student.id).paginate(
        page=page, per_page=20, error_out=False
    )
    student_ids = [student.id for student in pagination.items]
    latest_records = {}
    record_counts = {}
    if student_ids:
        records = SACRecord.query.filter(
            SACRecord.student_id.in_(student_ids)
        ).order_by(
            SACRecord.created_at.desc().nulls_last(),
            SACRecord.id.desc(),
        ).all()
        for record in records:
            latest_records.setdefault(record.student_id, record)
            record_counts[record.student_id] = (
                record_counts.get(record.student_id, 0) + 1
            )

    return render_template(
        "admin_students.html",
        pagination=pagination,
        latest_records=latest_records,
        record_counts=record_counts,
        search=search,
    )


@app.route("/admin/sac/new", methods=["GET", "POST"])
def admin_new_sac():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if user.role != "admin":
        abort(403)

    students = staff_assignment_filter(
        Student.query.join(User, Student.user_id == User.id),
        user,
    ).filter(
        Student.is_deleted.is_(False),
        User.is_active.is_(True),
    ).order_by(Student.name, Student.id).all()
    student_options = {str(student.id): student for student in students}
    assigned_year = (user.assigned_academic_year or "").strip()
    existing_years = {
        year for (year,) in SACRecord.query.join(Student).filter(
            Student.id.in_([student.id for student in students]),
            Student.is_deleted.is_(False),
        ).with_entities(SACRecord.academic_year).distinct().all()
        if year
    }
    academic_year_options = (
        [assigned_year]
        if assigned_year
        else sorted(existing_years | {current_academic_year()}, reverse=True)
    )
    field_errors = {}
    existing_record = None

    raw_student_id = (
        request.form.get("student_id", "").strip()
        if request.method == "POST"
        else request.args.get("student_id", "").strip()
    )
    selected_student = None
    if raw_student_id:
        if not raw_student_id.isdecimal():
            if request.method == "GET":
                abort(404)
            field_errors["student_id"] = "Choose a valid active student."
        else:
            selected_student = student_options.get(raw_student_id)
            if not selected_student:
                abort(404)
    elif request.method == "POST":
        field_errors["student_id"] = "Choose a student."

    if request.method == "POST":
        academic_year = request.form.get("academic_year", "").strip()
        semester = request.form.get("semester", "").strip()
    else:
        latest_record = None
        if selected_student:
            latest_record = SACRecord.query.filter_by(
                student_id=selected_student.id
            ).order_by(
                SACRecord.created_at.desc().nulls_last(),
                SACRecord.id.desc(),
            ).first()
        academic_year = (
            assigned_year
            or (latest_record.academic_year if latest_record else current_academic_year())
        )
        semester = (
            class_semesters(selected_student.class_name) if selected_student else ()
        ) or SAC_CARD_CREATION_SEMESTERS
        semester = semester[0]

    def allowed_semesters(student):
        if student and class_semesters(student.class_name):
            return class_semesters(student.class_name)
        return SEMESTERS if not student else SAC_CARD_CREATION_SEMESTERS

    form_values = {
        "student_id": raw_student_id,
        "academic_year": academic_year,
        "semester": semester,
    }
    if request.method == "POST":
        if not academic_year:
            field_errors["academic_year"] = "Please enter the academic year."
        elif len(academic_year) > 20:
            field_errors["academic_year"] = "Academic year must be 20 characters or fewer."
        elif assigned_year and academic_year != assigned_year:
            field_errors["academic_year"] = (
                f"This account can create cards only for {assigned_year}."
            )
        if semester not in allowed_semesters(selected_student):
            field_errors["semester"] = (
                f"For {selected_student.class_name}, choose "
                + " or ".join(semester_label(item) for item in allowed_semesters(selected_student)) + "."
                if selected_student and class_semesters(selected_student.class_name)
                else "Choose a valid semester."
            )

        if selected_student and not field_errors.get("academic_year") and not field_errors.get("semester"):
            existing_record = existing_sac_card(
                selected_student.id, academic_year, semester
            )
            if existing_record:
                field_errors["card"] = (
                    f"A SAC card for {academic_year} {semester} already exists."
                )

    def render_form(status=200):
        return render_template(
            "admin_new_sac.html",
            students=students,
            form_values=form_values,
            field_errors=field_errors,
            semesters=allowed_semesters(selected_student),
            class_semester_options=class_semester_map(),
            assigned_year=assigned_year,
            academic_year_options=academic_year_options,
            existing_record=existing_record,
        ), status

    if request.method == "POST":
        if field_errors:
            return render_form()

        record = SACRecord(
            student_id=selected_student.id,
            academic_year=academic_year,
            semester=semester,
            course_name=selected_student.faculty or "",
            faculty=selected_student.faculty,
            class_name=selected_student.class_name,
            specialisation=(
                selected_student.specialisation
                if selected_student.faculty == BSC_FACULTY
                else None
            ),
            student_photo=student_photo_filename(selected_student),
        )
        db.session.add(record)
        try:
            db.session.flush()
            fill_card_subjects(record)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            existing_record = existing_sac_card(
                selected_student.id, academic_year, semester
            )
            if existing_record:
                field_errors["card"] = (
                    f"A SAC card for {academic_year} {semester} already exists."
                )
                return render_form()
            app.logger.exception("Could not save the requested SAC card.")
            field_errors["form"] = (
                "The SAC card could not be saved because of a database conflict."
            )
            return render_form(503)

        flash(
            f"Created a new SAC card for {academic_year} {semester}.",
            "success",
        )
        return redirect(url_for("admin_application_detail", sac_id=record.id))

    return render_form()


@app.route("/admin/deletions")
def admin_deletion_history():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if user.role != "admin":
        abort(403)

    page = max(1, request.args.get("page", 1, type=int) or 1)
    query = staff_assignment_filter(
        StudentDeletionLog.query, user, student_model=StudentDeletionLog
    )
    pagination = query.order_by(
        StudentDeletionLog.deleted_at.desc(),
        StudentDeletionLog.id.desc(),
    ).paginate(page=page, per_page=20, error_out=False)
    return render_template("admin_deletion_history.html", pagination=pagination)


@app.route("/admin/students/<int:student_id>")
def admin_student_detail(student_id):
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)

    student = db.session.get(Student, student_id)
    if not student:
        abort(404)
    if not staff_can_access_student(user, student):
        abort(404)
    records = SACRecord.query.filter_by(student_id=student.id).order_by(
        SACRecord.created_at.desc().nulls_last(),
        SACRecord.id.desc(),
    ).all()
    return render_template(
        "admin_student_detail.html",
        student=student,
        records=records,
    )


@app.route("/admin/students/<int:student_id>/photo")
def admin_student_photo(student_id):
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)
    student = db.session.get(Student, student_id)
    if not student or not staff_can_access_student(user, student):
        abort(404)
    filename = student_photo_filename(student)
    if not filename:
        abort(404)
    return send_stored_file(filename)


@app.route("/admin/applications/<int:sac_id>")
def admin_application_detail(sac_id):
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)
    record = db.session.get(SACRecord, sac_id)
    if not record:
        abort(404)
    if not staff_can_access_student(user, record.student):
        abort(404)
    return render_template("admin_application_detail.html", record=record)


@app.route("/admin/change-password", methods=["GET", "POST"])
def change_password():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)

    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        if not check_password_hash(user.password_hash, current_password):
            flash("Current password is incorrect.", "error")
        elif len(new_password) < 12:
            flash("Choose a new password with at least 12 characters.", "error")
        elif new_password == current_password:
            flash("Choose a new password different from your current password.", "error")
        elif new_password != confirm_password:
            flash("The new passwords do not match.", "error")
        else:
            user.password_hash = generate_password_hash(new_password)
            user.must_change_password = False
            db.session.commit()
            flash("Password changed successfully.", "success")
            return redirect(
                url_for("admin_dashboard" if user.role == "admin" else "teacher_dashboard")
            )

    return render_template("admin_change_password.html")


@app.route("/admin/sac/<int:sac_id>/<action>", methods=["POST"], endpoint="admin_action")
@app.route("/teacher/sac/<int:sac_id>/<action>", methods=["POST"], endpoint="teacher_action")
def admin_action(sac_id, action):
    user = login_required()
    if not user:
        return redirect(login_redirect_url())

    if not is_teacher(user):
        abort(403)
    if request.path.startswith("/admin/") and user.role != "admin":
        abort(403)
    if request.path.startswith("/teacher/") and user.role != "teacher":
        abort(403)

    record = db.session.get(SACRecord, sac_id)
    if not record:
        abort(404)
    if not staff_can_access_student(user, record.student):
        abort(404)
    if action not in {"approve", "reject", "correction"}:
        abort(404)
    if user.role == "admin" and action == "correction":
        abort(403)
    teacher_stage = {"Submitted", "Under Verification", "Correction Required"}
    if user.role == "teacher":
        allowed_statuses = teacher_stage
    elif action == "approve":
        allowed_statuses = {"Teacher Approved"}  # final approval after the class teacher
    else:
        allowed_statuses = teacher_stage | {"Teacher Approved"}  # admin may reject any pending card
    if record.status not in allowed_statuses:
        flash("This application is not ready for your approval stage.", "error")
        return redirect(url_for("admin_applications"))

    if not record.submitted_at:
        record.submitted_at = record.created_at or datetime.now(timezone.utc)
    record.reviewed_by_id = user.id
    record.reviewed_at = datetime.now(timezone.utc)

    if action == "approve":
        if user.role == "teacher":
            record.status = "Teacher Approved"
            record.remarks = ""
            record.teacher_approved_by_id = user.id
            record.teacher_approved_at = datetime.now(timezone.utc)
            message = "SAC application approved by teacher and sent to admin."
        else:
            record.status = "Approved"
            record.remarks = ""
            record.approved_by_id = user.id
            record.approved_at = datetime.now(timezone.utc)
            message = "SAC application approved by admin. Final card is now available."
    elif action == "reject":
        rejection_remarks = request.form.get("remarks", "").strip()[:1000]
        if not rejection_remarks:
            db.session.rollback()
            flash("Add a reason before rejecting an application.", "error")
            return redirect(url_for("admin_applications"))
        record.status = "Rejected"
        record.remarks = rejection_remarks
        record.rejection_reason = rejection_remarks
        record.approved_by_id = None
        record.approved_at = None
        record.rejected_by_id = user.id
        record.rejected_at = datetime.now(timezone.utc)
        message = "SAC application rejected."
    elif action == "correction":
        record.status = "Correction Required"
        record.remarks = request.form.get("remarks", "").strip()
        record.approved_by_id = None
        record.approved_at = None
        message = "Correction requested."
    else:
        abort(404)

    db.session.commit()
    flash(message, "success")
    return redirect(url_for(
        "admin_applications",
        status=request.form.get("status", "all"),
        q=request.form.get("q", ""),
        page=request.form.get("page", 1),
    ))


# --------------------------------------------------
# Admin subject catalog
# --------------------------------------------------

# --------------------------------------------------
# Admin: SPPU syllabus management
# --------------------------------------------------

SYLLABUS_IMPORT_COLUMNS = (
    "Faculty", "Class", "Semester", "Category", "Subject Name", "Course Code",
    "Credits", "Type", "Elective Group", "Choose Count", "Option",
)
CODE_CATEGORY_HINTS = (
    ("MJP", "Major Practical"), ("MJ", "Major"), ("MN", "Minor"), ("OE", "Open Elective (OE)"),
    ("VSC", "Vocational Skill (VSC)"), ("SEC", "Skill Enhancement (SEC)"),
    ("AEC", "Ability Enhancement (AEC)"), ("VEC", "Value Education (VEC)"),
    ("IKS", "Indian Knowledge System (IKS)"), ("CC", "Co-curricular (CC)"),
    ("FP", "Field Project (FP)"), ("OJT", "On Job Training (OJT)"), ("CEP", "Community Engagement (CEP)"),
    ("RP", "Research Project (RP)"),
)


def require_syllabus_admin():
    user = login_required()
    if not user:
        return None, redirect(login_redirect_url())
    if user.role != "admin":
        abort(403)
    return user, None


def syllabus_coverage(pattern, bsc_specialisation=None):
    counts = {}
    for faculty, class_name, semester, spec, verified, total in db.session.query(
        SyllabusSubject.faculty, SyllabusSubject.class_name, SyllabusSubject.semester,
        SyllabusSubject.specialisation,
        db.func.sum(db.case((SyllabusSubject.is_verified.is_(True), 1), else_=0)),
        db.func.count(SyllabusSubject.id),
    ).filter(SyllabusSubject.pattern_id == pattern.id).group_by(
        SyllabusSubject.faculty, SyllabusSubject.class_name, SyllabusSubject.semester,
        SyllabusSubject.specialisation,
    ):
        if faculty == BSC_FACULTY and bsc_specialisation and spec != bsc_specialisation:
            continue
        key = (faculty, class_name, semester)
        prev_v, prev_t = counts.get(key, (0, 0))
        counts[key] = (prev_v + int(verified or 0), prev_t + int(total or 0))
    rows = []
    for faculty, class_names in FACULTY_CLASSES.items():
        for class_name in class_names:
            cells = []
            for semester in class_semesters(class_name):
                verified, total = counts.get((faculty, class_name, semester), (0, 0))
                state = "empty" if total == 0 else ("verified" if verified == total else "draft")
                cells.append({"semester": semester, "verified": verified, "total": total, "state": state})
            rows.append({"faculty": faculty, "class_name": class_name, "cells": cells})
    return rows


def guess_category(course_code):
    suffix = re.sub(r"[^A-Z]", "", (course_code or "").upper().split("-")[-1] if "-" in (course_code or "") else re.sub(r"^[A-Z]+\d+", "", (course_code or "").upper()))
    for hint, category in CODE_CATEGORY_HINTS:
        if suffix.startswith(hint):
            return category
    return ""


def upsert_syllabus_subject(pattern, values, sort_order):
    """Insert or update a subject; any change requires re-verification."""
    specialisation = (
        canonical_bsc_specialisation(values.get("specialisation")) or (values.get("specialisation") or "").strip() or None
        if values["faculty"] == BSC_FACULTY
        else None
    )
    identity_key = values.get("identity_key") or syllabus_identity(values)
    base_query = SyllabusSubject.query.filter_by(
        pattern_id=pattern.id, faculty=values["faculty"],
        class_name=values["class_name"], semester=values["semester"],
        specialisation=specialisation,
    )
    existing = base_query.filter(SyllabusSubject.identity_key == identity_key).first()
    if not existing:
        # Backward-compatible lookup for legacy rows with empty identity_key.
        query = base_query
        if values.get("option_label"):
            query = query.filter(SyllabusSubject.option_label == values["option_label"])
        if values.get("elective_group"):
            query = query.filter(SyllabusSubject.elective_group == values["elective_group"])
        existing = (
            query.filter(db.func.lower(SyllabusSubject.course_code) == values["course_code"].lower()).first()
            if values["course_code"] else
            query.filter(db.func.lower(SyllabusSubject.name) == values["name"].lower()).first()
        )
    subject = existing or SyllabusSubject(pattern_id=pattern.id, sort_order=sort_order)
    for field in ("faculty", "class_name", "semester", "category", "name", "course_code",
                  "credits", "subject_type", "elective_group", "option_label"):
        setattr(subject, field, values[field])
    subject.specialisation = specialisation
    subject.identity_key = identity_key
    subject.is_verified = False
    subject.verified_at = None
    subject.verified_by_id = None
    if not existing:
        db.session.add(subject)
    return existing is None


def upsert_group_rule(pattern, faculty, class_name, semester, group_key, choose_count, title="", specialisation=None):
    scope_spec = (
        canonical_bsc_specialisation(specialisation) or (specialisation or "").strip() or None
        if faculty == BSC_FACULTY
        else None
    )
    rule = ElectiveGroupRule.query.filter_by(
        pattern_id=pattern.id, faculty=faculty, class_name=class_name,
        semester=semester, specialisation=scope_spec, group_key=group_key,
    ).first()
    if not rule:
        rule = ElectiveGroupRule(
            pattern_id=pattern.id, faculty=faculty, class_name=class_name,
            semester=semester, specialisation=scope_spec, group_key=group_key,
        )
        db.session.add(rule)
    rule.choose_count = max(1, choose_count)
    if title:
        rule.title = title
    return rule


def parse_subject_values(raw, default_specialisation=None):
    """Validate one subject row (from a form or an import). Returns (values, error)."""
    faculty = normalize_faculty(raw.get("faculty"))
    if not faculty:
        return None, f"Unknown faculty '{raw.get('faculty', '')}'."
    class_name = normalize_class(faculty, raw.get("class_name"))
    if not class_name:
        return None, f"Unknown class '{raw.get('class_name', '')}' for {faculty}."
    semester = normalize_semester(raw.get("semester"))
    if not semester:
        return None, f"Unknown semester '{raw.get('semester', '')}'."
    specialisation = None
    if faculty == BSC_FACULTY:
        raw_spec = str(raw.get("specialisation") or default_specialisation or "").strip()
        if not raw_spec:
            return None, "B.Sc. subject rows require a specialisation (e.g. Botany, Chemistry, Physics)."
        specialisation = canonical_bsc_specialisation(raw_spec, enabled_only=False)
        if not specialisation:
            return None, f"Unknown B.Sc. specialisation '{raw_spec}'."
    name = re.sub(r"\s+", " ", str(raw.get("name") or "")).strip()[:200]
    if not name:
        return None, "Subject name is required."
    course_code = re.sub(r"\s+", " ", str(raw.get("course_code") or "")).strip()[:60]
    credits = str(raw.get("credits") or "").strip()
    if credits.endswith(".0"):
        credits = credits[:-2]
    if credits and not re.fullmatch(r"\d+(\.\d+)?", credits):
        return None, f"Credits must be a number for '{name}'."
    subject_type = "Optional" if str(raw.get("subject_type") or "").strip().lower().startswith("opt") else "Compulsory"
    elective_group = str(raw.get("elective_group") or "").strip()[:60] or None
    if subject_type == "Optional" and not elective_group:
        elective_group = "Optional subjects"
    category = str(raw.get("category") or "").strip()[:60] or guess_category(course_code)
    option_label = str(raw.get("option_label") or "").strip()[:100] or None
    values = {
        "faculty": faculty, "class_name": class_name, "semester": semester,
        "specialisation": specialisation,
        "category": category, "name": name, "course_code": course_code, "credits": credits,
        "subject_type": subject_type, "elective_group": elective_group if subject_type == "Optional" else None,
        "option_label": option_label if subject_type == "Optional" else None,
    }
    values["identity_key"] = syllabus_identity(values)
    return values, None


def read_import_rows(upload):
    """Rows from an uploaded .xlsx or .csv using the template's column names."""
    filename = (upload.filename or "").lower()
    keys = {
        "faculty": "faculty", "class": "class_name", "semester": "semester", "category": "category",
        "specialisation": "specialisation", "specialization": "specialisation",
        "subject name": "name", "course code": "course_code", "credits": "credits",
        "type": "subject_type", "elective group": "elective_group", "choose count": "choose_count",
        "option": "option_label",
    }
    if filename.endswith(".csv"):
        import csv
        text_stream = io.TextIOWrapper(upload.stream, encoding="utf-8-sig")
        table = list(csv.reader(text_stream))
    elif filename.endswith(".xlsx"):
        from openpyxl import load_workbook
        workbook = load_workbook(upload.stream, read_only=True, data_only=True)
        table = [list(row) for row in workbook.active.iter_rows(values_only=True)]
    else:
        raise ValueError("Upload the syllabus as an Excel (.xlsx) or CSV file.")
    header_index = None
    for index, row in enumerate(table[:15]):
        labels = [str(cell or "").strip().lower() for cell in row]
        if "subject name" in labels and "faculty" in labels:
            header_index = index
            break
    if header_index is None:
        raise ValueError("The header row (Faculty, Class, Semester, ..., Subject Name) was not found. Use the template.")
    header = [keys.get(str(cell or "").strip().lower()) for cell in table[header_index]]
    rows = []
    for offset, row in enumerate(table[header_index + 1:], start=header_index + 2):
        values = {key: (row[i] if i < len(row) else None) for i, key in enumerate(header) if key}
        if not any(str(value or "").strip() for value in values.values()):
            continue
        rows.append((offset, values))
    return rows


@app.route("/admin/syllabus", methods=["GET", "POST"])
def admin_syllabus():
    user, response = require_syllabus_admin()
    if response:
        return response
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:120]
        effective_from = request.form.get("effective_from", "").strip()
        if not name or not re.fullmatch(r"20\d{2}", effective_from):
            flash("Enter a pattern name and the first admission year (e.g. 2024).", "error")
        elif SyllabusPattern.query.filter(db.func.lower(SyllabusPattern.name) == name.lower()).first():
            flash("A syllabus pattern with this name already exists.", "error")
        else:
            pattern = SyllabusPattern(
                name=name, effective_from=int(effective_from),
                source_note=request.form.get("source_note", "").strip()[:2000],
                university_name=(request.form.get("university_name", "").strip() or DEFAULT_UNIVERSITY)[:150],
                status="Draft", created_at=datetime.now(timezone.utc),
            )
            db.session.add(pattern)
            db.session.flush()
            audit(user, "create", "syllabus_pattern", pattern.id,
                  f"Created syllabus pattern {name} ({pattern.university_name}), effective from {effective_from}")
            db.session.commit()
            flash("Syllabus pattern created. Import or add its subjects next.", "success")
            return redirect(url_for("admin_syllabus_pattern", pattern_id=pattern.id))
    patterns = SyllabusPattern.query.order_by(SyllabusPattern.effective_from.desc()).all()
    summary = {}
    for pattern in patterns:
        total = SyllabusSubject.query.filter_by(pattern_id=pattern.id).count()
        verified = SyllabusSubject.query.filter_by(pattern_id=pattern.id, is_verified=True).count()
        summary[pattern.id] = {"total": total, "verified": verified}
    bsc_rows = BScSpecialisation.query.order_by(BScSpecialisation.name).all()
    bsc_stats = {}
    for row in bsc_rows:
        bsc_stats[row.name] = {
            "subjects": SyllabusSubject.query.filter_by(faculty=BSC_FACULTY, specialisation=row.name).count(),
            "published_scopes": SyllabusPublication.query.filter_by(
                faculty=BSC_FACULTY, specialisation=row.name, is_published=True
            ).count(),
            "students": Student.query.filter_by(
                faculty=BSC_FACULTY, specialisation=row.name, is_deleted=False
            ).count(),
        }
    return render_template(
        "admin_syllabus.html",
        patterns=patterns,
        summary=summary,
        bsc_specialisations=bsc_rows,
        bsc_stats=bsc_stats,
    )


@app.route("/admin/syllabus/bsc-specialisations", methods=["POST"])
def admin_bsc_specialisations():
    user, response = require_syllabus_admin()
    if response:
        return response
    action = request.form.get("action", "toggle").strip()
    now = datetime.now(timezone.utc)
    if action == "toggle":
        spec = db.session.get(BScSpecialisation, request.form.get("specialisation_id", type=int)) or abort(404)
        spec.is_enabled = not spec.is_enabled
        spec.updated_at = now
        audit(
            user,
            "enable" if spec.is_enabled else "disable",
            "bsc_specialisation",
            spec.id,
            f"{'Enabled' if spec.is_enabled else 'Disabled'} B.Sc. specialisation {spec.name}",
        )
        db.session.commit()
        flash(
            f"B.Sc. specialisation '{spec.name}' is now {'enabled' if spec.is_enabled else 'disabled'}.",
            "success",
        )
    elif action == "add":
        name = re.sub(r"\s+", " ", request.form.get("name", "")).strip()[:80]
        if not name:
            flash("Enter a specialisation name.", "error")
        elif BScSpecialisation.query.filter(db.func.lower(BScSpecialisation.name) == name.lower()).first():
            flash(f"B.Sc. specialisation '{name}' already exists.", "error")
        else:
            spec = BScSpecialisation(name=name, is_enabled=False, updated_at=now)
            db.session.add(spec)
            db.session.flush()
            audit(user, "add", "bsc_specialisation", spec.id, f"Added B.Sc. specialisation {name}")
            db.session.commit()
            flash(f"Added B.Sc. specialisation '{name}' as disabled. Enable it when approved by the college.", "success")
    else:
        abort(400)
    return redirect(url_for("admin_syllabus"))


@app.route("/admin/syllabus/template.xlsx")
def syllabus_template():
    user, response = require_syllabus_admin()
    if response:
        return response
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Syllabus"
    sheet.append(list(SYLLABUS_IMPORT_COLUMNS))
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="10264A")
    widths = (28, 16, 14, 26, 44, 18, 9, 13, 22, 13, 18)
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    guide = workbook.create_sheet("How to fill")
    for line in (
        "Copy subjects exactly as printed in the official SPPU syllabus PDF. Do not guess names or codes.",
        "Faculty: one of " + ", ".join(FACULTIES) + " (BCS, BA, BCom, BSc, BVoc are also accepted).",
        "Class: e.g. FYBCS, SYBCS, TYBCA, FYBA, SYBCom, TY Home Science.",
        "Semester: Semester I ... Semester VIII (or 1-8 / III).",
        "Category: Major, Major Practical, Minor, Open Elective (OE), VSC, SEC, AEC, VEC, IKS, CC, FP, OJT ...",
        "Type: Compulsory or Optional.",
        "Elective Group: same name for subjects the student chooses between, e.g. 'BCS Optional'.",
        "Choose Count: how many options the student must pick from that group (BCS Minor Maths/Electronics = 1).",
        "Option: give papers that are chosen together the same option name, e.g. 'Mathematics' for the minor theory and practical papers.",
        "Optional column 'Specialisation' is required for B.Sc. rows (e.g. Botany, Chemistry, Physics, Zoology, Mathematics, Statistics, Microbiology).",
        "Imported subjects stay unverified until an administrator verifies and publishes them.",
    ):
        guide.append([line])
    guide.column_dimensions["A"].width = 120
    output = BytesIO()
    workbook.save(output)
    return file_download_response(
        output.getvalue(), "SPPU_Syllabus_Import_Template.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.route("/admin/syllabus/<int:pattern_id>")
def admin_syllabus_pattern(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    faculty = normalize_faculty(request.args.get("faculty")) or FACULTIES[0]
    class_name = normalize_class(faculty, request.args.get("class_name")) or FACULTY_CLASSES[faculty][0]
    semester = normalize_semester(request.args.get("semester"))
    if semester not in class_semesters(class_name):
        semester = class_semesters(class_name)[0]
    bsc_rows = BScSpecialisation.query.order_by(BScSpecialisation.name).all()
    specialisation = None
    publication = None
    if faculty == BSC_FACULTY:
        specialisation = canonical_bsc_specialisation(request.args.get("specialisation"), enabled_only=False)
        if not specialisation and bsc_rows:
            specialisation = bsc_rows[0].name
        if specialisation:
            publication = SyllabusPublication.query.filter_by(
                pattern_id=pattern.id, faculty=faculty, specialisation=specialisation,
                class_name=class_name, semester=semester,
            ).first()
    scope = {"specialisation": specialisation} if faculty == BSC_FACULTY else {"specialisation": None}
    subjects = SyllabusSubject.query.filter_by(
        pattern_id=pattern.id, faculty=faculty, class_name=class_name, semester=semester, **scope,
    ).order_by(SyllabusSubject.sort_order, SyllabusSubject.id).all()
    rules = ElectiveGroupRule.query.filter_by(
        pattern_id=pattern.id, faculty=faculty, class_name=class_name, semester=semester, **scope,
    ).all()
    groups_in_use = sorted({s.elective_group for s in subjects if s.subject_type == "Optional" and s.elective_group})
    import_logs = SyllabusImportLog.query.filter_by(
        pattern_id=pattern.id
    ).order_by(SyllabusImportLog.imported_at.desc(), SyllabusImportLog.id.desc()).limit(20).all()
    return render_template(
        "admin_syllabus_pattern.html",
        pattern=pattern,
        coverage=syllabus_coverage(pattern, bsc_specialisation=specialisation if faculty == BSC_FACULTY else None),
        faculty=faculty, class_name=class_name, semester=semester,
        specialisation=specialisation,
        bsc_specialisations=bsc_rows,
        publication=publication,
        import_logs=import_logs,
        semester_options=class_semesters(class_name),
        subjects=subjects, rules={rule.group_key: rule for rule in rules},
        groups_in_use=groups_in_use,
        categories=SYLLABUS_CATEGORIES, subject_types=SUBJECT_TYPES,
        unverified=sum(1 for s in subjects if not s.is_verified),
        import_columns=SYLLABUS_IMPORT_COLUMNS,
    )


def back_to_pattern(pattern, faculty=None, class_name=None, semester=None, specialisation=None):
    target_faculty = faculty or request.form.get("faculty")
    params = {
        "pattern_id": pattern.id,
        "faculty": target_faculty,
        "class_name": class_name or request.form.get("class_name"),
        "semester": semester or request.form.get("semester"),
    }
    target_spec = specialisation if specialisation is not None else request.form.get("specialisation")
    if normalize_faculty(target_faculty) == BSC_FACULTY and target_spec:
        params["specialisation"] = target_spec
    return redirect(url_for("admin_syllabus_pattern", **params))


@app.route("/admin/syllabus/<int:pattern_id>/subjects", methods=["POST"])
def admin_syllabus_subject(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    action = request.form.get("action", "add")
    if action == "delete":
        subject = db.session.get(SyllabusSubject, request.form.get("subject_id", type=int))
        if subject and subject.pattern_id == pattern.id:
            audit(user, "delete", "syllabus_subject", subject.id,
                  f"Removed {subject.name} ({subject.course_code or 'no code'}, {subject.credits or '—'} credits) "
                  f"from {pattern.name}: {subject.class_name} {subject.semester}")
            db.session.delete(subject)
            db.session.commit()
            flash("Subject removed from this syllabus.", "success")
        return back_to_pattern(pattern)
    values, error = parse_subject_values({
        "faculty": request.form.get("faculty"), "class_name": request.form.get("class_name"),
        "semester": request.form.get("semester"), "specialisation": request.form.get("specialisation"),
        "category": request.form.get("category"),
        "name": request.form.get("name"), "course_code": request.form.get("course_code"),
        "credits": request.form.get("credits"), "subject_type": request.form.get("subject_type"),
        "elective_group": request.form.get("elective_group"),
        "option_label": request.form.get("option_label"),
    })
    if error:
        flash(error, "error")
        return back_to_pattern(pattern)
    if action == "update":
        subject = db.session.get(SyllabusSubject, request.form.get("subject_id", type=int))
        if not subject or subject.pattern_id != pattern.id:
            abort(404)
        conflict = SyllabusSubject.query.filter(
            SyllabusSubject.id != subject.id,
            SyllabusSubject.pattern_id == pattern.id,
            SyllabusSubject.faculty == values["faculty"],
            SyllabusSubject.class_name == values["class_name"],
            SyllabusSubject.semester == values["semester"],
            SyllabusSubject.specialisation == values["specialisation"],
            SyllabusSubject.identity_key == values["identity_key"],
        ).first()
        if conflict:
            flash("Another subject with the same code/group/option already exists in this semester.", "error")
            return back_to_pattern(pattern, values["faculty"], values["class_name"], values["semester"], values["specialisation"])
        before = {field: getattr(subject, field) for field in ("name", "course_code", "credits", "category", "subject_type", "specialisation")}
        for field, value in values.items():
            setattr(subject, field, value)
        subject.is_verified = False
        subject.verified_at = None
        audit(user, "update", "syllabus_subject", subject.id,
              f"Updated official subject {values['name']} ({values['course_code'] or 'no code'}, "
              f"{values['credits'] or '—'} credits) in {pattern.name}: {values['class_name']} {values['semester']}",
              before=before, after=values)
        flash("Subject updated. Verify this semester again before students can use it.", "success")
    else:
        count = SyllabusSubject.query.filter_by(pattern_id=pattern.id).count()
        upsert_syllabus_subject(pattern, values, count + 1)
        audit(user, "add", "syllabus_subject", None,
              f"Added official subject {values['name']} ({values['course_code'] or 'no code'}, "
              f"{values['credits'] or '—'} credits) to {pattern.name}: {values['class_name']} {values['semester']}",
              **values)
        flash("Subject added as unverified.", "success")
    if values["subject_type"] == "Optional":
        choose = request.form.get("choose_count", type=int)
        if choose:
            upsert_group_rule(pattern, values["faculty"], values["class_name"], values["semester"],
                              values["elective_group"], choose, specialisation=values["specialisation"])
    db.session.commit()
    return back_to_pattern(pattern, values["faculty"], values["class_name"], values["semester"], values["specialisation"])


@app.route("/admin/syllabus/<int:pattern_id>/groups", methods=["POST"])
def admin_syllabus_group(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    faculty = normalize_faculty(request.form.get("faculty"))
    class_name = normalize_class(faculty, request.form.get("class_name"))
    semester = normalize_semester(request.form.get("semester"))
    specialisation = canonical_bsc_specialisation(request.form.get("specialisation")) if faculty == BSC_FACULTY else None
    group_key = request.form.get("group_key", "").strip()[:60]
    choose = request.form.get("choose_count", type=int) or 1
    if not (faculty and class_name and semester and group_key) or choose < 1 or choose > 10:
        flash("Choose a valid elective group and number of subjects.", "error")
        return back_to_pattern(pattern)
    if faculty == BSC_FACULTY and not specialisation:
        flash("Choose a valid B.Sc. specialisation.", "error")
        return back_to_pattern(pattern, faculty, class_name, semester)
    upsert_group_rule(pattern, faculty, class_name, semester, group_key, choose,
                      request.form.get("title", "").strip()[:150], specialisation=specialisation)
    db.session.commit()
    flash(f"Rule saved: students choose exactly {choose} from {group_key}.", "success")
    return back_to_pattern(pattern, faculty, class_name, semester, specialisation)


@app.route("/admin/syllabus/<int:pattern_id>/verify", methods=["POST"])
def admin_syllabus_verify(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    faculty = normalize_faculty(request.form.get("faculty"))
    class_name = normalize_class(faculty, request.form.get("class_name"))
    semester = normalize_semester(request.form.get("semester"))
    specialisation = canonical_bsc_specialisation(request.form.get("specialisation")) if faculty == BSC_FACULTY else None
    if faculty == BSC_FACULTY and not specialisation:
        flash("Choose a valid B.Sc. specialisation.", "error")
        return back_to_pattern(pattern, faculty, class_name, semester)
    scope = {"specialisation": specialisation} if faculty == BSC_FACULTY else {"specialisation": None}
    subjects = SyllabusSubject.query.filter_by(
        pattern_id=pattern.id, faculty=faculty, class_name=class_name, semester=semester, **scope,
    ).all()
    if not subjects:
        flash("There are no subjects to verify for this semester.", "error")
        return back_to_pattern(pattern, faculty, class_name, semester, specialisation)
    verify = request.form.get("action") != "unverify"
    if verify:
        optional_groups = {s.elective_group for s in subjects if s.subject_type == "Optional"}
        for group_key in optional_groups:
            rule = ElectiveGroupRule.query.filter_by(
                pattern_id=pattern.id, faculty=faculty, class_name=class_name,
                semester=semester, group_key=group_key, **scope,
            ).first()
            group_size = len({
                (s.option_label or f"id{s.id}") for s in subjects if s.elective_group == group_key
            })
            if rule and rule.choose_count > group_size:
                flash(f"Group '{group_key}' asks for {rule.choose_count} choices but has only {group_size} subjects.", "error")
                return back_to_pattern(pattern, faculty, class_name, semester, specialisation)
    now = datetime.now(timezone.utc)
    for subject in subjects:
        subject.is_verified = verify
        subject.verified_at = now if verify else None
        subject.verified_by_id = user.id if verify else None
    if not verify and faculty == BSC_FACULTY and specialisation:
        pub = SyllabusPublication.query.filter_by(
            pattern_id=pattern.id, faculty=faculty, specialisation=specialisation,
            class_name=class_name, semester=semester,
        ).first()
        if pub:
            pub.is_published = False
    label = f"{class_name} ({specialisation}) {semester}" if specialisation else f"{class_name} {semester}"
    audit(user, "verify" if verify else "unverify", "syllabus_pattern", pattern.id,
          f"{'Verified' if verify else 'Unverified'} {len(subjects)} subject(s) of {pattern.name}: {label}")
    db.session.commit()
    flash(
        f"{label}: {len(subjects)} subject(s) verified against the official syllabus."
        if verify else f"{label} moved back to Pending Syllabus Verification.",
        "success",
    )
    return back_to_pattern(pattern, faculty, class_name, semester, specialisation)


@app.route("/admin/syllabus/<int:pattern_id>/publication", methods=["POST"])
def admin_syllabus_publication(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    faculty = normalize_faculty(request.form.get("faculty"))
    class_name = normalize_class(faculty, request.form.get("class_name"))
    semester = normalize_semester(request.form.get("semester"))
    specialisation = canonical_bsc_specialisation(request.form.get("specialisation"), enabled_only=False)
    if faculty != BSC_FACULTY or not (class_name and semester and specialisation):
        flash("Select a valid B.Sc. specialisation, class, and semester.", "error")
        return back_to_pattern(pattern, faculty, class_name, semester, specialisation)
    publish = request.form.get("action") != "unpublish"
    if publish:
        verified_count = SyllabusSubject.query.filter_by(
            pattern_id=pattern.id, faculty=faculty, specialisation=specialisation,
            class_name=class_name, semester=semester, is_verified=True,
        ).count()
        if not verified_count:
            flash(
                f"Verify {class_name} ({specialisation}) {semester} subjects before publishing.",
                "error",
            )
            return back_to_pattern(pattern, faculty, class_name, semester, specialisation)
    pub = SyllabusPublication.query.filter_by(
        pattern_id=pattern.id, faculty=faculty, specialisation=specialisation,
        class_name=class_name, semester=semester,
    ).first()
    if not pub:
        pub = SyllabusPublication(
            pattern_id=pattern.id, faculty=faculty, specialisation=specialisation,
            class_name=class_name, semester=semester, is_published=False,
        )
        db.session.add(pub)
    pub.is_published = publish
    pub.published_at = datetime.now(timezone.utc) if publish else None
    audit(
        user, "publish" if publish else "unpublish", "syllabus_publication", pattern.id,
        f"{'Published' if publish else 'Unpublished'} {pattern.name}: {class_name} ({specialisation}) {semester}",
    )
    db.session.commit()
    flash(
        f"{class_name} ({specialisation}) {semester} published."
        if publish else f"{class_name} ({specialisation}) {semester} unpublished.",
        "success",
    )
    return back_to_pattern(pattern, faculty, class_name, semester, specialisation)


@app.route("/admin/syllabus/<int:pattern_id>/status", methods=["POST"])
def admin_syllabus_status(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    action = request.form.get("action")
    if action == "publish":
        if not SyllabusSubject.query.filter_by(pattern_id=pattern.id, is_verified=True).first():
            flash("Verify at least one class and semester before publishing this pattern.", "error")
        else:
            pattern.status = "Published"
            pattern.published_at = datetime.now(timezone.utc)
            pattern.published_by_id = user.id
            audit(user, "publish", "syllabus_pattern", pattern.id, f"Published {pattern.name}")
            flash("Pattern published. Students in matching batches now see its verified subjects.", "success")
    elif action == "unpublish":
        pattern.status = "Draft"
        audit(user, "unpublish", "syllabus_pattern", pattern.id, f"Moved {pattern.name} back to draft")
        flash("Pattern moved back to draft. Students no longer see it.", "success")
    elif action == "details":
        pattern.source_note = request.form.get("source_note", "").strip()[:2000]
        pattern.university_name = (request.form.get("university_name", "").strip() or DEFAULT_UNIVERSITY)[:150]
        effective_from = request.form.get("effective_from", "").strip()
        if re.fullmatch(r"20\d{2}", effective_from):
            pattern.effective_from = int(effective_from)
        effective_to = request.form.get("effective_to", "").strip()
        if not effective_to:
            pattern.effective_to = None
        elif re.fullmatch(r"20\d{2}", effective_to) and int(effective_to) >= pattern.effective_from:
            pattern.effective_to = int(effective_to)
        else:
            db.session.rollback()
            flash("Effective to must be a year (e.g. 2027) not before the effective-from year, or blank.", "error")
            return redirect(url_for("admin_syllabus_pattern", pattern_id=pattern.id))
        audit(user, "update", "syllabus_pattern", pattern.id,
              f"Updated details of {pattern.name}: {pattern.university_name}, admission years "
              f"{pattern.effective_from}–{pattern.effective_to or 'current'}")
        flash("Pattern details saved.", "success")
    elif action == "delete":
        if pattern.status == "Published":
            flash("Unpublish the pattern before deleting it.", "error")
        else:
            audit(user, "delete", "syllabus_pattern", pattern.id, f"Deleted draft pattern {pattern.name}")
            db.session.delete(pattern)
            db.session.commit()
            flash("Draft syllabus pattern deleted.", "success")
            return redirect(url_for("admin_syllabus"))
    db.session.commit()
    return redirect(url_for("admin_syllabus_pattern", pattern_id=pattern.id))


@app.route("/admin/syllabus/<int:pattern_id>/import", methods=["POST"])
def admin_syllabus_import(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    upload = request.files.get("file")
    if not upload or not upload.filename:
        flash("Choose the filled Excel or CSV file to import.", "error")
        return back_to_pattern(pattern)
    try:
        rows = read_import_rows(upload)
    except (ValueError, OSError, KeyError) as error:
        flash(str(error) if isinstance(error, ValueError) else "The file could not be read.", "error")
        return back_to_pattern(pattern)
    added = updated = 0
    problems = []
    default_faculty = normalize_faculty(request.form.get("faculty"))
    default_spec = canonical_bsc_specialisation(request.form.get("specialisation")) if default_faculty == BSC_FACULTY else None
    start = SyllabusSubject.query.filter_by(pattern_id=pattern.id).count()
    for line, raw in rows:
        values, error = parse_subject_values(raw, default_specialisation=default_spec)
        if error:
            problems.append(f"Row {line}: {error}")
            continue
        if upsert_syllabus_subject(pattern, values, start + added + updated + 1):
            added += 1
        else:
            updated += 1
        choose = str(raw.get("choose_count") or "").strip()
        if values["subject_type"] == "Optional" and re.fullmatch(r"\d+(\.0)?", choose):
            upsert_group_rule(pattern, values["faculty"], values["class_name"], values["semester"],
                              values["elective_group"], int(float(choose)),
                              specialisation=values["specialisation"])
    db.session.add(SyllabusImportLog(
        pattern_id=pattern.id,
        filename=(upload.filename or "import")[:255],
        faculty=default_faculty,
        specialisation=default_spec,
        added=added,
        updated=updated,
        skipped=len(problems),
        details="\n".join(problems[:25]),
        imported_at=datetime.now(timezone.utc),
    ))
    audit(user, "import", "syllabus_pattern", pattern.id,
          f"Imported {upload.filename} into {pattern.name}: {added} added, {updated} updated, {len(problems)} skipped")
    db.session.commit()
    flash(f"Import finished: {added} added, {updated} updated. All imported subjects are unverified until you verify them.", "success")
    for problem in problems[:8]:
        flash(problem, "warning")
    if len(problems) > 8:
        flash(f"{len(problems) - 8} more rows were skipped.", "warning")
    return back_to_pattern(pattern, default_faculty, request.form.get("class_name"), request.form.get("semester"), default_spec)


PDF_SUBJECT_LINE = re.compile(
    r"^\s*(?:\d+\s+)?(?P<code>[A-Z]{2,6}[- ]?\d{2,4}[- ]?[A-Z]{0,4}(?:[- ]?[A-Z]{1,3})?)\s+"
    r"(?P<name>.+?)\s+(?P<credits>\d(?:\.\d)?)\s*(?:\d+\s*)*$"
)


def extract_pdf_subjects(stream):
    from pypdf import PdfReader
    reader = PdfReader(stream)
    found, seen = [], set()
    for page in reader.pages[:60]:
        for line in (page.extract_text() or "").splitlines():
            match = PDF_SUBJECT_LINE.match(line.strip())
            if not match:
                continue
            code = re.sub(r"\s+", "", match.group("code"))
            name = re.sub(r"\s+", " ", match.group("name")).strip(" -:|")
            if len(name) < 3 or code in seen or not re.search(r"[a-z]", name):
                continue
            seen.add(code)
            found.append({"course_code": code, "name": name[:200], "credits": match.group("credits")})
    return found


@app.route("/admin/syllabus/<int:pattern_id>/import-pdf", methods=["POST"])
def admin_syllabus_import_pdf(pattern_id):
    user, response = require_syllabus_admin()
    if response:
        return response
    pattern = db.session.get(SyllabusPattern, pattern_id) or abort(404)
    upload = request.files.get("file")
    faculty = normalize_faculty(request.form.get("faculty"))
    class_name = normalize_class(faculty, request.form.get("class_name"))
    semester = normalize_semester(request.form.get("semester"))
    specialisation = canonical_bsc_specialisation(request.form.get("specialisation")) if faculty == BSC_FACULTY else None
    if not upload or not upload.filename.lower().endswith(".pdf") or not (faculty and class_name and semester):
        flash("Choose the official syllabus PDF and the faculty, class and semester it belongs to.", "error")
        return back_to_pattern(pattern)
    if faculty == BSC_FACULTY and not specialisation:
        flash("Choose a B.Sc. specialisation before importing a B.Sc. syllabus PDF.", "error")
        return back_to_pattern(pattern, faculty, class_name, semester)
    try:
        candidates = extract_pdf_subjects(upload.stream)
    except Exception:  # pypdf raises many error types for damaged files
        app.logger.exception("Syllabus PDF could not be read.")
        flash("This PDF could not be read. Import the subjects with the Excel template instead.", "error")
        return back_to_pattern(pattern, faculty, class_name, semester, specialisation)
    if not candidates:
        flash("No subject rows with course codes and credits were found in this PDF. Use the Excel template.", "warning")
        return back_to_pattern(pattern, faculty, class_name, semester, specialisation)
    stored_dir = os.path.join(SAC_UPLOAD_DIR, "syllabus")
    os.makedirs(stored_dir, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.pdf"
    upload.stream.seek(0)
    upload.save(os.path.join(stored_dir, stored_name))
    start = SyllabusSubject.query.filter_by(pattern_id=pattern.id).count()
    added = updated = 0
    for index, candidate in enumerate(candidates, start=1):
        row_values = {
            "faculty": faculty, "class_name": class_name, "semester": semester,
            "specialisation": specialisation,
            "category": guess_category(candidate["course_code"]), "name": candidate["name"],
            "course_code": candidate["course_code"], "credits": candidate["credits"],
            "subject_type": "Compulsory", "elective_group": None, "option_label": None,
        }
        row_values["identity_key"] = syllabus_identity(row_values)
        if upsert_syllabus_subject(pattern, row_values, start + index):
            added += 1
        else:
            updated += 1
    db.session.add(SyllabusImportLog(
        pattern_id=pattern.id,
        filename=(upload.filename or stored_name)[:255],
        faculty=faculty,
        specialisation=specialisation,
        added=added,
        updated=updated,
        skipped=0,
        details=f"PDF import stored as {stored_name}",
        imported_at=datetime.now(timezone.utc),
    ))
    note = f"{datetime.now().strftime('%d-%m-%Y')}: {class_name} {semester} read from '{secure_filename(upload.filename)}' (stored as {stored_name})."
    pattern.source_note = ((pattern.source_note or "") + "\n" + note).strip()[:4000]
    audit(user, "import", "syllabus_pattern", pattern.id,
          f"Read {len(candidates)} draft subject(s) from PDF for {pattern.name}: {class_name} {semester}")
    db.session.commit()
    flash(f"{len(candidates)} subject row(s) read from the PDF as drafts. Check every name, code and credit against the PDF, mark optional subjects, then verify.", "success")
    return back_to_pattern(pattern, faculty, class_name, semester, specialisation)


OFFICIAL_SYLLABUS_DIR = os.path.join(BASE_DIR, "database", "sppu_syllabus")
BUNDLED_SYLLABUS = (
    {
        "pattern": "NEP 2024 Pattern",
        "effective_from": 2024,
        "file": "bsc_computer_science_nep2024.csv",
        "source": (
            "SPPU official syllabus PDFs: FYBCS Sem I-II, SYBCS Sem III-IV, "
            "and TYBCS Sem V-VI (NEP CBCS 2026-27)."
        ),
    },
    {
        "pattern": "NEP 2024 Pattern",
        "effective_from": 2024,
        "file": "bcom_nep2024.csv",
        "source": "SPPU official B.Com. syllabus PDFs (FYBCom, SYBCom, TYBCom Sem I-VI).",
    },
    {
        "pattern": "NEP 2024 Pattern",
        "effective_from": 2024,
        "file": "bca_nep2024.csv",
        "source": "SPPU official BBA (CA) / BCA syllabus PDFs (FY, SY, TY Sem I-V).",
    },
    {
        "pattern": "NEP 2024 Pattern",
        "effective_from": 2024,
        "file": "bsc_specialisations_nep2024.csv",
        "source": "SPPU official B.Sc. syllabus PDFs (Botany, Chemistry, Mathematics, Microbiology, Physics, Statistics, Zoology).",
    },
    {
        "pattern": "NEP 2024 Pattern",
        "effective_from": 2024,
        "file": "home_science_nep2024.csv",
        "source": "SPPU official Home Science syllabus PDFs (FY, SY, TY).",
    },
    {
        "pattern": "NEP 2024 Pattern",
        "effective_from": 2024,
        "file": "ba_nep2024.csv",
        "source": "SPPU official B.A. syllabus PDFs (Economics, English, Geography, Hindi, History, Marathi, Political Science, Psychology).",
    },
)


def import_syllabus_file(path, pattern_name, effective_from, source="", verify=False, publish=False, user=None):
    """Load a syllabus CSV/XLSX from disk into a pattern. Returns (pattern, added, updated, problems)."""
    pattern = SyllabusPattern.query.filter_by(name=pattern_name).first()
    if not pattern:
        pattern = SyllabusPattern(
            name=pattern_name, effective_from=effective_from, status="Draft",
            created_at=datetime.now(timezone.utc), source_note=source,
        )
        db.session.add(pattern)
        db.session.flush()
    elif source and source not in (pattern.source_note or ""):
        pattern.source_note = ((pattern.source_note or "") + "\n" + source).strip()
    with open(path, "rb") as handle:
        upload = FileStorage(stream=BytesIO(handle.read()), filename=os.path.basename(path))
    added = updated = 0
    problems = []
    start = SyllabusSubject.query.filter_by(pattern_id=pattern.id).count()
    for line, raw in read_import_rows(upload):
        values, error = parse_subject_values(raw)
        if error:
            problems.append(f"Row {line}: {error}")
            continue
        if upsert_syllabus_subject(pattern, values, start + added + updated + 1):
            added += 1
        else:
            updated += 1
        choose = str(raw.get("choose_count") or "").strip()
        if values["subject_type"] == "Optional" and re.fullmatch(r"\d+(\.0)?", choose):
            upsert_group_rule(pattern, values["faculty"], values["class_name"], values["semester"],
                              values["elective_group"], int(float(choose)))
    db.session.flush()
    if verify:
        now = datetime.now(timezone.utc)
        for subject in SyllabusSubject.query.filter_by(pattern_id=pattern.id):
            subject.is_verified = True
            subject.verified_at = now
            subject.verified_by_id = user.id if user else None
    if publish:
        pattern.status = "Published"
        pattern.published_at = datetime.now(timezone.utc)
        pattern.published_by_id = user.id if user else None
    db.session.commit()
    return pattern, added, updated, problems


def load_bundled_syllabus(verify=False, publish=False):
    """Load bundled official syllabus files, adding any missing subjects safely."""
    now = datetime.now(timezone.utc)
    for item in BUNDLED_SYLLABUS:
        path = os.path.join(OFFICIAL_SYLLABUS_DIR, item["file"])
        if not os.path.isfile(path):
            continue
        pattern = SyllabusPattern.query.filter_by(name=item["pattern"]).first()
        if not pattern:
            import_syllabus_file(
                path, item["pattern"], item["effective_from"], item["source"],
                verify=verify, publish=publish,
            )
            continue

        # Pattern already exists: add only missing bundled subjects without overwriting edits.
        if item["source"] and item["source"] not in (pattern.source_note or ""):
            pattern.source_note = ((pattern.source_note or "") + "\n" + item["source"]).strip()
        with open(path, "rb") as handle:
            upload = FileStorage(stream=BytesIO(handle.read()), filename=os.path.basename(path))
        existing_keys = {
            (
                row.faculty, row.class_name, row.semester,
                row.specialisation or "", row.identity_key or syllabus_identity({
                    "course_code": row.course_code, "name": row.name,
                    "elective_group": row.elective_group, "option_label": row.option_label,
                }),
            )
            for row in SyllabusSubject.query.filter_by(pattern_id=pattern.id).all()
        }
        start = len(existing_keys)
        added = 0
        for _, raw in read_import_rows(upload):
            values, error = parse_subject_values(raw)
            if error:
                continue
            key = (
                values["faculty"], values["class_name"], values["semester"],
                values["specialisation"] or "", values["identity_key"],
            )
            if key not in existing_keys:
                subject = SyllabusSubject(
                    pattern_id=pattern.id,
                    faculty=values["faculty"],
                    class_name=values["class_name"],
                    semester=values["semester"],
                    specialisation=values["specialisation"],
                    category=values["category"],
                    name=values["name"],
                    course_code=values["course_code"],
                    credits=values["credits"],
                    subject_type=values["subject_type"],
                    elective_group=values["elective_group"],
                    option_label=values["option_label"],
                    identity_key=values["identity_key"],
                    is_verified=bool(verify),
                    verified_at=now if verify else None,
                    sort_order=start + added + 1,
                )
                db.session.add(subject)
                existing_keys.add(key)
                added += 1
            choose = str(raw.get("choose_count") or "").strip()
            if values["subject_type"] == "Optional" and re.fullmatch(r"\d+(\.0)?", choose):
                upsert_group_rule(
                    pattern, values["faculty"], values["class_name"], values["semester"],
                    values["elective_group"], int(float(choose)),
                    specialisation=values["specialisation"],
                )
        if verify:
            for subject in SyllabusSubject.query.filter_by(pattern_id=pattern.id, is_verified=False):
                subject.is_verified = True
                subject.verified_at = now
        if publish and pattern.status != "Published":
            pattern.status = "Published"
            pattern.published_at = now
        if publish:
            bsc_scopes = (
                db.session.query(
                    SyllabusSubject.specialisation,
                    SyllabusSubject.class_name,
                    SyllabusSubject.semester,
                )
                .filter_by(pattern_id=pattern.id, faculty=BSC_FACULTY, is_verified=True)
                .distinct()
                .all()
            )
            for spec, cls_name, sem in bsc_scopes:
                if not spec:
                    continue
                spec_row = BScSpecialisation.query.filter_by(name=spec).first()
                if spec_row and not spec_row.is_enabled:
                    spec_row.is_enabled = True
                pub = SyllabusPublication.query.filter_by(
                    pattern_id=pattern.id, faculty=BSC_FACULTY,
                    specialisation=spec, class_name=cls_name, semester=sem,
                ).first()
                if not pub:
                    db.session.add(SyllabusPublication(
                        pattern_id=pattern.id, faculty=BSC_FACULTY,
                        specialisation=spec, class_name=cls_name, semester=sem,
                        is_published=True, published_at=now,
                    ))
                elif not pub.is_published:
                    pub.is_published = True
                    pub.published_at = now
        db.session.commit()


@app.cli.command("import-syllabus")
@click.argument("path")
@click.option("--pattern", "pattern_name", required=True, help='Pattern name, e.g. "NEP 2024 Pattern".')
@click.option("--effective-from", type=int, required=True, help="First admission year, e.g. 2024.")
@click.option("--source", default="", help="Official PDF / circular reference.")
@click.option("--verify", is_flag=True, help="Mark imported subjects verified (only after checking the PDF).")
@click.option("--publish", is_flag=True, help="Publish the pattern to students.")
def import_syllabus_command(path, pattern_name, effective_from, source, verify, publish):
    """Import an official SPPU syllabus CSV/XLSX (template columns) into a pattern."""
    pattern, added, updated, problems = import_syllabus_file(
        path, pattern_name, effective_from, source, verify=verify, publish=publish,
    )
    for problem in problems:
        click.echo(problem)
    click.echo(f"{pattern.name}: {added} added, {updated} updated, status {pattern.status}.")


@app.route("/admin/subjects", methods=["GET", "POST"])
@app.route("/teacher/subjects", methods=["GET", "POST"])
def admin_subjects():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())

    if not is_teacher(user):
        abort(403)

    if request.method == "POST":
        subject_name = request.form.get("name", "").strip()
        vertical = request.form.get("vertical", "").strip()

        if not subject_name or vertical not in VERTICALS:
            flash("Enter a valid subject name and vertical.", "error")
        else:
            subject = Subject(
                vertical=vertical,
                name=subject_name,
                course_code=request.form.get("course_code", "").strip(),
                credits=request.form.get("credits", "").strip()
            )

            db.session.add(subject)
            db.session.commit()
            flash("Subject added to catalog.", "success")

    subjects_list = Subject.query.order_by(
        Subject.vertical,
        Subject.name
    ).all()

    return render_template(
        "admin_subjects.html",
        subjects=subjects_list
    )


# --------------------------------------------------
# Class subject management (teacher: own class only; admin: every class)
# --------------------------------------------------

def parse_class_subject_form(form):
    """Validate subject name, course code and credits. Returns (values, error)."""
    name = re.sub(r"\s+", " ", form.get("subject_name") or "").strip()
    course_code = re.sub(r"\s+", " ", form.get("course_code") or "").strip().upper()
    credits = (form.get("credits") or "").strip()
    if credits.endswith(".0"):
        credits = credits[:-2]
    if not name:
        return None, "Enter the subject name."
    if len(name) > 200:
        return None, "Subject name must be 200 characters or fewer."
    if len(course_code) > 60:
        return None, "Course code must be 60 characters or fewer."
    if not credits:
        return None, "Enter the credits."
    if not re.fullmatch(r"\d{1,2}(\.\d{1,2})?", credits) or float(credits) <= 0:
        return None, "Credits must be a number such as 2, 4 or 1.5."
    return {"subject_name": name, "course_code": course_code, "credits": credits}, None


def class_subject_duplicate(faculty, class_name, semester, values, exclude_id=None):
    query = ClassSubject.query.filter_by(faculty=faculty, class_name=class_name, semester=semester)
    if exclude_id:
        query = query.filter(ClassSubject.id != exclude_id)
    conditions = [db.func.lower(ClassSubject.subject_name) == values["subject_name"].lower()]
    if values["course_code"]:
        conditions.append(db.func.lower(ClassSubject.course_code) == values["course_code"].lower())
    return query.filter(or_(*conditions)).first()


def official_subjects(offering):
    """Every subject of a syllabus offering: compulsory first, then elective options."""
    if not offering:
        return []
    return list(offering["compulsory"]) + [
        subject for group in offering["groups"] for subject in group["subjects"]
    ]


def official_subject_conflict(offering, values):
    """Why a teacher's subject clashes with the official list, or None."""
    for official in official_subjects(offering):
        if is_same_subject(values["subject_name"], values["course_code"], official.name, official.course_code):
            return "This subject is already in the University official list for this semester."
        if values["course_code"] and subject_identity("", values["course_code"])[0] == subject_identity("", official.course_code)[0]:
            return (
                f"Course code {official.course_code} belongs to the official subject '{official.name}'. "
                "Send a correction request instead of adding it again."
            )
    return None


def parse_correction_form(form):
    reason = re.sub(r"\s+", " ", form.get("reason") or "").strip()
    suggested = {
        "suggested_name": re.sub(r"\s+", " ", form.get("suggested_name") or "").strip(),
        "suggested_code": re.sub(r"\s+", " ", form.get("suggested_code") or "").strip().upper(),
        "suggested_credits": (form.get("suggested_credits") or "").strip(),
    }
    if not reason:
        return None, "Explain what is wrong with this official subject."
    if len(reason) > 1000:
        return None, "Please keep the explanation within 1,000 characters."
    if len(suggested["suggested_name"]) > 200 or len(suggested["suggested_code"]) > 60:
        return None, "The suggested name or course code is too long."
    credits = suggested["suggested_credits"]
    if credits and (not re.fullmatch(r"\d{1,2}(\.\d{1,2})?", credits) or float(credits) <= 0):
        return None, "Suggested credits must be a number such as 2, 4 or 1.5."
    return dict(reason=reason, **suggested), None


def class_subject_scope(user):
    """(faculty, class_name, semester) chosen on the page, limited to what the user may manage."""
    if staff_sees_all_classes(user):
        faculty = request.values.get("faculty", "").strip()
        if faculty not in FACULTIES:
            faculty = FACULTIES[0]
        class_name = request.values.get("class_name", "").strip()
        if class_name not in FACULTY_CLASSES[faculty]:
            class_name = FACULTY_CLASSES[faculty][0]
    else:
        faculty = (user.assigned_faculty or "").strip()
        class_name = (user.assigned_class_name or "").strip()
    semester = request.values.get("semester", "").strip()
    if semester not in class_semesters(class_name):
        semester = (class_semesters(class_name) or ("",))[0]
    return faculty, class_name, semester


@app.route("/staff/subjects", methods=["GET", "POST"])
def class_subjects():
    user = login_required()
    if not user:
        return redirect(login_redirect_url())
    if not is_teacher(user):
        abort(403)
    faculty, class_name, semester = class_subject_scope(user)
    specialisation = (
        canonical_bsc_specialisation(request.values.get("specialisation"), enabled_only=False)
        if faculty == BSC_FACULTY
        else None
    )
    if not faculty or not class_name or faculty not in FACULTIES or not semester:
        flash("Your account is not assigned to a class yet. Contact the administrator.", "error")
        return redirect(url_for("admin_dashboard" if user.role == "admin" else "teacher_dashboard"))
    if not staff_can_manage_class(user, faculty, class_name):
        abort(403)

    def back():
        return redirect(url_for("class_subjects", faculty=faculty, class_name=class_name, semester=semester))

    if request.method == "POST":
        # The posted class and semester must be exactly the ones this user may manage.
        for key, value in (("faculty", faculty), ("class_name", class_name), ("semester", semester)):
            posted = (request.form.get(key) or "").strip()
            if (posted or key == "semester") and posted != value:
                abort(403)
        action = request.form.get("action", "add")
        now = datetime.now(timezone.utc)
        subject = None
        if action in {"update", "delete", "toggle"}:
            subject = db.session.get(ClassSubject, request.form.get("subject_id", type=int))
            # Ownership check: the subject must belong to a class this user manages.
            if not subject or not staff_can_manage_class(user, subject.faculty, subject.class_name):
                abort(404)
            if (subject.faculty, subject.class_name, subject.semester) != (faculty, class_name, semester):
                abort(404)
        if action in {"add", "update"}:
            values, error = parse_class_subject_form(request.form)
            if not error and class_subject_duplicate(
                faculty, class_name, semester, values, exclude_id=subject.id if subject else None
            ):
                error = "This subject name or course code already exists for this semester."
            if not error:
                error = official_subject_conflict(
                    syllabus_offering(
                        faculty, class_name, semester, current_academic_year(), specialisation
                    ),
                    values,
                )
            if error:
                flash(error, "error")
                return back()
            if action == "add":
                count = ClassSubject.query.filter_by(
                    faculty=faculty, class_name=class_name, semester=semester
                ).count()
                new_subject = ClassSubject(
                    faculty=faculty, class_name=class_name, semester=semester,
                    sort_order=count + 1, is_active=True,
                    created_by_id=user.id, updated_by_id=user.id,
                    created_at=now, updated_at=now, **values,
                )
                db.session.add(new_subject)
                db.session.flush()
                audit(user, "add", "class_subject", new_subject.id,
                      f"Added {values['subject_name']} ({values['course_code'] or 'no code'}, {values['credits']} credits) "
                      f"for {class_name} {semester}", **values)
                message = f"Subject '{values['subject_name']}' added for {class_name} {semester_label(semester)}."
            else:
                before = {field: getattr(subject, field) for field in values}
                for field, value in values.items():
                    setattr(subject, field, value)
                subject.updated_by_id = user.id
                subject.updated_at = now
                audit(user, "update", "class_subject", subject.id,
                      f"Updated {values['subject_name']} for {class_name} {semester}", before=before, after=values)
                message = "Subject updated. New SAC cards will use the updated list."
        elif action == "delete":
            audit(user, "delete", "class_subject", subject.id,
                  f"Deleted {subject.subject_name} ({subject.course_code or 'no code'}) from {class_name} {semester}")
            db.session.delete(subject)
            message = "Subject deleted. Cards already submitted keep their saved subjects."
        elif action == "toggle":
            subject.is_active = not subject.is_active
            subject.updated_by_id = user.id
            subject.updated_at = now
            audit(user, "activate" if subject.is_active else "deactivate", "class_subject", subject.id,
                  f"{'Activated' if subject.is_active else 'Deactivated'} {subject.subject_name} for {class_name} {semester}")
            message = "Subject is now active." if subject.is_active else "Subject is now inactive and hidden from students."
        elif action == "request_correction":
            offering = syllabus_offering(
                faculty, class_name, semester, current_academic_year(), specialisation
            )
            official = db.session.get(SyllabusSubject, request.form.get("syllabus_subject_id", type=int))
            # Only an official subject of this exact class and semester may be reported.
            if not official or official.id not in {item.id for item in official_subjects(offering)}:
                abort(404)
            values, error = parse_correction_form(request.form)
            if not error and SubjectCorrectionRequest.query.filter_by(
                syllabus_subject_id=official.id, requested_by_id=user.id, status="Pending"
            ).first():
                error = "You already have a pending correction request for this subject."
            if error:
                flash(error, "error")
                return back()
            correction = SubjectCorrectionRequest(
                syllabus_subject_id=official.id, faculty=faculty, class_name=class_name,
                semester=semester, subject_name=official.name, course_code=official.course_code or "",
                credits=official.credits or "", status="Pending", requested_by_id=user.id,
                created_at=now, **values,
            )
            db.session.add(correction)
            db.session.flush()
            audit(user, "request", "subject_correction", correction.id,
                  f"Correction requested for official subject {official.name} ({official.course_code or 'no code'})",
                  **values)
            message = "Correction request sent to the admin. The official entry stays as it is until the admin reviews it."
        else:
            abort(400)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("This subject already exists for this semester.", "error")
            return back()
        flash(message, "success")
        return back()

    subjects_list = ClassSubject.query.filter_by(
        faculty=faculty, class_name=class_name, semester=semester,
    ).order_by(ClassSubject.sort_order, ClassSubject.id).all()
    total_credits = sum(
        float(subject.credits) for subject in subjects_list
        if subject.is_active and re.fullmatch(r"\d+(\.\d+)?", subject.credits or "")
    )
    counts = {
        (row_faculty, row_class, row_semester): count
        for row_faculty, row_class, row_semester, count in db.session.query(
            ClassSubject.faculty, ClassSubject.class_name, ClassSubject.semester,
            db.func.count(ClassSubject.id),
        ).filter(ClassSubject.is_active.is_(True)).group_by(
            ClassSubject.faculty, ClassSubject.class_name, ClassSubject.semester
        )
    }
    offering = syllabus_offering(
        faculty, class_name, semester, current_academic_year(), specialisation
    )
    corrections = SubjectCorrectionRequest.query.filter_by(
        faculty=faculty, class_name=class_name, semester=semester,
    ).order_by(SubjectCorrectionRequest.created_at.desc()).limit(50).all()
    pending_ids = {item.syllabus_subject_id for item in corrections if item.status == "Pending"}
    official_list = official_subjects(offering)
    duplicate_ids = {
        subject.id for subject in subjects_list
        if any(is_same_subject(subject.subject_name, subject.course_code, item.name, item.course_code)
               for item in official_list)
    }
    return render_template(
        "class_subjects.html",
        faculty=faculty, class_name=class_name, semester=semester,
        semester_options=class_semesters(class_name),
        subjects=subjects_list,
        total_credits=total_credits,
        sees_all=staff_sees_all_classes(user),
        subject_counts=counts,
        offering=offering,
        official_list=official_list,
        corrections=corrections,
        pending_correction_ids=pending_ids,
        duplicate_ids=duplicate_ids,
        subject_source=class_subject_source,
    )


# --------------------------------------------------
# Admin: teacher accounts, semester mapping and scholarship catalogue
# --------------------------------------------------

def require_admin():
    user = login_required()
    if not user:
        return None, redirect(login_redirect_url())
    if user.role != "admin":
        abort(403)
    return user, None


@app.route("/admin/teachers", methods=["GET", "POST"])
def admin_teachers():
    user, response = require_admin()
    if response:
        return response
    temporary = None
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "create_missing":
            created = ensure_class_teacher_accounts()
            if not created:
                flash("All class teacher logins already exist.", "success")
                return redirect(url_for("admin_teachers"))
            audit(user, "create", "staff_account", None,
                  f"Created class teacher logins: {', '.join(sorted(created))}")
            db.session.commit()
            temporary = {"list": sorted(created.items())}
        elif action == "create_standard_missing":
            if not staff_sees_all_classes(user):
                abort(403)
            created, conflicts = provision_standard_class_teachers()
            if created:
                audit(user, "create", "staff_account", None,
                      f"Created {len(created)} standard class teacher logins: {', '.join(sorted(created))}")
                db.session.commit()
                flash(
                    f"Created {len(created)} standard class teacher login(s): {', '.join(sorted(created))}. "
                    "Teachers must change their initial password on first login.",
                    "success",
                )
            else:
                flash("No missing standard class teacher logins were created.", "info")
            if conflicts:
                flash(
                    f"Skipped {len(conflicts)} existing username(s) without overwriting: "
                    f"{', '.join(name for name, _, _ in conflicts)}.",
                    "warning",
                )
            return redirect(url_for("admin_teachers"))
        elif action == "create_teacher":
            if not staff_sees_all_classes(user):
                abort(404)
            username = request.form.get("new_username", "").strip().lower()
            password = request.form.get("new_password", "")
            class_choice = request.form.get("class_name", "").strip()
            faculty = next((name for name, classes in FACULTY_CLASSES.items() if class_choice in classes), None)
            specialisation = request.form.get("specialisation", "").strip()
            if faculty == BSC_FACULTY and specialisation:
                specialisation = canonical_bsc_specialisation(specialisation, enabled_only=False)
            else:
                specialisation = None
            error = None
            if not STAFF_USERNAME_PATTERN.fullmatch(username):
                error = "Username: 3-60 small letters or numbers (. _ - allowed), starting with a letter or number."
            elif User.query.filter(db.func.lower(User.username) == username).first():
                error = f"The username {username} is already taken."
            elif len(password) < 8:
                error = "The password must contain at least 8 characters."
            elif password != request.form.get("confirm_new_password", ""):
                error = "The two passwords do not match."
            elif class_choice != ALL_CLASSES and not faculty:
                error = "Choose a class for the new teacher."
            elif request.form.get("specialisation", "").strip() and faculty == BSC_FACULTY and not specialisation:
                error = "Choose a valid B.Sc. specialisation."
            if error:
                flash(error, "error")
                return redirect(url_for("admin_teachers"))
            teacher = User(
                username=username, role="teacher", password_hash=generate_password_hash(password),
                assigned_faculty=ALL_CLASSES if class_choice == ALL_CLASSES else faculty,
                assigned_class_name=class_choice,
                assigned_specialisation=specialisation if faculty == BSC_FACULTY else None,
                assigned_academic_year=None,
                is_active=True, must_change_password=False, created_at=datetime.now(timezone.utc),
            )
            db.session.add(teacher)
            db.session.flush()
            audit(user, "create", "staff_account", teacher.id,
                  f"Created teacher login {username} for {'all classes' if class_choice == ALL_CLASSES else class_choice}")
            db.session.commit()
            flash(f"Teacher login {username} created. It can log in now with the password you set.", "success")
            return redirect(url_for("admin_teachers"))
        elif action == "set_common_teacher_password":
            if not staff_sees_all_classes(user):
                abort(404)
            common = request.form.get("common_password", "")
            if len(common) < 8:
                flash("The common teacher password must contain at least 8 characters.", "error")
                return redirect(url_for("admin_teachers"))
            if common != request.form.get("confirm_common_password", ""):
                flash("The two passwords do not match.", "error")
                return redirect(url_for("admin_teachers"))
            teachers = (
                User.query.filter(User.role == "teacher", User.is_active.is_(True), User.id != user.id)
                .order_by(User.username).all()
            )
            common_hash = generate_password_hash(common)
            for teacher in teachers:
                teacher.password_hash = common_hash
                teacher.must_change_password = False
                teacher.failed_login_count = 0
                teacher.locked_until = None
            audit(user, "reset_password", "staff_account", None,
                  f"Set one common password for {len(teachers)} teacher logins",
                  usernames=[teacher.username for teacher in teachers])
            db.session.commit()
            flash(f"All {len(teachers)} active teacher logins now use the password you entered.", "success")
            return redirect(url_for("admin_teachers"))
        elif action == "reset_all_teachers":
            if not staff_sees_all_classes(user):
                abort(404)
            teachers = (
                User.query.filter(User.role == "teacher", User.is_active.is_(True), User.id != user.id)
                .order_by(User.username).all()
            )
            if not teachers:
                flash("There are no active teacher logins to reset.", "error")
                return redirect(url_for("admin_teachers"))
            new_passwords = []
            for teacher in teachers:
                password = generate_temporary_password()
                teacher.password_hash = generate_password_hash(password)
                teacher.must_change_password = True
                teacher.failed_login_count = 0
                teacher.locked_until = None
                new_passwords.append((teacher.username, password))
            audit(user, "reset_password", "staff_account", None,
                  f"Gave {len(teachers)} teacher logins new one-time passwords",
                  usernames=[name for name, _ in new_passwords])
            db.session.commit()
            temporary = {"list": new_passwords, "title": "New one-time passwords for every teacher login"}
        account = None if temporary else db.session.get(User, request.form.get("user_id", type=int))
        if temporary:
            pass
        elif (
            not account or account.role not in {"teacher", "admin"} or account.id == user.id
            or not (staff_sees_all_classes(user) or staff_can_manage_class(
                user, account.assigned_faculty, account.assigned_class_name))
        ):
            abort(404)
        if action in {"create_missing", "reset_all_teachers"}:
            pass  # the new one-time passwords are shown below
        elif action == "toggle":
            account.is_active = not account.is_active
            audit(user, "activate" if account.is_active else "deactivate", "staff_account", account.id,
                  f"{'Activated' if account.is_active else 'Deactivated'} {account.username}")
            db.session.commit()
            flash(f"{account.username} is now {'active' if account.is_active else 'inactive'}.", "success")
            return redirect(url_for("admin_teachers"))
        elif action == "reset":
            password = generate_temporary_password()
            account.password_hash = generate_password_hash(password)
            account.must_change_password = True
            audit(user, "reset_password", "staff_account", account.id,
                  f"Gave {account.username} a one-time password")
            db.session.commit()
            temporary = {"username": account.username, "password": password}
        elif action == "edit_login":
            if account.role != "teacher":
                abort(404)
            new_username = request.form.get("new_username", "").strip().lower()
            new_password = request.form.get("new_password", "")
            error = None
            rename = bool(new_username) and new_username != account.username
            if rename and not STAFF_USERNAME_PATTERN.fullmatch(new_username):
                error = "Username: 3-60 small letters or numbers (. _ - allowed), starting with a letter or number."
            elif rename and User.query.filter(db.func.lower(User.username) == new_username).first():
                error = f"The username {new_username} is already taken."
            elif new_password and len(new_password) < 8:
                error = "The password must contain at least 8 characters."
            elif new_password and new_password != request.form.get("confirm_new_password", ""):
                error = "The two passwords do not match."
            elif not rename and not new_password:
                error = "Type a new username or a new password to change."
            if error:
                flash(error, "error")
                return redirect(url_for("admin_teachers"))
            changes = []
            old_username = account.username
            if rename:
                changes.append(f"username {old_username} -> {new_username}")
                account.username = new_username
            if new_password:
                account.password_hash = generate_password_hash(new_password)
                account.must_change_password = False
                account.failed_login_count = 0
                account.locked_until = None
                changes.append("password set by the admin")
            audit(user, RENAME_LOGIN_ACTION if rename else "update", "staff_account", account.id,
                  f"Edited {account.username}: {'; '.join(changes)}", old_username=old_username)
            db.session.commit()
            flash(f"Saved. {account.username} can log in with "
                  f"{'the new password' if new_password else 'the same password as before'}.", "success")
            return redirect(url_for("admin_teachers"))
        elif action == "assign" and account.role == "teacher":
            faculty = request.form.get("faculty", "").strip()
            class_name = request.form.get("class_name", "").strip()
            raw_spec = request.form.get("specialisation", "").strip()
            spec = canonical_bsc_specialisation(raw_spec, enabled_only=False) if (faculty == BSC_FACULTY and raw_spec) else None
            if faculty not in FACULTIES or class_name not in FACULTY_CLASSES[faculty]:
                flash("Choose a valid faculty and class.", "error")
            elif faculty == BSC_FACULTY and raw_spec and not spec:
                flash("Choose a valid B.Sc. specialisation.", "error")
            else:
                spec_label = f" ({spec})" if spec else ""
                audit(user, "assign", "staff_account", account.id,
                      f"Assigned {account.username} to {class_name}{spec_label} (was {account.assigned_class_name or 'none'})")
                account.assigned_faculty = faculty
                account.assigned_class_name = class_name
                account.assigned_specialisation = spec
                account.assigned_academic_year = None
                db.session.commit()
                flash(f"{account.username} is assigned to {class_name}{spec_label}.", "success")
            return redirect(url_for("admin_teachers"))
        else:
            abort(400)
    staff_query = User.query.filter(User.role.in_(("teacher", "admin")))
    if not staff_sees_all_classes(user):
        staff_query = staff_query.filter(
            User.assigned_faculty == user.assigned_faculty,
            User.assigned_class_name == user.assigned_class_name,
        )
    accounts = staff_query.order_by(User.role, User.assigned_faculty, User.assigned_class_name, User.username).all()
    class_order = {
        class_name: index
        for index, (_, class_name, _) in enumerate(CLASS_TEACHER_ACCOUNTS)
    }
    accounts.sort(key=lambda account: (
        account.role != "teacher",
        class_order.get(account.assigned_class_name, -1 if account.assigned_class_name == ALL_CLASSES else 999),
        account.username,
    ))
    student_counts = dict(
        db.session.query(Student.class_name, db.func.count(Student.id))
        .filter(Student.is_deleted.is_(False)).group_by(Student.class_name).all()
    )
    submitted_counts = dict(
        db.session.query(Student.class_name, db.func.count(db.distinct(Student.id)))
        .join(SACRecord, SACRecord.student_id == Student.id)
        .filter(
            Student.is_deleted.is_(False),
            SACRecord.is_archived.is_(False),
            SACRecord.status.in_(SUBMITTED_SAC_STATUSES),
        )
        .group_by(Student.class_name).all()
    )
    existing_usernames = {account.username for account in accounts}
    existing_lower = {name.lower() for name in existing_usernames}
    renamed = renamed_class_logins()
    missing = [
        username for _, _, username in CLASS_TEACHER_ACCOUNTS
        if username not in existing_usernames and username not in renamed
    ]
    standard_missing = [
        username for _, _, username in STANDARD_CLASS_TEACHER_ACCOUNTS
        if username.lower() not in existing_lower and username not in renamed
    ]
    semester_mapping = [
        {
            "year": YEAR_LABELS[index],
            "classes": [name for names in FACULTY_CLASSES.values() for name in names if class_year_index(name) == index],
            "semesters": semesters,
        }
        for index, semesters in CLASS_SEMESTERS.items()
    ]
    return render_template(
        "admin_teachers.html",
        accounts=accounts,
        temporary=temporary,
        student_counts=student_counts,
        submitted_counts=submitted_counts,
        missing=missing if staff_sees_all_classes(user) else [],
        standard_missing=standard_missing if staff_sees_all_classes(user) else [],
        bsc_specialisations=BScSpecialisation.query.order_by(BScSpecialisation.name).all(),
        semester_mapping=semester_mapping,
        class_usernames={class_name: username for _, class_name, username in CLASS_TEACHER_ACCOUNTS},
        standard_class_usernames={class_name: username for _, class_name, username in STANDARD_CLASS_TEACHER_ACCOUNTS},
        can_reset_all=staff_sees_all_classes(user),
        all_classes=ALL_CLASSES,
    )


def parse_scheme_form(form):
    name = re.sub(r"\s+", " ", form.get("scheme_name") or "").strip()
    department = re.sub(r"\s+", " ", form.get("department") or "").strip()
    categories = [key for key in form.getlist("eligible_categories") if key in SCHEME_CATEGORY_LABELS]
    description = (form.get("description") or "").strip()
    academic_year = (form.get("academic_year") or "").strip()
    if not name or len(name) > 150:
        return None, "Enter the scheme name (up to 150 characters)."
    if not department or len(department) > 150:
        return None, "Enter the department (up to 150 characters)."
    if not categories:
        return None, "Choose at least one eligible category (or All categories)."
    if academic_year and not re.fullmatch(r"20\d{2}-\d{2}", academic_year):
        return None, "Academic year must look like 2026-27, or be left blank for every year."
    if len(description) > 1000:
        return None, "Description must be 1,000 characters or fewer."
    return {
        "scheme_name": name,
        "department": department,
        "eligible_categories": "ALL" if "ALL" in categories else ",".join(categories),
        "description": description,
        "academic_year": academic_year,
    }, None


def add_scholarship_scheme_record(values, now, sort_order):
    """Insert through legacy required columns when an old SQLite table has them."""
    if db.engine.dialect.name == "sqlite":
        columns = {column["name"] for column in inspect(db.engine).get_columns("scholarship_scheme")}
        if {"name", "categories", "source_url"} <= columns:
            result = db.session.execute(text(
                "INSERT INTO scholarship_scheme "
                "(name, department, categories, academic_year, is_active, source_url, "
                "description, scheme_name, eligible_categories, sort_order) VALUES "
                "(:name, :department, :categories, :academic_year, 1, '', "
                ":description, :scheme_name, :eligible_categories, :sort_order)"
            ), {
                **values,
                "name": values["scheme_name"],
                "categories": values["eligible_categories"],
                "sort_order": sort_order,
            })
            scheme = db.session.get(ScholarshipScheme, result.lastrowid)
            scheme.created_at = now
            scheme.updated_at = now
            return scheme
    scheme = ScholarshipScheme(
        **values, created_at=now, updated_at=now, is_active=True,
        sort_order=sort_order,
    )
    db.session.add(scheme)
    return scheme


@app.route("/admin/scholarships", methods=["GET", "POST"])
def admin_scholarships():
    user, response = require_admin()
    if response:
        return response
    if request.method == "POST":
        action = request.form.get("action", "add")
        now = datetime.now(timezone.utc)
        if action == "toggle":
            scheme = db.session.get(ScholarshipScheme, request.form.get("scheme_id", type=int)) or abort(404)
            scheme.is_active = not scheme.is_active
            scheme.updated_at = now
            audit(user, "activate" if scheme.is_active else "deactivate", "scholarship_scheme", scheme.id,
                  f"{'Activated' if scheme.is_active else 'Deactivated'} {scheme.scheme_name}")
            db.session.commit()
            flash(f"'{scheme.scheme_name}' is now {'active' if scheme.is_active else 'inactive'}.", "success")
            return redirect(url_for("admin_scholarships"))
        values, error = parse_scheme_form(request.form)
        if error:
            flash(error, "error")
            return redirect(url_for("admin_scholarships"))
        try:
            if action == "update":
                scheme = db.session.get(ScholarshipScheme, request.form.get("scheme_id", type=int)) or abort(404)
                for field, value in values.items():
                    setattr(scheme, field, value)
                scheme.updated_at = now
            elif action == "add":
                scheme = add_scholarship_scheme_record(
                    values, now,
                    (db.session.query(db.func.max(ScholarshipScheme.sort_order)).scalar() or 0) + 1,
                )
            else:
                abort(400)
            db.session.flush()
            audit(user, action, "scholarship_scheme", scheme.id,
                  f"{'Added' if action == 'add' else 'Updated'} scheme {values['scheme_name']} ({values['department']})",
                  **values)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("A scheme with this name already exists in this department.", "error")
            return redirect(url_for("admin_scholarships"))
        flash("Scholarship scheme saved.", "success")
        return redirect(url_for("admin_scholarships"))
    schemes = ScholarshipScheme.query.order_by(
        ScholarshipScheme.department, ScholarshipScheme.sort_order, ScholarshipScheme.id
    ).all()
    usage = dict(
        db.session.query(SACRecord.scholarship_scheme_id, db.func.count(SACRecord.id))
        .filter(SACRecord.scholarship_scheme_id.isnot(None))
        .group_by(SACRecord.scholarship_scheme_id).all()
    )
    return render_template(
        "admin_scholarships.html",
        schemes=schemes,
        usage=usage,
        departments=sorted({scheme.department for scheme in schemes if scheme.department}),
        category_labels=SCHEME_CATEGORY_LABELS,
        scheme_category_keys=scheme_category_keys,
        eligibility_note=SCHOLARSHIP_ELIGIBILITY_NOTE,
    )


CORRECTION_STATUSES = ("Pending", "Resolved", "Dismissed")


@app.route("/admin/subject-corrections", methods=["GET", "POST"])
def admin_subject_corrections():
    user, response = require_admin()
    if response:
        return response
    if request.method == "POST":
        correction = db.session.get(SubjectCorrectionRequest, request.form.get("request_id", type=int)) or abort(404)
        action = request.form.get("action", "")
        if action not in {"resolve", "dismiss"} or correction.status != "Pending":
            abort(400)
        note = re.sub(r"\s+", " ", request.form.get("admin_note") or "").strip()[:1000]
        correction.status = "Resolved" if action == "resolve" else "Dismissed"
        correction.admin_note = note
        correction.resolved_by_id = user.id
        correction.resolved_at = datetime.now(timezone.utc)
        audit(user, action, "subject_correction", correction.id,
              f"{correction.status} correction request for {correction.subject_name} "
              f"({correction.class_name} {correction.semester})", admin_note=note)
        db.session.commit()
        flash(
            "Request marked resolved. Correct the official entry on the SPPU Syllabus page if you have not yet."
            if action == "resolve" else "Request dismissed.",
            "success",
        )
        return redirect(url_for("admin_subject_corrections", status=request.args.get("status", "Pending")))
    status = request.args.get("status", "Pending")
    query = SubjectCorrectionRequest.query
    if status in CORRECTION_STATUSES:
        query = query.filter_by(status=status)
    else:
        status = "all"
    requests_list = query.order_by(SubjectCorrectionRequest.created_at.desc()).limit(200).all()
    pattern_ids = {
        item.id: item.syllabus_subject.pattern_id
        for item in requests_list if item.syllabus_subject is not None
    }
    return render_template(
        "admin_subject_corrections.html",
        requests_list=requests_list,
        status=status,
        statuses=CORRECTION_STATUSES,
        pattern_ids=pattern_ids,
        counts=dict(
            db.session.query(SubjectCorrectionRequest.status, db.func.count(SubjectCorrectionRequest.id))
            .group_by(SubjectCorrectionRequest.status).all()
        ),
    )


AUDIT_ENTITY_LABELS = {
    "syllabus_pattern": "University syllabus pattern",
    "syllabus_subject": "University official subject",
    "class_subject": "Class subject",
    "subject_correction": "Subject correction request",
    "scholarship_scheme": "Scholarship scheme",
    "staff_account": "Staff account",
}


@app.route("/admin/audit-log")
def admin_audit_log():
    user, response = require_admin()
    if response:
        return response
    entity = request.args.get("entity", "")
    actor = request.args.get("actor", "").strip()[:80]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    query = AuditLog.query
    if entity in AUDIT_ENTITY_LABELS:
        query = query.filter_by(entity_type=entity)
    else:
        entity = ""
    if actor:
        query = query.filter(AuditLog.actor_username.ilike(f"%{actor}%"))
    pagination = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).paginate(
        page=page, per_page=50, error_out=False
    )
    return render_template(
        "admin_audit_log.html",
        pagination=pagination,
        entity=entity,
        actor=actor,
        entity_labels=AUDIT_ENTITY_LABELS,
        filter_args={key: value for key, value in {"entity": entity, "actor": actor}.items() if value},
    )


@app.cli.command("provision-sac-teachers")
def provision_sac_teachers():
    """Create the missing class teacher logins (fybcssac / fybcssac123 style)."""
    created = ensure_class_teacher_accounts()
    click.echo(f"Created {len(created)} class teacher login(s): {', '.join(created) or 'none'}.")


@app.cli.command("provision-standard-teachers")
def provision_standard_teachers():
    """Create missing lowercase class teacher logins (fybcs, tybcs, etc.) without overwriting existing accounts."""
    created, conflicts = provision_standard_class_teachers()
    click.echo(f"Created {len(created)} standard class teacher login(s): {', '.join(created) or 'none'}.")
    if conflicts:
        conflict_list = ", ".join(f"{name} ({role})" for name, role, _ in conflicts)
        click.echo(f"Skipped {len(conflicts)} existing username(s) without overwriting: {conflict_list}.")


@app.cli.command("provision-class-staff")
@click.option(
    "--password-env",
    default=None,
    help="Environment variable holding the initial password for newly created accounts.",
)
def provision_class_staff(password_env):
    """Create or update one teacher and one admin account for every class."""
    shared_initial_password = None
    if password_env:
        shared_initial_password = os.getenv(password_env, "")
        if len(shared_initial_password) < 12:
            raise click.ClickException(
                f"{password_env} must be set to a password of at least 12 characters."
            )
    created = 0
    updated = 0
    try:
        for faculty, class_names in FACULTY_CLASSES.items():
            for class_name in class_names:
                for role, username in (
                    ("teacher", staff_class_username(class_name)),
                ):
                    account = User.query.filter_by(username=username).first()
                    if account and account.role != role:
                        raise click.ClickException(
                            f"Cannot provision {username}: existing account has a different role."
                        )
                    if account:
                        account.assigned_faculty = faculty
                        account.assigned_class_name = class_name
                        account.assigned_academic_year = None
                        updated += 1
                    else:
                        db.session.add(User(
                            username=username,
                            password_hash=generate_password_hash(
                                shared_initial_password or f"SAC@{username}"
                            ),
                            role=role,
                            assigned_faculty=faculty,
                            assigned_class_name=class_name,
                            is_active=True,
                            must_change_password=True,
                        ))
                        created += 1
        db.session.commit()
    except (IntegrityError, SQLAlchemyError) as error:
        db.session.rollback()
        raise click.ClickException(
            "Staff account provisioning failed; no changes were saved."
        ) from error
    except click.ClickException:
        db.session.rollback()
        raise

    click.echo(f"Class staff accounts provisioned. Created: {created}; updated: {updated}.")
    if shared_initial_password:
        click.echo(f"New accounts use the initial password stored in {password_env}; users must change it at first login.")
    else:
        click.echo("Initial passwords follow SAC@<username>; users must change them at first login.")


@app.cli.command("assign-staff")
@click.argument("username")
def assign_staff(username):
    """Assign an existing staff account to one faculty and class."""
    account = User.query.filter_by(username=username).first()
    if not account or account.role not in {"teacher", "admin"}:
        raise click.ClickException("No teacher or admin account has that username.")
    faculty = click.prompt("Faculty", type=click.Choice(FACULTIES, case_sensitive=True))
    class_name = click.prompt(
        "Class",
        type=click.Choice(FACULTY_CLASSES[faculty], case_sensitive=True),
    )
    account.assigned_faculty = faculty
    account.assigned_class_name = class_name
    account.assigned_academic_year = None
    db.session.commit()
    click.echo(f"{username} is assigned to {faculty} / {class_name}.")


@app.cli.command("set-staff-status")
@click.argument("username")
@click.argument("status", type=click.Choice(("active", "inactive"), case_sensitive=False))
def set_staff_status(username, status):
    """Activate or deactivate a teacher/admin account."""
    account = User.query.filter_by(username=username).first()
    if not account or account.role not in {"teacher", "admin"}:
        raise click.ClickException("No teacher or admin account has that username.")
    account.is_active = status.lower() == "active"
    db.session.commit()
    click.echo(f"{username} is now {status.lower()}.")


@app.cli.command("init-admin")
def init_admin():
    """Create the initial admin account once using: flask --app app init-admin."""
    username = "admin"
    existing_user = User.query.filter_by(username=username).first()
    if existing_user:
        if existing_user.role != "admin":
            raise click.ClickException(
                "The username 'admin' already belongs to a non-admin account."
            )
        click.echo("The admin account already exists; no changes were made.")
        return

    password = click.prompt("Admin password", hide_input=True, confirmation_prompt=True)
    if len(password) < 12:
        raise click.ClickException("Admin passwords must contain at least 12 characters.")

    admin_user = User(
        username=username,
        password_hash=generate_password_hash(password),
        role="admin",
        must_change_password=True,
    )
    db.session.add(admin_user)
    try:
        db.session.commit()
    except IntegrityError as error:
        db.session.rollback()
        existing_user = User.query.filter_by(username=username).first()
        if existing_user and existing_user.role == "admin":
            click.echo("The admin account already exists; no changes were made.")
            return
        raise click.ClickException("Could not create the initial admin account.") from error

    click.echo("Initial admin account created. Change its password after first login.")


@app.cli.command("reset-admin-password")
@click.option("--username", default="admin", show_default=True, help="Admin account to reset.")
def reset_admin_password(username):
    """Set a new password for a forgotten admin login: flask --app app reset-admin-password

    Point DATABASE_URL at the live database first. The password is typed hidden and
    is never stored anywhere except as a hash. The account is also unlocked.
    """
    account = User.query.filter_by(username=username.strip()).first()
    if not account or account.role != "admin":
        raise click.ClickException(f"No admin account named '{username}' was found in this database.")
    # A wrapper script may pass the password through the environment (read with visible * there).
    password = os.environ.pop("SAC_NEW_ADMIN_PASSWORD", "") or click.prompt(
        "New admin password", hide_input=True, confirmation_prompt=True
    )
    if len(password) < 12:
        raise click.ClickException("Admin passwords must contain at least 12 characters.")
    account.password_hash = generate_password_hash(password)
    account.must_change_password = False
    account.is_active = True
    account.failed_login_count = 0
    account.locked_until = None
    audit(None, "reset_password", "staff_account", account.id,
          f"Password of {account.username} reset from the server command line")
    db.session.commit()
    click.echo(f"Password for '{account.username}' updated and the account unlocked. You can log in now.")


# --------------------------------------------------
# Command to create an administrator account
# --------------------------------------------------

@app.cli.command("create-admin")
def create_admin():
    """Create an admin account using: flask --app app create-admin"""

    username = input("Admin username: ").strip()
    password = input("Admin password (8+ characters): ")

    if not username:
        print("Username cannot be empty.")
        return

    if len(password) < 8:
        print("Password must contain at least 8 characters.")
        return

    if User.query.filter_by(username=username).first():
        print("Username already exists.")
        return

    admin_user = User(
        username=username,
        password_hash=generate_password_hash(password),
        role="admin",
        assigned_faculty=os.getenv("ASSIGNED_FACULTY") or None,
        assigned_class_name=os.getenv("ASSIGNED_CLASS") or None,
        assigned_academic_year=os.getenv("ASSIGNED_ACADEMIC_YEAR") or None,
        must_change_password=True,
    )

    db.session.add(admin_user)
    db.session.commit()

    print("Admin account created successfully.")


@app.cli.command("create-teacher")
def create_teacher():
    """Create a teacher account using: flask --app app create-teacher"""

    username = input("Teacher username: ").strip()
    password = input("Teacher password (8+ characters): ")

    if not username:
        print("Username cannot be empty.")
        return

    if len(password) < 8:
        print("Password must contain at least 8 characters.")
        return

    if User.query.filter_by(username=username).first():
        print("This username already exists.")
        return

    teacher_user = User(
        username=username,
        password_hash=generate_password_hash(password),
        role="teacher",
        assigned_faculty=os.getenv("ASSIGNED_FACULTY") or None,
        assigned_class_name=os.getenv("ASSIGNED_CLASS") or None,
        assigned_academic_year=os.getenv("ASSIGNED_ACADEMIC_YEAR") or None,
        must_change_password=True,
    )

    db.session.add(teacher_user)
    db.session.commit()

    print("Teacher account created successfully.")

# --------------------------------------------------
# MahaDBT scholarship catalogue (first run only; then managed by the admin)
# --------------------------------------------------

DHE = "Directorate of Higher Education (DHE)"
SJSA = "Social Justice and Special Assistance Department"
TDD = "Tribal Development Department"
OBC_DEPT = "OBC, SEBC, VJNT and SBC Welfare Department"
MDD = "Minority Development Department"
DTE_DMER = "DTE / DMER (Technical and Medical Education)"
DEFAULT_SCHOLARSHIP_SCHEMES = (
    (DHE, "Rajarshi Chhatrapati Shahu Maharaj Shikshan Shulkh Shishyavrutti Scheme (EBC)", "OPEN,EWS,SEBC",
     "Tuition fee scholarship for economically backward students (Open / EWS / SEBC). Family income limit applies."),
    (DHE, "Applicable Open Category Fee Reimbursement Schemes", "OPEN,EWS",
     "Other fee reimbursement schemes for open-category students as notified on MahaDBT."),
    (DHE, "Dr. Punjabrao Deshmukh Vasatigruh Nirvah Bhatta Yojna (DHE)", "OPEN,EWS,SEBC",
     "Hostel maintenance allowance for students living away from home; parent occupation and income conditions apply."),
    (DHE, "State Government Open Merit Scholarship", "ALL", "Merit-based scholarship for all categories."),
    (DHE, "Eklavya Scholarship", "ALL", "Merit scholarship (mainly post-graduate arts, commerce and science); marks and income conditions apply."),
    (DHE, "Assistance to Meritorious Students scholarship - Senior Level", "ALL", "Merit scholarship for senior-level students."),
    (DHE, "Scholarship to Meritorious students possessing Mathematics /Physics", "ALL", "Merit scholarship for Mathematics / Physics students."),
    (DHE, "Education Concession to the Children of Ex-Servicemen", "ALL", "For children of ex-servicemen."),
    (DHE, "Education Concession to the Children Freedom Fighter", "ALL", "For children of freedom fighters."),
    (DHE, "Government Vidyaniketan Scholarship", "ALL", "For former students of Government Vidyaniketan schools."),
    (SJSA, "Government of India Post-Matric Scholarship", "SC", "Post-matric scholarship for Scheduled Caste students; family income limit applies."),
    (SJSA, "Post-Matric Tuition Fee and Examination Fee (Freeship)", "SC", "Tuition and examination fee freeship for SC students above the scholarship income limit."),
    (SJSA, "Rajarshri Chhatrapati Shahu Maharaj Merit Scholarship", "SC", "Merit scholarship for SC students (check the class / course eligibility on MahaDBT)."),
    (SJSA, "Post-Matric Scholarship for persons with disability", "ALL", "For students with a disability certificate (40% or more); all categories."),
    (TDD, "Post Matric Scholarship Scheme (Government Of India)", "ST", "Post-matric scholarship for Scheduled Tribe students; family income limit applies."),
    (TDD, "Tuition Fee & Exam Fee for Tribal Students (Freeship)", "ST", "Tuition and examination fee freeship for ST students."),
    (OBC_DEPT, "Post Matric Scholarship to OBC Students", "OBC", "Post-matric scholarship for OBC students; family income limit applies."),
    (OBC_DEPT, "Tuition Fees and Examination Fees to OBC Students", "OBC", "Tuition and examination fee reimbursement for OBC students."),
    (OBC_DEPT, "Applicable OBC Girls Scholarship Schemes", "OBC", "Fee schemes for OBC girl students as notified on MahaDBT (course and income conditions apply)."),
    (OBC_DEPT, "Post Matric Scholarship to VJNT Students", "VJNT", "Post-matric scholarship for VJ / NT students; family income limit applies."),
    (OBC_DEPT, "Tuition Fees and Examination Fees to VJNT Students", "VJNT", "Tuition and examination fee reimbursement for VJ / NT students."),
    (OBC_DEPT, "Post Matric Scholarship to SBC Students", "SBC", "Post-matric scholarship for SBC students; family income limit applies."),
    (OBC_DEPT, "Tuition Fees and Examination Fees to SBC Students", "SBC", "Tuition and examination fee reimbursement for SBC students."),
    (OBC_DEPT, "Applicable SEBC Scholarship Schemes", "SEBC", "Schemes for SEBC students as notified on MahaDBT."),
    (MDD, "State Minority Scholarship Part II (DHE)", "ALL", "For students from notified minority communities; income and marks conditions apply."),
    (MDD, "Applicable Minority Scholarship Schemes", "ALL", "Other minority community schemes as notified on MahaDBT."),
    (DTE_DMER, "Applicable DTE / DMER Schemes (professional courses)", "ALL", "For technical / medical professional courses only."),
)


def seed_bsc_specialisations():
    created = 0
    for name in BSC_SPECIALISATION_NAMES:
        if not BScSpecialisation.query.filter_by(name=name).first():
            db.session.add(BScSpecialisation(name=name, is_enabled=False))
            created += 1
    if created:
        db.session.commit()
    return created


def seed_scholarship_schemes():
    """Fill an empty scholarship catalogue once; afterwards the admin manages it."""
    if ScholarshipScheme.query.first():
        return 0
    now = datetime.now(timezone.utc)
    try:
        for order, (department, name, categories, description) in enumerate(DEFAULT_SCHOLARSHIP_SCHEMES, start=1):
            add_scholarship_scheme_record({
                "scheme_name": name, "department": department,
                "eligible_categories": categories, "description": description,
                "academic_year": "",
            }, now, order)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()  # seeded by another server instance at the same time
        return 0
    return len(DEFAULT_SCHOLARSHIP_SCHEMES)


def migrate_legacy_scholarship_scheme_sqlite(connection):
    """Add current catalogue fields while retaining legacy SQLite scheme data."""
    if connection.dialect.name != "sqlite":
        return
    columns = {
        column["name"] for column in inspect(connection).get_columns("scholarship_scheme")
    }
    missing = {"scheme_name", "eligible_categories", "sort_order"} - columns
    if not missing:
        return
    preparer = connection.dialect.identifier_preparer
    table = preparer.quote("scholarship_scheme")
    if "scheme_name" in missing:
        if "name" not in columns and connection.execute(text(
            f"SELECT COUNT(*) FROM {table}"
        )).scalar():
            raise RuntimeError("Existing scholarship schemes have no name column to migrate.")
        connection.execute(text(
            f"ALTER TABLE {table} ADD COLUMN scheme_name VARCHAR(150) NOT NULL DEFAULT ''"
        ))
        if "name" in columns:
            connection.execute(text(
                f"UPDATE {table} SET scheme_name = name"
            ))
    if "eligible_categories" in missing:
        connection.execute(text(
            f"ALTER TABLE {table} ADD COLUMN eligible_categories TEXT NOT NULL DEFAULT 'ALL'"
        ))
        if "categories" in columns:
            for scheme_id, legacy_categories in connection.execute(text(
                f"SELECT id, categories FROM {table}"
            )):
                keys = {
                    CATEGORY_SCHEME_KEY.get(label.strip(), label.strip().upper())
                    for label in (legacy_categories or "").replace("|", ",").split(",")
                    if label.strip()
                }
                # Minority status can apply across caste categories in this form.
                if not keys or keys & {"*", "MINORITY", "ALL"}:
                    keys = {"ALL"}
                else:
                    keys &= set(SCHEME_CATEGORY_KEYS)
                    if not keys:
                        keys = {"ALL"}
                connection.execute(text(
                    f"UPDATE {table} SET eligible_categories = :categories WHERE id = :id"
                ), {"categories": ",".join(sorted(keys)), "id": scheme_id})
    if "sort_order" in missing:
        connection.execute(text(
            f"ALTER TABLE {table} ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"
        ))
        connection.execute(text(f"UPDATE {table} SET sort_order = id"))


# --------------------------------------------------
# Create database tables and run application
# --------------------------------------------------

with app.app_context():
    db.create_all()
    migrations = {
        "user": {
            "email": "VARCHAR(254)",
            "assigned_faculty": "VARCHAR(100)",
            "assigned_class_name": "VARCHAR(100)",
            "assigned_specialisation": "VARCHAR(80)",
            "assigned_academic_year": "VARCHAR(20)",
            "is_active": "BOOLEAN NOT NULL DEFAULT TRUE",
            "must_change_password": "BOOLEAN NOT NULL DEFAULT FALSE",
            "created_at": "TIMESTAMP WITH TIME ZONE",
            "failed_login_count": "INTEGER NOT NULL DEFAULT 0",
            "locked_until": "TIMESTAMP WITH TIME ZONE",
        },
        "student": {
            "specialisation": "VARCHAR(80)",
            "aadhaar_number": "VARCHAR(12)",
            "photo_filename": "VARCHAR(255)",
            "mother_name": "VARCHAR(150) DEFAULT ''",
            "father_name": "VARCHAR(150) DEFAULT ''",
            "guardian_name": "VARCHAR(150) DEFAULT ''",
            "date_of_birth": "VARCHAR(30) DEFAULT ''",
            "gender": "VARCHAR(20) DEFAULT ''",
            "is_deleted": "BOOLEAN NOT NULL DEFAULT FALSE",
            "deleted_at": "TIMESTAMP WITH TIME ZONE",
            "deleted_by_id": "INTEGER",
            "deletion_reason": "VARCHAR(100)",
            "deletion_note": "TEXT",
            "current_semester": "VARCHAR(30)",
        },
        "sac_record": {
            "specialisation": "VARCHAR(80)",
            "student_photo": "VARCHAR(255)",
            "student_signature": "VARCHAR(255)",
            "teacher_approved_by_id": "INTEGER",
            "teacher_approved_at": "TIMESTAMP WITH TIME ZONE",
            "sgpa": "VARCHAR(30) DEFAULT ''",
            "cgpa": "VARCHAR(30) DEFAULT ''",
            "grade": "VARCHAR(30) DEFAULT ''",
            "division": "VARCHAR(30) DEFAULT ''",
            "course_name": "VARCHAR(100) DEFAULT ''",
            "approved_by_id": "INTEGER",
            "approved_at": "TIMESTAMP WITH TIME ZONE",
            "rejected_by_id": 'INTEGER REFERENCES "user"(id)',
            "rejected_at": "TIMESTAMP WITH TIME ZONE",
            "submitted_at": "TIMESTAMP WITH TIME ZONE",
            "is_archived": "BOOLEAN NOT NULL DEFAULT FALSE",
            "archived_at": "TIMESTAMP WITH TIME ZONE",
            "archived_by_id": "INTEGER",
            "faculty": "VARCHAR(100)",
            "class_name": "VARCHAR(100)",
            "scholarship_scheme_id": "INTEGER",
            "scholarship_department": "VARCHAR(150)",
            "reviewed_by_id": "INTEGER",
            "reviewed_at": "TIMESTAMP WITH TIME ZONE",
            "rejection_reason": "TEXT",
        },
        "syllabus_subject": {
            "option_label": "VARCHAR(100)",
            "specialisation": "VARCHAR(80)",
            "identity_key": "VARCHAR(160) NOT NULL DEFAULT ''",
        },
        "elective_group_rule": {
            "specialisation": "VARCHAR(80)",
        },
        "syllabus_pattern": {
            "university_name": f"VARCHAR(150) DEFAULT '{DEFAULT_UNIVERSITY}'",
            "effective_to": "INTEGER",
        },
        "student_subject": {
            "marks_obtained": "VARCHAR(20) DEFAULT ''",
            "maximum_marks": "VARCHAR(20) DEFAULT ''",
            "catalog_subject_id": "INTEGER",
            "class_subject_id": "INTEGER",
            "subject_type": "VARCHAR(20) DEFAULT ''",
            "grade": "VARCHAR(30) DEFAULT ''",
            "result": "VARCHAR(30) DEFAULT ''",
        },
    }
    with db.engine.begin() as connection:
        migrate_legacy_scholarship_scheme_sqlite(connection)
        preparer = connection.dialect.identifier_preparer
        for table, columns in migrations.items():
            existing_columns = {
                column["name"]
                for column in inspect(db.engine).get_columns(table)
            }
            for column, column_type in columns.items():
                if column not in existing_columns:
                    connection.execute(text(
                        f"ALTER TABLE {preparer.quote(table)} "
                        f"ADD COLUMN {preparer.quote(column)} {column_type}"
                    ))
        existing_subjects = connection.execute(text(
            "SELECT id, course_code, name, elective_group, option_label, identity_key "
            "FROM syllabus_subject"
        )).mappings().all()
        for subject in existing_subjects:
            if not subject["identity_key"]:
                key = syllabus_identity(subject)
                connection.execute(text(
                    "UPDATE syllabus_subject SET identity_key = :key WHERE id = :id"
                ), {"key": key, "id": subject["id"]})
        # Existing records are kept intact. A database identity index is added only
        # when old rows do not already conflict under the new academic identity.
        collisions = connection.execute(text(
            "SELECT pattern_id, faculty, class_name, semester, COALESCE(specialisation, ''), "
            "identity_key, COUNT(*) FROM syllabus_subject GROUP BY pattern_id, faculty, "
            "class_name, semester, COALESCE(specialisation, ''), identity_key HAVING COUNT(*) > 1"
        )).first()
        if not collisions:
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_syllabus_subject_academic_identity "
                "ON syllabus_subject (pattern_id, faculty, class_name, semester, "
                "COALESCE(specialisation, ''), identity_key)"
            ))
        else:
            app.logger.warning("Existing syllabus duplicates need review before creating the specialisation identity index.")
        connection.execute(text(
            "UPDATE sac_record SET submitted_at = created_at "
            "WHERE submitted_at IS NULL AND status IN "
            "('Submitted', 'Under Verification', 'Approved', 'Rejected', "
            "'Correction Required', 'Teacher Approved')"
        ))
        # "Previous Semester Result" needs room for "Not Applicable" (widening keeps all data).
        if connection.dialect.name == "postgresql":
            pass_status_length = connection.execute(text(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_name = 'sac_record' AND column_name = 'pass_status'"
            )).scalar()
            if pass_status_length is not None and pass_status_length < 30:
                connection.execute(text(
                    "ALTER TABLE sac_record ALTER COLUMN pass_status TYPE VARCHAR(30)"
                ))
            # University baskets such as "Vocational Skill (VSC)" are longer than 10 letters.
            for vertical_table in ("subject", "student_subject"):
                vertical_length = connection.execute(text(
                    "SELECT character_maximum_length FROM information_schema.columns "
                    "WHERE table_name = :table AND column_name = 'vertical'"
                ), {"table": vertical_table}).scalar()
                if vertical_length is not None and vertical_length < 150:
                    connection.execute(text(
                        f"ALTER TABLE {vertical_table} ALTER COLUMN vertical TYPE VARCHAR(150)"
                    ))
        # Record which faculty and class each existing card belongs to (only fills blanks).
        connection.execute(text(
            "UPDATE sac_record SET faculty = (SELECT student.faculty FROM student "
            "WHERE student.id = sac_record.student_id) WHERE faculty IS NULL"
        ))
        connection.execute(text(
            "UPDATE sac_record SET class_name = (SELECT student.class_name FROM student "
            "WHERE student.id = sac_record.student_id) WHERE class_name IS NULL"
        ))
    USER_EMAIL_INDEX.create(
        bind=db.engine, checkfirst=True
    )
    ensure_sac_record_identity_index()
    seed_bsc_specialisations()
    try:
        seed_scholarship_schemes()
        if os.getenv("CLASS_TEACHER_LOGINS", "true").strip().lower() != "false":
            ensure_class_teacher_accounts()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Could not seed scholarship schemes or class teacher logins.")


def ensure_local_admin(reset_passwords=True):
    """Local development convenience: easy all-classes admin and teacher logins.

    Runs only from `python app.py` outside production, never under gunicorn.
    """
    # A hosted site sets its own passwords (EASY_ADMIN_PASSWORD / EASY_TEACHER_PASSWORD),
    # because the easy defaults are written in this public repository.
    overrides = {
        "admin": os.getenv("EASY_ADMIN_PASSWORD", "").strip(),
        "teacher": os.getenv("EASY_TEACHER_PASSWORD", "").strip(),
    }
    with app.app_context():
        for username, default_password, role in LOCAL_STAFF_LOGINS:
            password = overrides.get(username) or default_password
            shown_password = "(set in EASY_*_PASSWORD)" if overrides.get(username) else password
            account = User.query.filter_by(username=username).first()
            if account and account.role != role:
                print(f"Local {role} skipped: '{username}' belongs to a {account.role} account.")
                continue
            if not account:
                account = User(username=username, role=role)
                db.session.add(account)
                account.password_hash = generate_password_hash(password)
                account.must_change_password = False
            elif reset_passwords:
                account.password_hash = generate_password_hash(password)
                account.must_change_password = False
            elif not account.is_active:
                print(f"Local {role} '{username}' is deactivated; left unchanged.")
                continue
            account.assigned_faculty = ALL_CLASSES
            account.assigned_class_name = ALL_CLASSES
            account.assigned_academic_year = None
            account.is_active = True
            print(f"Local {role} login -> username: {username}  password: {shown_password}")
        db.session.commit()
        print("Admin: /admin/login   Teacher: /teacher/login")
        load_bundled_syllabus(verify=True, publish=True)
        ensure_simple_class_teachers(reset_passwords=False)


def seed_demo_data():
    """Fill an empty demo database with sample students and SAC cards."""
    with app.app_context():
        if Student.query.first():
            return
        now = datetime.now(timezone.utc)
        reviewer = User.query.filter_by(username="teacher").first()
        samples = [
            ("Sakshi Deshmukh", "BCA", "FYBCA", "Submitted"),
            ("Pooja Jadhav", "BCS / B.Sc. Computer Science", "SYBCS", "Approved"),
            ("Snehal Pawar", "B.Com.", "SYBCom", "Rejected"),
            ("Aarti Shinde", "B.Sc.", "TYBSc", "Submitted"),
            ("Komal Gaikwad", "B.A.", "FYBA", "Approved"),
            ("Priya Kale", "BCS / B.Sc. Computer Science", "SYBCS", "Draft"),
            ("Rutuja More", "BCA", "SYBCA", "Teacher Approved"),
            ("Neha Kadam", "B.Com.", "FYBCom", "Approved"),
        ]
        for index, (name, faculty, class_name, status) in enumerate(samples):
            email = DEMO_STUDENT_EMAIL if index == 1 else f"demo{index + 1}@example.com"
            user = User(
                username=email,
                email=email,
                password_hash=generate_password_hash(DEMO_STUDENT_PASSWORD),
                role="student",
            )
            db.session.add(user)
            db.session.flush()
            student = Student(
                user_id=user.id, name=name, faculty=faculty, class_name=class_name,
                roll_no=str(101 + index), mobile=f"98000000{index:02d}",
            )
            db.session.add(student)
            db.session.flush()
            record = SACRecord(
                student_id=student.id, academic_year="2026-27", semester="Semester I",
                status=status, category="Open / General",
            )
            if status != "Draft":
                record.submitted_at = now - timedelta(days=index + 1)
            if status == "Approved":
                record.approved_at = now - timedelta(hours=index)
            if status == "Teacher Approved" and reviewer:
                record.teacher_approved_by_id = reviewer.id
                record.teacher_approved_at = now
            if status == "Rejected":
                record.rejected_at = now
                record.remarks = "Fee receipt is missing. Please upload and resubmit."
                if reviewer:
                    record.rejected_by_id = reviewer.id
            db.session.add(record)
            if index == 1:
                # Demo student: last semester approved, current semester ready for subject selection.
                record.academic_year, record.semester = "2025-26", "Semester II"
                db.session.add(SACRecord(
                    student_id=student.id, academic_year="2026-27", semester="Semester III",
                    status="Draft", category="Open / General", admission_date="2026-07-01",
                    fees_paid="0", balance="0", scholarship_applied="No", spascsc_previous="No",
                    pass_status="Yes", atkt="No", percentage="75",
                ))
        db.session.commit()


if DEMO_MODE:
    ensure_local_admin()
    seed_demo_data()
elif EASY_STAFF_LOGINS:
    # Hosted site with a real database: create missing logins once, keep changed passwords.
    with app.app_context():
        try:
            ensure_local_admin(reset_passwords=False)
            load_bundled_syllabus(verify=True, publish=True)
            ensure_simple_class_teachers(reset_passwords=False)
        except (IntegrityError, SQLAlchemyError):
            db.session.rollback()
elif IS_PRODUCTION:
    # Production (Vercel / Render): ensure bundled official syllabi and class teachers exist.
    with app.app_context():
        try:
            load_bundled_syllabus(verify=True, publish=True)
            ensure_simple_class_teachers(reset_passwords=False)
        except (IntegrityError, SQLAlchemyError):
            db.session.rollback()


if __name__ == "__main__":
    if not IS_PRODUCTION:
        ensure_local_admin()
    app.run(
        debug=not IS_PRODUCTION and os.getenv("FLASK_DEBUG", "").lower() == "true"
    )
