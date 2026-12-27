import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, text
from werkzeug.datastructures import FileStorage

TEST_ROOT = tempfile.mkdtemp(prefix="sac-workflow-tests-")
os.environ["LOCALAPPDATA"] = TEST_ROOT
os.environ["DATABASE_URL"] = (
    "sqlite:///" + str(Path(TEST_ROOT) / "tests.db").replace("\\", "/")
)
os.environ["SECRET_KEY"] = "isolated-test-secret"
os.environ["APP_ENV"] = "testing"
os.environ.pop("UPLOAD_DIR", None)

import app as sac

sac.app.config.update(TESTING=True, CSRF_ENABLED=False)


def tearDownModule():
    with sac.app.app_context():
        sac.db.session.remove()
        sac.db.engine.dispose()
    shutil.rmtree(TEST_ROOT, ignore_errors=True)


class LegacyScholarshipMigrationTests(unittest.TestCase):
    def test_legacy_columns_are_backfilled_once(self):
        engine = create_engine('sqlite://')
        try:
            with engine.begin() as connection:
                connection.execute(text(
                    'CREATE TABLE scholarship_scheme ('
                    'id INTEGER PRIMARY KEY, name VARCHAR(150) NOT NULL, '
                    'categories VARCHAR(500) NOT NULL)'
                ))
                connection.execute(text(
                    "INSERT INTO scholarship_scheme (id, name, categories) VALUES "
                    "(1, 'Legacy SC scheme', 'Scheduled Caste (SC)'), "
                    "(2, 'Legacy minority scheme', 'Minority')"
                ))
                sac.migrate_legacy_scholarship_scheme_sqlite(connection)
                sac.migrate_legacy_scholarship_scheme_sqlite(connection)
                rows = connection.execute(text(
                    'SELECT id, name, categories, scheme_name, eligible_categories, '
                    'sort_order FROM scholarship_scheme ORDER BY id'
                )).all()
            self.assertEqual(rows, [
                (1, 'Legacy SC scheme', 'Scheduled Caste (SC)', 'Legacy SC scheme', 'SC', 1),
                (2, 'Legacy minority scheme', 'Minority', 'Legacy minority scheme', 'ALL', 2),
            ])
        finally:
            engine.dispose()


class WorkflowFixture:
    def valid_profile_values(self):
        return {
            "name": "Test Student",
            "devanagari_name": "परीक्षण विद्यार्थी",
            "mother_name": "आईचे नाव",
            "father_name": "वडिलांचे नाव",
            "faculty": "B.Sc.",
            "class_name": "FYBSc",
            "roll_no": "12",
            "mobile": "9876543210",
            "parent_mobile": "9876543211",
            "address": "College Road, Pune",
        }

    def valid_academic_values(self):
        return {
            "admission_date": "2026-07-01",
            "category": sac.CATEGORIES[0],
            "fees_paid": "0",
            "balance": "0",
            "scholarship_applied": "No",
            "spascsc_previous": "No",
            "pass_status": "Pass",
            "atkt": "No",
            "percentage": "80",
            "hostel_type": "Up Down",
        }

    def setUp(self):
        with sac.app.app_context():
            sac.db.drop_all()
            sac.db.create_all()
            sac.seed_bsc_specialisations()

            self.student = sac.User(
                username="student-test",
                email="student@example.edu",
                password_hash=sac.generate_password_hash("student-password"),
                role="student",
            )
            self.student.student = sac.Student(name="Test Student")
            self.student.student.faculty = "B.Sc."
            self.student.student.class_name = "FYBSc"
            self.teacher = sac.User(
                username="teacher-test",
                password_hash=sac.generate_password_hash("teacher-password"),
                role="teacher",
                assigned_faculty="B.Sc.",
                assigned_class_name="FYBSc",
            )
            sac.db.session.add_all([self.student, self.teacher])
            sac.db.session.flush()
            self.teacher_id = self.teacher.id

            self.record = sac.SACRecord(
                student_id=self.student.student.id,
                status="Submitted",
            )
            sac.db.session.add(self.record)
            sac.db.session.commit()
            self.record_id = self.record.id
            self.student_profile_id = self.student.student.id
            self.student_client = sac.app.test_client()
            self.teacher_client = sac.app.test_client()

    def tearDown(self):
        with sac.app.app_context():
            sac.db.session.remove()


class SACWorkflowTests(WorkflowFixture, unittest.TestCase):
    def test_admin_creates_and_filters_independent_semester_cards(self):
        with sac.app.app_context():
            admin = sac.User(
                username="card-admin",
                password_hash=sac.generate_password_hash("admin-password"),
                role="admin",
                assigned_faculty="B.Sc.",
                assigned_class_name="FYBSc",
            )
            sac.db.session.add(admin)
            sac.db.session.commit()
            student_id = self.student_profile_id

        admin_client = sac.app.test_client()
        login = admin_client.post(
            "/admin/login",
            data={"username": "card-admin", "password": "admin-password"},
        )
        self.assertEqual(login.status_code, 302)
        form = admin_client.get(f"/admin/sac/new?student_id={student_id}")
        self.assertEqual(form.status_code, 200)
        self.assertIn(b"Create New SAC Card", form.data)
        self.assertIn(b'<option value="Semester II"', form.data)
        self.assertNotIn(b'<option value="Semester III"', form.data)
        self.assertNotIn(b'<option value="Semester VII"', form.data)

        first_card = admin_client.post(
            "/admin/sac/new",
            data={
                "student_id": str(student_id),
                "academic_year": "2026-27",
                "semester": "Semester II",
            },
        )
        self.assertEqual(first_card.status_code, 302)
        self.assertIn("/admin/applications/", first_card.location)
        first_card_id = int(first_card.location.rsplit("/", 1)[1])
        first_card_number = f"SAC-202627-{first_card_id:05d}".encode()

        duplicate = admin_client.post(
            "/admin/sac/new",
            data={
                "student_id": str(student_id),
                "academic_year": "2026-27",
                "semester": "Semester II",
            },
        )
        self.assertEqual(duplicate.status_code, 200)
        self.assertIn(b"already exists", duplicate.data)
        self.assertIn(first_card_number, duplicate.data)

        wrong_year_semester = admin_client.post(
            "/admin/sac/new",
            data={
                "student_id": str(student_id),
                "academic_year": "2026-27",
                "semester": "Semester III",
            },
        )
        self.assertEqual(wrong_year_semester.status_code, 200)
        self.assertIn(b"For FYBSc, choose", wrong_year_semester.data)

        another_semester = admin_client.post(
            "/admin/sac/new",
            data={
                "student_id": str(student_id),
                "academic_year": "2025-26",
                "semester": "Semester II",
            },
        )
        self.assertEqual(another_semester.status_code, 302)
        second_card_id = int(another_semester.location.rsplit("/", 1)[1])
        self.assertNotEqual(first_card_id, second_card_id)

        with sac.app.app_context():
            records = sac.SACRecord.query.filter_by(
                student_id=student_id,
                academic_year="2026-27",
            ).all()
            self.assertEqual(
                {record.semester for record in records},
                {"Semester I", "Semester II"},
            )
            original = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(
                (original.status, original.semester),
                ("Submitted", "Semester I"),
            )
            index_names = {
                index["name"]
                for index in sac.inspect(sac.db.engine).get_indexes("sac_record")
            }
            self.assertIn("uq_sac_student_academic_year_semester", index_names)

            with self.assertRaises(sac.IntegrityError):
                sac.db.session.add(sac.SACRecord(
                    student_id=student_id,
                    academic_year="2026-27",
                    semester="Semester II",
                ))
                sac.db.session.commit()
            sac.db.session.rollback()

        semester_view = admin_client.get(
            "/admin/applications?status=all&academic_year=2026-27"
            "&semester=Semester%20II"
        )
        self.assertEqual(semester_view.status_code, 200)
        self.assertIn(first_card_number, semester_view.data)
        self.assertNotIn(f"SAC-202526-{second_card_id:05d}".encode(), semester_view.data)

        student_detail = admin_client.get(f"/admin/students/{student_id}")
        self.assertIn(first_card_number, student_detail.data)
        self.assertIn(f"SAC-202526-{second_card_id:05d}".encode(), student_detail.data)

        self.teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        teacher_view = self.teacher_client.get(
            "/admin/applications?status=all&academic_year=2025-26"
            "&semester=Semester%20II"
        )
        self.assertEqual(teacher_view.status_code, 200)
        self.assertIn(f"SAC-202526-{second_card_id:05d}".encode(), teacher_view.data)

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        logo = (
            Path(sac.BASE_DIR) / "static" / "images" / "college_logo.png"
        ).read_bytes()
        profile_response = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(logo), "student.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(profile_response.status_code, 302)
        duplicate_student_card = self.student_client.post(
            "/sac/new",
            data={"academic_year": "2026-27", "semester": "Semester II"},
        )
        self.assertEqual(duplicate_student_card.status_code, 302)
        self.assertIn("/profile", duplicate_student_card.location)
        profile = self.student_client.get("/profile")
        self.assertIn(f"SAC-202627-{self.record_id:05d}".encode(), profile.data)
        self.assertIn(first_card_number, profile.data)
        self.assertIn(f"SAC-202526-{second_card_id:05d}".encode(), profile.data)

        self.assertEqual(
            self.teacher_client.get(
                f"/admin/sac/new?student_id={student_id}"
            ).status_code,
            403,
        )

    def test_student_creates_next_semester_without_admin_and_submits_to_teacher(self):
        academic_year = sac.current_academic_year()
        with sac.app.app_context():
            previous_record = sac.db.session.get(sac.SACRecord, self.record_id)
            previous_record.academic_year = academic_year
            previous_record.semester = "Semester I"
            previous_record.status = "Approved"
            previous_record.approved_at = sac.datetime.now(sac.timezone.utc)
            sac.db.session.commit()

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        logo = (
            Path(sac.BASE_DIR) / "static" / "images" / "college_logo.png"
        ).read_bytes()
        profile_response = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(logo), "student.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(profile_response.status_code, 302)

        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.prn = "PRN-FORM-GET-TEST"
            sac.db.session.commit()

        profile = self.student_client.get("/profile")
        self.assertIn(b"Create New SAC Card", profile.data)
        self.assertIn(b"Existing SAC Card applications", profile.data)
        legacy_dashboard = self.student_client.get("/dashboard")
        self.assertEqual(legacy_dashboard.status_code, 302)
        self.assertIn("/profile", legacy_dashboard.location)
        form = self.student_client.get("/sac/new")
        self.assertEqual(form.status_code, 200)
        # FY student: only Semester 1 and Semester 2 of the first year are offered.
        self.assertIn(b'<option value="Semester I"', form.data)
        self.assertIn(b'<option value="Semester II"', form.data)
        self.assertNotIn(b'<option value="Semester III"', form.data)
        self.assertNotIn(b'<option value="Semester VII"', form.data)
        self.assertIn(b"Semester 2 (Sem II)", form.data)
        self.assertIn(academic_year.encode(), form.data)

        for wrong_semester in ("Semester VII", "Semester III"):
            invalid_semester = self.student_client.post(
                "/sac/new",
                data={"academic_year": academic_year, "semester": wrong_semester},
            )
            self.assertEqual(invalid_semester.status_code, 200)
            self.assertIn(b"For FYBSc, choose Semester 1 (Sem I) or Semester 2 (Sem II).", invalid_semester.data)

        created = self.student_client.post(
            "/sac/new",
            data={
                "student_id": "99999",
                "academic_year": academic_year,
                "semester": "Semester II",
            },
        )
        self.assertEqual(created.status_code, 302)
        self.assertIn("/sac/", created.location)
        second_record_id = int(created.location.rstrip("/").rsplit("/", 2)[1])
        self.assertEqual(
            self.student_client.post(
                created.location,
                data=self.valid_academic_values(),
            ).status_code,
            302,
        )
        self.assertEqual(
            self.student_client.post(
                f"/sac/{second_record_id}/submit"
            ).status_code,
            302,
        )

        duplicate = self.student_client.post(
            "/sac/new",
            data={"academic_year": academic_year, "semester": "Semester II"},
        )
        self.assertEqual(duplicate.status_code, 302)
        self.assertIn("/profile", duplicate.location)
        with sac.app.app_context():
            second_record = sac.db.session.get(sac.SACRecord, second_record_id)
            previous_record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(second_record.student_id, self.student_profile_id)
            self.assertEqual(second_record.status, "Submitted")
            self.assertEqual(previous_record.status, "Approved")
            self.assertEqual(
                sac.SACRecord.query.filter_by(
                    student_id=self.student_profile_id,
                    academic_year=academic_year,
                    semester="Semester II",
                ).count(),
                1,
            )

        teacher_login = self.teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        self.assertEqual(teacher_login.status_code, 302)
        teacher_queue = self.teacher_client.get(
            "/admin/applications?status=pending&semester=Semester%20II"
        )
        self.assertEqual(teacher_queue.status_code, 200)
        card_number = f"SAC-{academic_year.replace('-', '')}-{second_record_id:05d}"
        self.assertIn(card_number.encode(), teacher_queue.data)
        self.assertEqual(
            self.teacher_client.post(
                f"/teacher/sac/{second_record_id}/approve"
            ).status_code,
            302,
        )
        with sac.app.app_context():
            self.assertEqual(
                sac.db.session.get(sac.SACRecord, second_record_id).status,
                "Teacher Approved",
            )
            self.assertEqual(
                sac.db.session.get(sac.SACRecord, self.record_id).status,
                "Approved",
            )

    def test_existing_duplicate_semester_records_are_preserved(self):
        with sac.app.app_context():
            with sac.db.engine.begin() as connection:
                connection.execute(sac.text(
                    "DROP INDEX uq_sac_student_academic_year_semester"
                ))
            legacy_duplicate = sac.SACRecord(
                student_id=self.student_profile_id,
                academic_year="2026-27",
                semester="Semester I",
                status="Approved",
            )
            sac.db.session.add(legacy_duplicate)
            sac.db.session.commit()
            duplicate_id = legacy_duplicate.id

            sac.ensure_sac_record_identity_index()
            index_names = {
                index["name"]
                for index in sac.inspect(sac.db.engine).get_indexes("sac_record")
            }
            self.assertNotIn(
                "uq_sac_student_academic_year_semester", index_names
            )
            records = sac.SACRecord.query.filter_by(
                student_id=self.student_profile_id,
                academic_year="2026-27",
                semester="Semester I",
            ).order_by(sac.SACRecord.id).all()
            self.assertEqual(
                [(record.id, record.status) for record in records],
                [(self.record_id, "Submitted"), (duplicate_id, "Approved")],
            )
            admin = sac.User(
                username="legacy-card-admin",
                password_hash=sac.generate_password_hash("admin-password"),
                role="admin",
                assigned_faculty="B.Sc.",
                assigned_class_name="FYBSc",
            )
            sac.db.session.add(admin)
            sac.db.session.commit()

        admin_client = sac.app.test_client()
        admin_client.post(
            "/admin/login",
            data={"username": "legacy-card-admin", "password": "admin-password"},
        )
        response = admin_client.post(
            "/admin/sac/new",
            data={
                "student_id": str(self.student_profile_id),
                "academic_year": "2026-27",
                "semester": "Semester I",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"already exists", response.data)
        with sac.app.app_context():
            self.assertEqual(
                sac.SACRecord.query.filter_by(
                    student_id=self.student_profile_id,
                    academic_year="2026-27",
                    semester="Semester I",
                ).count(),
                2,
            )

    def test_homepage_uses_existing_routes_and_live_database_statistics(self):
        response = sac.app.test_client().get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Welcome to", response.data)
        self.assertIn(b"SAC Management System", response.data)
        self.assertIn(b"Student Academic Card (SAC)", response.data)
        self.assertIn(b"href=\"/register\"", response.data)
        self.assertIn(b"href=\"/login\"", response.data)
        self.assertIn(b"href=\"/teacher/login\"", response.data)
        self.assertIn(b"href=\"/admin/login\"", response.data)
        self.assertEqual(response.data.count(b'aria-roledescription="slide"'), 6)
        self.assertIn(b"data-slide-previous", response.data)
        self.assertIn(b"data-slide-next", response.data)
        self.assertIn(b'data-section-link="about-sac"', response.data)
        for photo_name in (
            "college-entrance.jpg",
            "appasaheb-pawar-research-institute.jpg",
            "college-arched-building.jpg",
            "college-auditorium-1.jpg",
            "college-campus-building.jpg",
            "college-main-building.jpg",
        ):
            self.assertIn(
                f"images/{photo_name}".encode("ascii"),
                response.data,
            )
            photo_response = sac.app.test_client().get(
                f"/static/images/{photo_name}"
            )
            self.assertEqual(photo_response.status_code, 200)
            self.assertEqual(photo_response.mimetype, "image/jpeg")
            photo_response.get_data()
            photo_response.close()
        self.assertIn(b"data-count-up=\"1\">1</strong>", response.data)
        self.assertIn(b"Total Registered Students", response.data)
        self.assertIn(b"Total SAC Applications", response.data)
        self.assertIn(b"href=\"https://www.spmcshardanagar.org\"", response.data)
        self.assertIn(b"Developed by Shrutika Pramod Kakade", response.data)
        self.assertIn(b"Mobile No.: 9423351880", response.data)
        self.assertNotIn(b"spmcsc@gmail.com", response.data)
        self.assertNotIn(b"02112-254957", response.data)
        self.assertNotIn(b"Facebook", response.data)
        self.assertNotIn(b"Instagram", response.data)
        self.assertNotIn(b"YouTube", response.data)
        self.assertNotIn(b"LinkedIn", response.data)

    def test_class_staff_accounts_are_scoped_and_change_password_on_first_login(self):
        result = sac.app.test_cli_runner().invoke(args=["provision-class-staff"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Created:", result.output)
        self.assertEqual(sac.staff_class_username("TYBCS"), "Tybcs123")
        self.assertEqual(sac.staff_class_username("Fourth Year BCS"), "Fourthbcs123")
        self.assertEqual(sac.staff_class_username("FY Home Science"), "Fyhomescience123")

        with sac.app.app_context():
            teacher = sac.User.query.filter_by(username="Tybcs123").one()
            self.assertIsNone(sac.User.query.filter_by(username="TybcsAdmin123").first())
            self.assertEqual(sac.User.query.filter_by(role="admin").count(), 0)
            self.assertEqual((teacher.role, teacher.assigned_faculty, teacher.assigned_class_name),
                             ("teacher", "BCS / B.Sc. Computer Science", "TYBCS"))
            self.assertTrue(teacher.must_change_password)
            self.assertNotEqual(teacher.password_hash, "SAC@Tybcs123")
            self.assertTrue(sac.check_password_hash(teacher.password_hash, "SAC@Tybcs123"))

            other_user = sac.User(
                username="other-class-student",
                email="other-class@example.edu",
                password_hash=sac.generate_password_hash("student-password"),
                role="student",
            )
            other_user.student = sac.Student(
                name="Other Class Student", faculty="BCA", class_name="FYBCA"
            )
            other_record = sac.SACRecord(student=other_user.student, status="Submitted")
            assigned_user = sac.User(
                username="tybcs-student",
                email="tybcs@example.edu",
                password_hash=sac.generate_password_hash("student-password"),
                role="student",
            )
            assigned_user.student = sac.Student(
                name="Assigned Class Student",
                faculty="BCS / B.Sc. Computer Science",
                class_name="TYBCS",
            )
            assigned_record = sac.SACRecord(
                student=assigned_user.student, status="Teacher Approved"
            )
            sac.db.session.add_all([other_user, other_record, assigned_user, assigned_record])
            sac.db.session.commit()
            other_student_id = other_user.student.id
            other_record_id = other_record.id
            assigned_record_id = assigned_record.id

        teacher_client = sac.app.test_client()
        login = teacher_client.post(
            "/teacher/login",
            data={"username": "Tybcs123", "password": "SAC@Tybcs123"},
        )
        self.assertEqual(login.status_code, 302)
        redirected = teacher_client.get("/teacher/dashboard")
        self.assertEqual(redirected.status_code, 302)
        self.assertIn("/admin/change-password", redirected.location)
        changed = teacher_client.post(
            "/admin/change-password",
            data={
                "current_password": "SAC@Tybcs123",
                "new_password": "Tybcs-Secure-2026!",
                "confirm_password": "Tybcs-Secure-2026!",
            },
        )
        self.assertEqual(changed.status_code, 302)
        teacher_dashboard = teacher_client.get("/teacher/dashboard")
        self.assertEqual(teacher_dashboard.status_code, 200)
        self.assertNotIn(b"Other Class Student", teacher_dashboard.data)
        self.assertEqual(
            teacher_client.get(f"/admin/students/{other_student_id}").status_code,
            404,
        )
        self.assertEqual(
            teacher_client.post(f"/teacher/sac/{other_record_id}/approve").status_code,
            404,
        )
        self.assertEqual(
            teacher_client.post(f"/admin/sac/{other_record_id}/approve").status_code,
            403,
        )

        admin_client = sac.app.test_client()
        self.assertEqual(
            admin_client.post(
                "/admin/login",
                data={"username": "TybcsAdmin123", "password": "SAC@TybcsAdmin123"},
            ).status_code,
            302,
        )
        self.assertIn(
            "/admin/change-password",
            admin_client.get("/admin").location,
        )
        admin_client.post(
            "/admin/change-password",
            data={
                "current_password": "SAC@TybcsAdmin123",
                "new_password": "TybcsAdmin-Secure-2026!",
                "confirm_password": "TybcsAdmin-Secure-2026!",
            },
        )
        admin_dashboard = admin_client.get("/admin/applications?status=pending")
        self.assertIn(b"Assigned Class Student", admin_dashboard.data)
        self.assertNotIn(b"Other Class Student", admin_dashboard.data)
        self.assertEqual(
            admin_client.post(f"/admin/sac/{other_record_id}/approve").status_code,
            404,
        )
        admin_client.post(f"/admin/sac/{assigned_record_id}/approve")
        with sac.app.app_context():
            self.assertEqual(
                sac.db.session.get(sac.SACRecord, assigned_record_id).status,
                "Approved",
            )

        rerun = sac.app.test_cli_runner().invoke(args=["provision-class-staff"])
        self.assertEqual(rerun.exit_code, 0, rerun.output)
        with sac.app.app_context():
            teacher = sac.User.query.filter_by(username="Tybcs123").one()
            self.assertTrue(
                sac.check_password_hash(teacher.password_hash, "Tybcs-Secure-2026!")
            )
            self.assertFalse(teacher.must_change_password)
        disabled = sac.app.test_cli_runner().invoke(
            args=["set-staff-status", "Tybcs123", "inactive"]
        )
        self.assertEqual(disabled.exit_code, 0, disabled.output)
        self.assertEqual(teacher_client.get("/teacher/dashboard").status_code, 302)
        disabled_login = sac.app.test_client().post(
            "/teacher/login",
            data={"username": "Tybcs123", "password": "Tybcs-Secure-2026!"},
        )
        self.assertEqual(disabled_login.status_code, 200)

    def test_teacher_soft_deletion_is_class_scoped_audited_and_blocks_student_access(self):
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.photo_filename = "preserved-photo.png"
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            record.status = "Approved"
            record.student_signature = "preserved-signature.png"
            record.subjects.append(sac.StudentSubject(
                vertical="V1",
                name="Archived subject",
                course_code="ARCH101",
            ))
            other_user = sac.User(
                username="other-faculty-student",
                email="other-faculty@example.edu",
                password_hash=sac.generate_password_hash("student-password"),
                role="student",
            )
            other_user.student = sac.Student(
                name="BCA Student", faculty="BCA", class_name="FYBCA"
            )
            other_record = sac.SACRecord(
                student=other_user.student, status="Submitted"
            )
            admin = sac.User(
                username="class-admin",
                password_hash=sac.generate_password_hash("admin-password"),
                role="admin",
                assigned_faculty="B.Sc.",
                assigned_class_name="FYBSc",
            )
            sac.db.session.add_all([other_user, other_record, admin])
            sac.db.session.commit()
            other_student_id = other_user.student.id
            other_record_id = other_record.id
            admin_id = admin.id

        teacher_client = sac.app.test_client()
        teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        dashboard = teacher_client.get("/teacher/dashboard")
        self.assertIn(b"Delete Profile", dashboard.data)
        self.assertIn(b"Are you sure you want to delete this student profile?", dashboard.data)
        self.assertIn(b"Other", dashboard.data)

        self.assertEqual(
            teacher_client.post(
                f"/teacher/students/{other_student_id}/delete",
                data={"deletion_reason": "Dummy / Fake Registration"},
            ).status_code,
            404,
        )
        self.assertEqual(
            teacher_client.post(
                f"/teacher/students/{self.student_profile_id}/delete",
                data={},
            ).status_code,
            302,
        )
        approved_without_confirmation = teacher_client.post(
            f"/teacher/students/{self.student_profile_id}/delete",
            data={"deletion_reason": "Dummy / Fake Registration"},
        )
        self.assertEqual(approved_without_confirmation.status_code, 302)
        with sac.app.app_context():
            self.assertFalse(
                sac.db.session.get(sac.Student, self.student_profile_id).is_deleted
            )
        other_without_note = teacher_client.post(
            f"/teacher/students/{self.student_profile_id}/delete",
            data={
                "deletion_reason": "Other",
                "confirm_approved": "yes",
            },
        )
        self.assertEqual(other_without_note.status_code, 302)

        student_client = sac.app.test_client()
        student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        self.assertEqual(
            student_client.post(
                f"/teacher/students/{self.student_profile_id}/delete",
                data={
                    "deletion_reason": "Other",
                    "deletion_note": "not authorized",
                    "confirm_approved": "yes",
                },
            ).status_code,
            403,
        )

        deletion = teacher_client.post(
            f"/teacher/students/{self.student_profile_id}/delete",
            data={
                "deletion_reason": "Other",
                "deletion_note": "Confirmed fake registration",
                "confirm_approved": "yes",
            },
        )
        self.assertEqual(deletion.status_code, 302)
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            account = sac.db.session.get(sac.User, self.student.id)
            archived_record = sac.db.session.get(sac.SACRecord, self.record_id)
            audit = sac.StudentDeletionLog.query.one()
            self.assertTrue(student.is_deleted)
            self.assertEqual(student.deletion_reason, "Other")
            self.assertEqual(student.deletion_note, "Confirmed fake registration")
            self.assertFalse(account.is_active)
            self.assertEqual(archived_record.status, "Approved")
            self.assertEqual(archived_record.student_signature, "preserved-signature.png")
            self.assertEqual(audit.student_id, self.student_profile_id)
            self.assertEqual(audit.student_email, "student@example.edu")
            self.assertEqual(audit.student_prn, student.prn)
            self.assertEqual(audit.teacher_id, self.teacher_id)
            self.assertEqual(audit.teacher_username, "teacher-test")
            self.assertTrue(audit.had_photo)
            self.assertTrue(audit.had_signature)
            self.assertEqual(audit.related_subject_count, 1)

        self.assertNotIn(
            b"Test Student",
            teacher_client.get("/teacher/dashboard").data,
        )
        self.assertEqual(
            teacher_client.post(
                f"/teacher/students/{other_student_id}/delete",
                data={"deletion_reason": "Incorrect PRN"},
            ).status_code,
            404,
        )
        self.assertEqual(
            student_client.get(f"/sac/{self.record_id}/download").status_code,
            302,
        )
        login_again = student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        self.assertEqual(login_again.status_code, 200)
        self.assertIn(b"deleted by authorized college staff", login_again.data)
        duplicate_registration = student_client.post(
            "/register",
            data={
                "name": "Duplicate Demo",
                "email": "student@example.edu",
                "password": "student-password",
                "confirm_password": "student-password",
            },
        )
        self.assertIn(b"already registered", duplicate_registration.data)

        admin_client = sac.app.test_client()
        admin_client.post(
            "/admin/login",
            data={"username": "class-admin", "password": "admin-password"},
        )
        history = admin_client.get("/admin/deletions")
        self.assertEqual(history.status_code, 200)
        self.assertIn(b"Confirmed fake registration", history.data)
        self.assertIn(b"teacher-test", history.data)
        self.assertNotIn(b"Test Student", admin_client.get("/admin/students").data)
        self.assertEqual(
            teacher_client.get("/admin/deletions").status_code,
            403,
        )

        with sac.app.app_context():
            self.assertIsNotNone(sac.db.session.get(sac.SACRecord, other_record_id))

    def test_registration_uses_unique_email_and_confirms_password(self):
        invalid_email = self.student_client.post(
            "/register",
            data={
                "name": "New Student",
                "email": "not-an-email",
                "password": "student-password",
                "confirm_password": "student-password",
            },
        )
        self.assertEqual(invalid_email.status_code, 200)

        mismatch = self.student_client.post(
            "/register",
            data={
                "name": "New Student",
                "email": "new.student@example.edu",
                "password": "student-password",
                "confirm_password": "different-password",
            },
        )
        self.assertEqual(mismatch.status_code, 200)
        with sac.app.app_context():
            self.assertIsNone(
                sac.User.query.filter_by(email="new.student@example.edu").first()
            )

        registered = self.student_client.post(
            "/register",
            data={
                "name": "New Student",
                "email": "New.Student@Example.edu",
                "password": "student-password",
                "confirm_password": "student-password",
            },
        )
        self.assertEqual(registered.status_code, 302)
        with sac.app.app_context():
            user = sac.User.query.filter_by(email="new.student@example.edu").first()
            self.assertIsNotNone(user)
            self.assertEqual(user.student.name, "New Student")
            self.assertTrue(
                sac.check_password_hash(user.password_hash, "student-password")
            )
            self.assertNotEqual(user.password_hash, "student-password")

        duplicate = self.student_client.post(
            "/register",
            data={
                "name": "Duplicate Student",
                "email": "NEW.STUDENT@example.edu",
                "password": "student-password",
                "confirm_password": "student-password",
            },
        )
        self.assertEqual(duplicate.status_code, 200)
        self.assertIn(b"already registered", duplicate.data)

        login_client = sac.app.test_client()
        login_response = login_client.post(
            "/login",
            data={
                "email": "NEW.STUDENT@EXAMPLE.EDU",
                "password": "student-password",
            },
        )
        self.assertEqual(login_response.status_code, 302)
        self.assertEqual(login_response.location, "/profile")
        profile = login_client.get("/profile")
        self.assertEqual(profile.status_code, 200)
        self.assertIn(b"My Profile", profile.data)
        self.assertNotIn(b"My Dashboard", profile.data)
        legacy_dashboard = login_client.get("/dashboard")
        self.assertEqual(legacy_dashboard.status_code, 302)
        self.assertEqual(legacy_dashboard.location, "/profile")

    def test_admin_initialization_dashboard_filters_details_and_password_change(self):
        admin_runner = sac.app.test_cli_runner()
        initialized = admin_runner.invoke(
            args=["init-admin"],
            input="SACAdmin@2026\nSACAdmin@2026\n",
        )
        self.assertEqual(initialized.exit_code, 0, initialized.output)
        self.assertIn("created", initialized.output.lower())
        with sac.app.app_context():
            admin_user = sac.User.query.filter_by(username="admin").first()
            self.assertIsNotNone(admin_user)
            self.assertEqual(admin_user.role, "admin")
            self.assertNotEqual(admin_user.password_hash, "SACAdmin@2026")
            self.assertTrue(
                sac.check_password_hash(admin_user.password_hash, "SACAdmin@2026")
            )
            self.assertTrue(admin_user.must_change_password)
            admin_user.assigned_faculty = "B.Sc."
            admin_user.assigned_class_name = "FYBSc"
            admin_user.must_change_password = False
            sac.db.session.commit()
            admin_id = admin_user.id

        repeated = admin_runner.invoke(args=["init-admin"], input="")
        self.assertEqual(repeated.exit_code, 0, repeated.output)
        self.assertIn("already exists", repeated.output.lower())

        admin_client = sac.app.test_client()
        login = admin_client.post(
            "/admin/login",
            data={"username": "admin", "password": "SACAdmin@2026"},
        )
        self.assertEqual(login.status_code, 302)
        dashboard = admin_client.get("/admin")
        self.assertEqual(dashboard.status_code, 200)
        dashboard_html = dashboard.get_data(as_text=True)
        self.assertIn("Total Registered Students", dashboard_html)
        self.assertIn("Total SAC Applications", dashboard_html)
        self.assertIn("Pending Applications", dashboard_html)
        self.assertIn("Test Student", dashboard_html)
        self.assertIn("student@example.edu", dashboard_html)
        self.assertIn("View Details", dashboard_html)

        with sac.app.app_context():
            admin_user = sac.db.session.get(sac.User, admin_id)
            approved_user = sac.User(
                username="approved-student",
                email="approved@example.edu",
                password_hash=sac.generate_password_hash("approved-password"),
                role="student",
            )
            approved_user.student = sac.Student(
                name="Approved Student", faculty="B.Sc.", class_name="FYBSc"
            )
            no_application_user = sac.User(
                username="no-application",
                email="no.application@example.edu",
                password_hash=sac.generate_password_hash("student-password"),
                role="student",
            )
            no_application_user.student = sac.Student(
                name="No Application Student", faculty="B.Sc.", class_name="FYBSc"
            )
            sac.db.session.add_all([approved_user, no_application_user])
            sac.db.session.flush()
            approved_record = sac.SACRecord(
                student_id=approved_user.student.id,
                status="Approved",
                approved_by_id=admin_user.id,
                approved_at=sac.datetime.now(sac.timezone.utc),
            )
            rejected_record = sac.SACRecord(
                student_id=self.student_profile_id,
                semester="Semester II",
                status="Rejected",
                remarks="Please correct the application details.",
            )
            sac.db.session.add_all([approved_record, rejected_record])
            sac.db.session.commit()
            approved_record_id = approved_record.id
            no_application_student_id = no_application_user.student.id

        dashboard_html = admin_client.get("/admin").get_data(as_text=True)
        self.assertIn("Approved Student", dashboard_html)
        self.assertIn("No Application Student", dashboard_html)
        self.assertIn('<strong class="stat-value">3</strong>', dashboard_html)
        self.assertIn('<strong class="stat-value">1</strong>', dashboard_html)

        pending_html = admin_client.get(
            "/admin/applications?status=pending&q=student%40example.edu"
        ).get_data(as_text=True)
        self.assertIn("Test Student", pending_html)
        self.assertNotIn("Approved Student", pending_html)
        self.assertEqual(
            admin_client.get("/admin/applications?status=unknown").status_code,
            400,
        )
        details = admin_client.get(
            f"/admin/applications/{self.record_id}"
        ).get_data(as_text=True)
        self.assertIn("Personal Information", details)
        self.assertIn("Academic &amp; SAC Information", details)
        self.assertIn("Subject Information", details)
        self.assertIn("student@example.edu", details)
        self.assertNotIn("Date of Birth", details)
        self.assertNotIn("Gender", details)
        student_detail = admin_client.get(
            f"/admin/students/{no_application_student_id}"
        )
        self.assertEqual(student_detail.status_code, 200)
        self.assertIn(b"has not created a SAC application", student_detail.data)
        approved_details = admin_client.get(
            f"/admin/applications/{approved_record_id}"
        ).get_data(as_text=True)
        self.assertIn("Approved by", approved_details)
        teacher_client = sac.app.test_client()
        teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        teacher_client.post(f"/teacher/sac/{self.record_id}/approve")
        admin_approval = admin_client.post(f"/admin/sac/{self.record_id}/approve")
        self.assertEqual(admin_approval.status_code, 302)
        with sac.app.app_context():
            admin_approved_record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(admin_approved_record.status, "Approved")
            self.assertEqual(admin_approved_record.approved_by_id, admin_id)
            self.assertIsNotNone(admin_approved_record.approved_at)

        changed = admin_client.post(
            "/admin/change-password",
            data={
                "current_password": "SACAdmin@2026",
                "new_password": "NewAdminPass!2026",
                "confirm_password": "NewAdminPass!2026",
            },
        )
        self.assertEqual(changed.status_code, 302)
        new_admin_client = sac.app.test_client()
        self.assertEqual(
            new_admin_client.post(
                "/admin/login",
                data={"username": "admin", "password": "NewAdminPass!2026"},
            ).status_code,
            302,
        )

        with sac.app.app_context():
            additional_users = []
            for index in range(21):
                account = sac.User(
                    username=f"page-student-{index}",
                    email=f"page-student-{index}@example.edu",
                    password_hash=sac.generate_password_hash("student-password"),
                    role="student",
                )
                account.student = sac.Student(
                    name=f"Page Student {index}", faculty="B.Sc.", class_name="FYBSc"
                )
                additional_users.append(account)
            sac.db.session.add_all(additional_users)
            sac.db.session.commit()
        application_page = admin_client.get("/admin/applications?status=all")
        self.assertIn(b"Page 1 of 2", application_page.data)
        self.assertIn(b"Next", application_page.data)
        student_page = admin_client.get("/admin/students")
        self.assertIn(b"Page 1 of 2", student_page.data)
        self.assertIn(b"Page 2 of 2", admin_client.get("/admin/students?page=2").data)

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        self.assertEqual(self.student_client.get("/admin").status_code, 403)
        self.assertEqual(
            self.student_client.post(
                f"/admin/sac/{self.record_id}/approve"
            ).status_code,
            403,
        )

    def test_role_separation_approval_attribution_and_card(self):
        create_result = sac.app.test_cli_runner().invoke(
            args=["create-teacher"],
            input="cli-teacher\ncli-password\n",
        )
        self.assertEqual(create_result.exit_code, 0, create_result.output)
        with sac.app.app_context():
            cli_teacher = sac.User.query.filter_by(username="cli-teacher").first()
            self.assertEqual(cli_teacher.role, "teacher")
            self.assertTrue(
                sac.check_password_hash(cli_teacher.password_hash, "cli-password")
            )

        self.assertEqual(
            self.student_client.post(
                "/login",
                data={"username": "teacher-test", "password": "teacher-password"},
            ).status_code,
            200,
        )
        self.assertEqual(
            self.student_client.post(
                "/teacher/login",
                data={"username": "student-test", "password": "student-password"},
            ).status_code,
            200,
        )

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        self.assertEqual(self.student_client.get("/teacher/dashboard").status_code, 403)
        self.student_client.post(f"/teacher/sac/{self.record_id}/approve")
        self.student_client.post(
            f"/sac/{self.record_id}/edit",
            data={"category": sac.CATEGORIES[0]},
        )
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(record.status, "Submitted")
            self.assertEqual(record.category, "")

        self.teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        self.assertEqual(self.teacher_client.get("/teacher/dashboard").status_code, 200)
        subject_catalog = self.teacher_client.get(
            "/teacher/subjects"
        ).get_data(as_text=True)
        self.assertIn("Course code", subject_catalog)
        self.assertNotIn("Basket title", subject_catalog)
        self.teacher_client.post(f"/teacher/sac/{self.record_id}/approve")
        with sac.app.app_context():
            approved_record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(approved_record.status, "Teacher Approved")
            self.assertEqual(approved_record.teacher_approved_by_id, self.teacher_id)
            self.assertIsNotNone(approved_record.teacher_approved_at)

        with sac.app.app_context():
            if not sac.User.query.filter_by(username="admin-test").first():
                sac.db.session.add(sac.User(
                    username="admin-test",
                    password_hash=sac.generate_password_hash("admin-password"),
                    role="admin",
                    assigned_faculty="B.Sc.",
                    assigned_class_name="FYBSc",
                ))
                sac.db.session.commit()
        admin_client = sac.app.test_client()
        admin_client.post(
            "/admin/login",
            data={"username": "admin-test", "password": "admin-password"},
        )
        admin_client.post(f"/admin/sac/{self.record_id}/approve")
        with sac.app.app_context():
            approved_record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(approved_record.status, "Approved")

        status_response = self.student_client.get(
            f"/sac/{self.record_id}/status"
        )
        self.assertEqual(status_response.json["label"], "Approved")
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.devanagari_name = "श्रुतिका प्रमोद काकडे"
            student.mother_name = "मराठी विद्यार्थी माहिती"
            student.address = "महाविद्यालयाचे नाव"
            sac.db.session.commit()
        card = self.student_client.get(f"/sac/{self.record_id}/download")
        self.assertEqual(card.status_code, 200)
        self.assertTrue(card.data.startswith(b"%PDF"))
        self.assertIn(b"SACDevanagari", card.data)
        self.assertIn(b"/FontFile2", card.data)
        self.assertIn(b"/ToUnicode", card.data)

        with sac.app.app_context():
            rejected_record = sac.SACRecord(
                student_id=self.student_profile_id,
                semester="Semester II",
                status="Submitted",
            )
            sac.db.session.add(rejected_record)
            sac.db.session.commit()
            rejected_id = rejected_record.id

        missing_reason = self.teacher_client.post(
            f"/teacher/sac/{rejected_id}/reject"
        )
        self.assertEqual(missing_reason.status_code, 302)
        with sac.app.app_context():
            self.assertEqual(
                sac.db.session.get(sac.SACRecord, rejected_id).status,
                "Submitted",
            )
        self.teacher_client.post(
            f"/teacher/sac/{rejected_id}/reject",
            data={"remarks": "Please correct the application details."},
        )
        with sac.app.app_context():
            rejected = sac.db.session.get(sac.SACRecord, rejected_id)
            self.assertEqual(rejected.status, "Rejected")
            self.assertEqual(rejected.remarks, "Please correct the application details.")

        self.student_client.post(f"/sac/{self.record_id}/submit")
        with sac.app.app_context():
            self.assertEqual(
                sac.db.session.get(sac.SACRecord, self.record_id).status,
                "Approved",
            )

    def test_aadhaar_number_validation_storage_and_masked_staff_views(self):
        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        form = self.student_client.get("/profile")
        self.assertEqual(form.status_code, 200)
        self.assertIn(b"Aadhaar Card Number", form.data)
        self.assertIn(b'pattern="[0-9]{12}"', form.data)

        invalid_numbers = (
            "12345678901",
            "1234567890123",
            "1234 56789012",
            " 123456789012 ",
            "12345678901X",
            "１２３４５６７８９０１２",
        )
        for aadhaar_number in invalid_numbers:
            response = self.student_client.post(
                "/profile",
                data={
                    **self.valid_profile_values(),
                    "aadhaar_number": aadhaar_number,
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn(
                b"Aadhaar Card Number must contain exactly 12 digits",
                response.data,
            )

        original_number = "000123456789"
        saved = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "aadhaar_number": original_number,
            },
        )
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(
            sac.Student.__table__.columns.aadhaar_number.type.length,
            12,
        )
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            self.assertEqual(student.aadhaar_number, original_number)

        profile = self.student_client.get("/profile")
        self.assertIn(
            f'value="{original_number}"'.encode(),
            profile.data,
        )

        legacy_save = self.student_client.post(
            "/profile",
            data=self.valid_profile_values(),
        )
        self.assertEqual(legacy_save.status_code, 302)
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            self.assertEqual(student.aadhaar_number, original_number)

        updated_number = "999999999999"
        updated = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "aadhaar_number": updated_number,
            },
        )
        self.assertEqual(updated.status_code, 302)
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            self.assertEqual(student.aadhaar_number, updated_number)

        teacher_login = self.teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        self.assertEqual(teacher_login.status_code, 302)
        student_detail = self.teacher_client.get(
            f"/admin/students/{self.student_profile_id}"
        )
        self.assertEqual(student_detail.status_code, 200)
        self.assertIn(b"XXXX XXXX 9999", student_detail.data)
        self.assertNotIn(updated_number.encode(), student_detail.data)

        application_detail = self.teacher_client.get(
            f"/admin/applications/{self.record_id}"
        )
        self.assertEqual(application_detail.status_code, 200)
        self.assertIn(b"XXXX XXXX 9999", application_detail.data)
        self.assertNotIn(updated_number.encode(), application_detail.data)
        self.assertEqual(
            self.student_client.get(
                f"/admin/students/{self.student_profile_id}"
            ).status_code,
            403,
        )

    def test_profile_photo_upload_validation_access_and_removal(self):
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            record.status = "Draft"
            sac.db.session.commit()

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        logo = (
            Path(sac.BASE_DIR) / "static" / "images" / "college_logo.png"
        ).read_bytes()
        response = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(logo), "student.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        photo_response = self.student_client.get("/profile/photo")
        self.assertEqual(photo_response.status_code, 200)
        self.assertEqual(photo_response.mimetype, "image/png")
        photo_response.get_data()
        photo_response.close()
        sac_photo = self.student_client.get(
            f"/sac/{self.record_id}/image/photo"
        )
        self.assertEqual(sac_photo.status_code, 200)
        sac_photo.get_data()
        sac_photo.close()

        other_client = sac.app.test_client()
        with sac.app.app_context():
            other = sac.User(
                username="other-student",
                password_hash=sac.generate_password_hash("other-password"),
                role="student",
            )
            other.student = sac.Student(name="Other Student")
            sac.db.session.add(other)
            sac.db.session.commit()
        other_client.post(
            "/login",
            data={"username": "other-student", "password": "other-password"},
        )
        self.assertEqual(other_client.get("/profile/photo").status_code, 404)
        self.assertEqual(
            other_client.get(f"/sac/{self.record_id}/image/photo").status_code,
            404,
        )

        signature_result = self.student_client.post(
            f"/sac/{self.record_id}/edit",
            data={
                **self.valid_academic_values(),
                "student_signature": (io.BytesIO(logo), "signature.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(signature_result.status_code, 302)

        invalid = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(b"not an image"), "fake.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertIn(b"not a valid photo", invalid.data)

        large_image = FileStorage(
            stream=io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"x" * sac.MAX_IMAGE_SIZE),
            filename="large.png",
        )
        with self.assertRaises(sac.ImageValidationError):
            sac.validate_image_upload(large_image)

        remove_response = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "remove_photo": "1",
            },
        )
        self.assertEqual(remove_response.status_code, 302)
        with sac.app.app_context():
            profile = sac.db.session.get(sac.Student, self.student_profile_id)
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertIsNone(profile.photo_filename)
            self.assertTrue(record.student_signature)

    def test_profile_completion_exposes_sac_creation_and_existing_card_status(self):
        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )

        incomplete = self.student_client.get("/profile")
        self.assertEqual(incomplete.status_code, 200)
        self.assertIn(b"Student photo", incomplete.data)
        self.assertIn(b"Mother name", incomplete.data)
        self.assertNotIn(b"Create New SAC Card", incomplete.data)

        logo = (
            Path(sac.BASE_DIR) / "static" / "images" / "college_logo.png"
        ).read_bytes()
        saved = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(logo), "student.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(saved.status_code, 302)
        self.assertIn("#create-sac-card-title", saved.location)

        completed = self.student_client.get("/profile")
        self.assertEqual(completed.status_code, 200)
        completed_html = completed.get_data(as_text=True)
        self.assertIn(
            b"Profile completed successfully! You can now create your SAC Card.",
            completed.data,
        )
        self.assertIn("Create New SAC Card", completed_html)
        self.assertIn("Existing SAC Card applications", completed_html)
        self.assertIn("Pending Approval", completed_html)
        self.assertIn("View Application", completed_html)
        self.assertIn('href="/sac/new"', completed_html)
        self.assertGreater(
            completed_html.index('class="card profile-card-creation"'),
            completed_html.index("</form>"),
        )
        self.assertEqual(self.student_client.get("/sac/new").status_code, 200)

        removed = self.student_client.post(
            "/profile",
            data={**self.valid_profile_values(), "remove_photo": "1"},
        )
        self.assertEqual(removed.status_code, 302)
        self.assertIn("#profile-completion-title", removed.location)
        incomplete_again = self.student_client.get("/profile")
        self.assertNotIn(b"Create New SAC Card", incomplete_again.data)
        self.assertIn(b"Student photo", incomplete_again.data)
        self.assertIn(b"Pending Approval", incomplete_again.data)

    def test_marathi_required_fields_and_teacher_decision_workflow(self):
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.guardian_name = "Existing guardian record"
            sac.db.session.commit()

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        profile_form = self.student_client.get("/profile")
        self.assertEqual(profile_form.status_code, 200)
        self.assertNotIn(b"Guardian name", profile_form.data)
        self.assertNotIn("पालकांचे नाव".encode(), profile_form.data)
        self.assertIn(b"Mother name", profile_form.data)
        self.assertIn(b"Father name", profile_form.data)

        incomplete = self.student_client.get("/sac/new")
        self.assertEqual(incomplete.status_code, 302)
        self.assertIn("/profile?complete=1", incomplete.location)

        invalid_profile = self.student_client.post(
            "/profile",
            data={"name": "मराठी नाव"},
        )
        invalid_profile_html = invalid_profile.get_data(as_text=True)
        self.assertEqual(invalid_profile.status_code, 200)
        self.assertIn("मराठी नाव", invalid_profile_html)
        self.assertIn("कृपया आईचे नाव भरा.", invalid_profile_html)

        logo = (
            Path(sac.BASE_DIR) / "static" / "images" / "college_logo.png"
        ).read_bytes()
        profile_response = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "name": "Aarohi Patil",
                "devanagari_name": "आर्या पाटील",
                "mother_name": "सुमन पाटील",
                "father_name": "विजय पाटील",
                "student_photo": (io.BytesIO(logo), "student.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(profile_response.status_code, 302)

        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            self.assertEqual(student.devanagari_name, "आर्या पाटील")
            self.assertEqual(student.mother_name, "सुमन पाटील")
            self.assertEqual(student.father_name, "विजय पाटील")
            self.assertEqual(student.guardian_name, "Existing guardian record")

        new_application = self.student_client.post(
            "/sac/new",
            data={"academic_year": "2026-27", "semester": "Semester II"},
        )
        self.assertEqual(new_application.status_code, 302)
        edit_url = new_application.location

        invalid_academic = self.student_client.post(
            edit_url,
            data={"fees_paid": "123"},
        )
        invalid_academic_html = invalid_academic.get_data(as_text=True)
        self.assertEqual(invalid_academic.status_code, 200)
        self.assertIn('value="123"', invalid_academic_html)
        self.assertIn("कृपया सर्व आवश्यक माहिती भरा.", invalid_academic_html)

        self.assertEqual(
            self.student_client.post(edit_url, data=self.valid_academic_values()).status_code,
            302,
        )
        sac_id = int(edit_url.rsplit("/", 2)[1])
        self.assertEqual(
            self.student_client.get(f"/sac/{sac_id}/subjects").status_code,
            200,
        )
        self.assertEqual(
            self.student_client.post(f"/sac/{sac_id}/submit").status_code,
            302,
        )

        with sac.app.app_context():
            submitted = sac.db.session.get(sac.SACRecord, sac_id)
            self.assertEqual(submitted.status, "Submitted")
            self.assertIsNotNone(submitted.submitted_at)

        self.teacher_client.post(
            "/teacher/login",
            data={"username": "teacher-test", "password": "teacher-password"},
        )
        teacher_applications = self.teacher_client.get(
            "/admin/applications?status=pending"
        ).get_data(as_text=True)
        self.assertIn("table-photo", teacher_applications)
        teacher_detail = self.teacher_client.get(
            f"/admin/applications/{sac_id}"
        ).get_data(as_text=True)
        self.assertIn("आर्या पाटील", teacher_detail)
        self.assertIn("सुमन पाटील", teacher_detail)
        self.assertIn("विजय पाटील", teacher_detail)
        self.assertIn("Uploaded student photograph", teacher_detail)

        self.assertEqual(
            self.teacher_client.post(f"/teacher/sac/{sac_id}/approve").status_code,
            302,
        )
        approved_status = self.student_client.get(
            f"/sac/{sac_id}/status"
        ).json
        self.assertTrue(approved_status["submitted_at"])
        self.assertTrue(approved_status["approved_at"])
        with sac.app.app_context():
            if not sac.User.query.filter_by(username="admin-test").first():
                sac.db.session.add(sac.User(
                    username="admin-test",
                    password_hash=sac.generate_password_hash("admin-password"),
                    role="admin",
                    assigned_faculty="B.Sc.",
                    assigned_class_name="FYBSc",
                ))
                sac.db.session.commit()
        admin_client = sac.app.test_client()
        admin_client.post(
            "/admin/login",
            data={"username": "admin-test", "password": "admin-password"},
        )
        admin_client.post(f"/admin/sac/{sac_id}/approve")
        with sac.app.app_context():
            approved = sac.db.session.get(sac.SACRecord, sac_id)
            self.assertEqual(approved.status, "Approved")
            self.assertEqual(approved.approved_by.role, "admin")
            self.assertIsNotNone(approved.approved_at)

        profile = self.student_client.get("/profile").get_data(as_text=True)
        self.assertIn("Your SAC Card is Approved.", profile)
        self.assertIn("Download Final PDF", profile)
        card = self.student_client.get(f"/sac/{sac_id}/download")
        self.assertEqual(card.status_code, 200)
        self.assertTrue(card.data.startswith(b"%PDF"))

        # An FY student may only use Semester I / II; free Semester I of 2026-27 for this card.
        with sac.app.app_context():
            sac.db.session.get(sac.SACRecord, self.record_id).academic_year = "2025-26"
            sac.db.session.commit()
        second_application = self.student_client.post(
            "/sac/new",
            data={"academic_year": "2026-27", "semester": "Semester I"},
        )
        second_edit_url = second_application.location
        self.student_client.post(
            second_edit_url,
            data=self.valid_academic_values(),
        )
        second_id = int(second_edit_url.rsplit("/", 2)[1])
        self.student_client.post(f"/sac/{second_id}/submit")
        self.assertEqual(
            self.student_client.post(
                f"/teacher/sac/{second_id}/reject",
                data={"remarks": "Please correct your academic details."},
            ).status_code,
            403,
        )
        self.teacher_client.post(
            f"/teacher/sac/{second_id}/reject",
            data={"remarks": "Please correct your academic details."},
        )
        rejected_status = self.student_client.get(
            f"/sac/{second_id}/status"
        ).json
        self.assertTrue(rejected_status["rejected_at"])
        self.assertEqual(rejected_status["rejected_by"], "teacher-test")

        with sac.app.app_context():
            rejected = sac.db.session.get(sac.SACRecord, second_id)
            self.assertEqual(rejected.status, "Rejected")
            self.assertEqual(rejected.remarks, "Please correct your academic details.")
            self.assertEqual(rejected.rejected_by_id, self.teacher_id)
            self.assertIsNotNone(rejected.rejected_at)

        profile = self.student_client.get("/profile").get_data(as_text=True)
        self.assertIn("Please correct your academic details.", profile)
        self.assertIn("Rejected on", profile)

        self.student_client.post(
            f"/sac/{second_id}/edit",
            data=self.valid_academic_values(),
        )
        self.student_client.post(f"/sac/{second_id}/submit")
        with sac.app.app_context():
            resubmitted = sac.db.session.get(sac.SACRecord, second_id)
            self.assertEqual(resubmitted.status, "Submitted")
            self.assertEqual(resubmitted.rejected_by_id, self.teacher_id)
            self.assertIsNotNone(resubmitted.rejected_at)

    def test_category_list_and_subject_course_code_preserve_existing_fields(self):
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            record.status = "Draft"
            sac.db.session.commit()

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        academic = self.student_client.get(
            f"/sac/{self.record_id}/edit"
        ).get_data(as_text=True)
        self.assertTrue(all(category in academic for category in sac.CATEGORIES))
        invalid = self.student_client.post(
            f"/sac/{self.record_id}/edit",
            data={"category": "Not a valid category"},
        )
        self.assertEqual(invalid.status_code, 200)

        blocked_subjects = self.student_client.get(
            f"/sac/{self.record_id}/subjects"
        )
        self.assertEqual(blocked_subjects.status_code, 302)
        self.assertIn("complete=1", blocked_subjects.location)

        with sac.app.app_context():
            subject = sac.StudentSubject(
                sac_id=self.record_id,
                vertical="V1",
                name="Biology",
                code="legacy-code",
                basket_title="legacy-title",
                course_code="BIO-01",
                credits="4",
                marks_obtained="72",
                maximum_marks="100",
                grade="A",
                result="Pass",
            )
            sac.db.session.add(subject)
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            for field, value in self.valid_academic_values().items():
                setattr(record, field, value)
            sac.db.session.commit()
            subject_id = subject.id

        subjects_html = self.student_client.get(
            f"/sac/{self.record_id}/subjects"
        ).get_data(as_text=True)
        self.assertEqual(subjects_html.count("<th>"), 3)
        self.assertIn("<th>Subject name</th>", subjects_html)
        self.assertIn("Course code", subjects_html)
        self.assertIn("<th>Credits</th>", subjects_html)
        for field in ("marks_", "maximum_marks_", "grade_", "result_"):
            self.assertNotIn(f'name="{field}', subjects_html)
        self.assertIn('name="vertical_1"', subjects_html)
        self.assertNotIn("Basket title", subjects_html)
        self.assertNotIn("Basket code", subjects_html)

        self.student_client.post(
            f"/sac/{self.record_id}/subjects",
            data={
                "subject_id_1": str(subject_id),
                "vertical_1": "V2",
                "name_1": "Biology II",
                "course_1": "BIO-02",
                "credits_1": "5",
            },
        )
        with sac.app.app_context():
            updated = sac.db.session.get(sac.StudentSubject, subject_id)
            self.assertEqual(updated.course_code, "BIO-02")
            self.assertEqual(updated.vertical, "V2")
            self.assertEqual(updated.name, "Biology II")
            self.assertEqual(updated.credits, "5")
            self.assertEqual(updated.code, "legacy-code")
            self.assertEqual(updated.basket_title, "legacy-title")
            self.assertEqual(updated.marks_obtained, "72")
            self.assertEqual(updated.maximum_marks, "100")
            self.assertEqual(updated.grade, "A")
            self.assertEqual(updated.result, "Pass")

    def test_sgpa_and_cgpa_converter_modes_use_only_the_selected_grade(self):
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            record.status = "Draft"
            sac.db.session.commit()

        self.student_client.post(
            "/login",
            data={"email": "student@example.edu", "password": "student-password"},
        )
        converter_page = self.student_client.get(
            f"/sac/{self.record_id}/edit"
        ).get_data(as_text=True)
        self.assertIn("Convert SGPA or CGPA to Percentage", converter_page)
        self.assertIn('name="conversion_type"', converter_page)
        self.assertIn('data-converter-input="sgpa"', converter_page)
        self.assertIn('data-converter-input="cgpa"', converter_page)

        cases = (
            ("sgpa", "8.00", "9.50", "72.50"),
            ("cgpa", "8.00", "9.50", "87.50"),
        )
        for conversion_type, sgpa, cgpa, expected_percentage in cases:
            form_values = self.valid_academic_values()
            form_values.update({
                "conversion_type": conversion_type,
                "sgpa": sgpa,
                "cgpa": cgpa,
                "cgpa_sgpa": "5.00",
            })
            response = self.student_client.post(
                f"/sac/{self.record_id}/edit",
                data=form_values,
            )
            self.assertEqual(response.status_code, 302)

            with sac.app.app_context():
                saved = sac.db.session.get(sac.SACRecord, self.record_id)
                self.assertEqual(saved.percentage, expected_percentage)
                self.assertEqual(saved.cgpa_sgpa, form_values[conversion_type])

        for invalid_grade in ("", "-1", "10.01", "not-a-number", "nan"):
            invalid_values = self.valid_academic_values()
            invalid_values.update({
                "conversion_type": "sgpa",
                "sgpa": invalid_grade,
                "cgpa": "9.50",
            })
            response = self.student_client.post(
                f"/sac/{self.record_id}/edit",
                data=invalid_values,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn(
                b"Enter a valid SGPA between 4.00 and 10.00.",
                response.data,
            )

    def test_home_header_navigation_and_prototype_removal(self):
        response = self.student_client.get("/").get_data(as_text=True)
        self.assertNotIn("College-specific SAC portal", response)
        self.assertNotIn("Prototype note", response)
        self.assertEqual(response.count("Agricultural Development Trust"), 1)
        self.assertEqual(response.split("<body", 1)[1].count(sac.COLLEGE), 2)
        self.assertEqual(response.count('src="/static/images/college_logo.png"'), 2)
        logo_response = self.student_client.get("/static/images/college_logo.png")
        self.assertEqual(logo_response.status_code, 200)
        self.assertEqual(logo_response.mimetype, "image/png")
        logo_response.get_data()
        logo_response.close()
        nav_items = [
            "Home",
            "About SAC",
            "Student Login",
            "Teacher Login",
            "Admin Login",
            "Contact Us",
        ]
        nav_positions = [response.index(item) for item in nav_items]
        self.assertEqual(nav_positions, sorted(nav_positions))
        self.assertIn(
            'class="active" aria-current="page" data-section-link="home-top">Home',
            response,
        )


class PasswordResetAndMobileUploadTests(WorkflowFixture, unittest.TestCase):
    """Forgot-password OTP flow and phone-camera photo uploads."""

    def setUp(self):
        super().setUp()
        os.environ["PASSWORD_RESET_MODE"] = "email"

    def tearDown(self):
        os.environ.pop("PASSWORD_RESET_MODE", None)
        super().tearDown()

    def request_otp(self, email="student@example.edu", otp_value=123456):
        original = sac.secrets.randbelow
        sac.secrets.randbelow = lambda _limit: otp_value
        try:
            return self.student_client.post("/forgot-password", data={"email": email})
        finally:
            sac.secrets.randbelow = original

    def test_forgot_password_otp_resets_password_and_keeps_sac_records(self):
        login_page = self.student_client.get("/login").get_data(as_text=True)
        self.assertIn('href="/forgot-password"', login_page)

        response = self.request_otp()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/forgot-password/verify"))

        wrong = self.student_client.post("/forgot-password/verify", data={"otp": "000000"})
        self.assertIn("Incorrect OTP. 4 attempt(s) left.", wrong.get_data(as_text=True))

        early_resend = self.student_client.post(
            "/forgot-password/verify", data={"action": "resend"}, follow_redirects=True
        )
        self.assertIn("Please wait", early_resend.get_data(as_text=True))

        verified = self.student_client.post("/forgot-password/verify", data={"otp": "123456"})
        self.assertEqual(verified.status_code, 302)
        self.assertTrue(verified.headers["Location"].endswith("/forgot-password/reset"))

        weak = self.student_client.post(
            "/forgot-password/reset",
            data={"password": "onlyletters", "confirm_password": "onlyletters"},
        )
        self.assertIn("at least one letter and one number", weak.get_data(as_text=True))

        mismatch = self.student_client.post(
            "/forgot-password/reset",
            data={"password": "NewPass2026", "confirm_password": "NewPass2027"},
        )
        self.assertIn("do not match", mismatch.get_data(as_text=True))

        done = self.student_client.post(
            "/forgot-password/reset",
            data={"password": "NewPass2026", "confirm_password": "NewPass2026"},
        )
        self.assertEqual(done.status_code, 302)
        self.assertTrue(done.headers["Location"].endswith("/login"))

        # The OTP cannot be reused once the password has been reset.
        self.assertEqual(self.student_client.get("/forgot-password/reset").status_code, 302)

        old_login = sac.app.test_client().post(
            "/login", data={"email": "student@example.edu", "password": "student-password"}
        )
        self.assertEqual(old_login.status_code, 200)
        new_login = sac.app.test_client().post(
            "/login", data={"email": "student@example.edu", "password": "NewPass2026"}
        )
        self.assertEqual(new_login.status_code, 302)
        with sac.app.app_context():
            self.assertEqual(sac.User.query.filter_by(role="student").count(), 1)
            record = sac.db.session.get(sac.SACRecord, self.record_id)
            self.assertEqual(record.status, "Submitted")

    def test_forgot_password_unknown_email_and_expired_or_exhausted_otp(self):
        unknown = self.request_otp(email="nobody@example.edu")
        self.assertEqual(unknown.status_code, 302)
        with sac.app.app_context():
            self.assertEqual(sac.PasswordResetOTP.query.count(), 0)
        unknown_verify = self.student_client.post(
            "/forgot-password/verify", data={"otp": "123456"}
        )
        self.assertIn("expired", unknown_verify.get_data(as_text=True))

        self.request_otp()
        for _ in range(sac.OTP_MAX_ATTEMPTS):
            last = self.student_client.post("/forgot-password/verify", data={"otp": "999999"})
        self.assertIn("Too many incorrect attempts", last.get_data(as_text=True))
        blocked = self.student_client.post("/forgot-password/verify", data={"otp": "123456"})
        self.assertNotEqual(blocked.status_code, 302)

        self.request_otp()
        with sac.app.app_context():
            otp = sac.PasswordResetOTP.query.order_by(sac.PasswordResetOTP.id.desc()).first()
            otp.expires_at = sac.datetime.now(sac.timezone.utc) - sac.timedelta(seconds=1)
            sac.db.session.commit()
        expired = self.student_client.post("/forgot-password/verify", data={"otp": "123456"})
        self.assertIn("expired", expired.get_data(as_text=True))

    def phone_photo(self, width, height, orientation=None, quality=95):
        from PIL import Image
        buffer = io.BytesIO()
        image = Image.effect_noise((width, height), 70).convert("RGB")
        if orientation:
            exif = Image.Exif()
            exif[0x0112] = orientation
            image.save(buffer, "JPEG", quality=quality, exif=exif.tobytes())
        else:
            image.save(buffer, "JPEG", quality=quality)
        return buffer.getvalue()

    def test_mobile_camera_photo_without_extension_is_resized_and_rotated(self):
        from PIL import Image
        self.student_client.post(
            "/login", data={"email": "student@example.edu", "password": "student-password"}
        )
        big_photo = self.phone_photo(4000, 3000, orientation=6)
        self.assertGreater(len(big_photo), 5 * 1024 * 1024)
        response = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                # Android pickers can send a name without an extension.
                "student_photo": (io.BytesIO(big_photo), "image"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        with sac.app.app_context():
            profile = sac.db.session.get(sac.Student, self.student_profile_id)
            source = sac.stored_file_source(profile.photo_filename)
            data = source.getvalue() if hasattr(source, "getvalue") else Path(source).read_bytes()
        with Image.open(io.BytesIO(data)) as saved:
            self.assertEqual(saved.size, (900, 1200))  # rotated upright, longest side 1200
        self.assertLess(len(data), 1024 * 1024)

        heic = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64), "IMG_0001.HEIC"),
            },
            content_type="multipart/form-data",
        )
        if not sac.HEIF_SUPPORTED:
            self.assertIn("HEIC", heic.get_data(as_text=True))

        too_big = self.student_client.post(
            "/profile",
            data={
                **self.valid_profile_values(),
                "student_photo": (io.BytesIO(b"x" * (41 * 1024 * 1024)), "huge.jpg"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(too_big.status_code, 302)


class SyllabusSubjectSelectionTests(WorkflowFixture, unittest.TestCase):
    """Admin imports/verifies an SPPU pattern; students pick subjects from it."""

    CSV_ROWS = (
        "Faculty,Class,Semester,Category,Subject Name,Course Code,Credits,Type,Elective Group,Choose Count\n"
        "BCS,FYBCS,Semester I,Major,Test Major Paper,TST-101-MJ,2,Compulsory,,\n"
        "BCS,FYBCS,1,Major Practical,Test Major Practical,TST-102-MJP,2,Compulsory,,\n"
        "BCS,FYBCS,I,Minor,Test Mathematics,TST-111-MN,2,Optional,BCS Optional,1\n"
        "BCS,FYBCS,Semester I,Minor,Test Electronics,TST-112-MN,2,Optional,BCS Optional,1\n"
        "Unknown Faculty,FYBCS,Semester I,Major,Bad Row,X-1,2,Compulsory,,\n"
    )

    def setUp(self):
        super().setUp()
        with sac.app.app_context():
            admin = sac.User(
                username="syllabus-admin",
                password_hash=sac.generate_password_hash("admin-password"),
                role="admin", assigned_faculty="*", assigned_class_name="*",
            )
            sac.db.session.add(admin)
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.faculty = "BCS / B.Sc. Computer Science"
            student.class_name = "FYBCS"
            draft = sac.SACRecord(
                student_id=student.id, status="Draft",
                academic_year="2025-26", semester="Semester I",
                **{key: value for key, value in self.valid_academic_values().items()},
            )
            sac.db.session.add(draft)
            sac.db.session.commit()
            self.draft_id = draft.id
        self.admin_client = sac.app.test_client()
        self.admin_client.post("/admin/login", data={"username": "syllabus-admin", "password": "admin-password"})
        self.student_client.post("/login", data={"email": "student@example.edu", "password": "student-password"})

    def create_published_pattern(self):
        created = self.admin_client.post(
            "/admin/syllabus", data={"name": "Test NEP Pattern", "effective_from": "2024"}
        )
        self.assertEqual(created.status_code, 302)
        with sac.app.app_context():
            pattern_id = sac.SyllabusPattern.query.one().id
        imported = self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/import",
            data={"file": (io.BytesIO(self.CSV_ROWS.encode()), "syllabus.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        page = imported.get_data(as_text=True)
        self.assertIn("4 added", page)
        self.assertIn("Unknown faculty", page)
        return pattern_id

    def test_unverified_or_unpublished_syllabus_stays_pending(self):
        pattern_id = self.create_published_pattern()
        pending = self.student_client.get(f"/sac/{self.draft_id}/subjects").get_data(as_text=True)
        self.assertIn("Pending Syllabus Verification", pending)

        refused = self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/status", data={"action": "publish"}, follow_redirects=True
        )
        self.assertIn("Verify at least one class", refused.get_data(as_text=True))
        self.assertEqual(self.teacher_client.get("/admin/syllabus").status_code, 302)

    def test_student_gets_compulsory_subjects_and_must_pick_exactly_one_option(self):
        pattern_id = self.create_published_pattern()
        verify = self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/verify",
            data={"faculty": "BCS", "class_name": "FYBCS", "semester": "Semester I"},
            follow_redirects=True,
        )
        self.assertIn("4 subject(s) verified", verify.get_data(as_text=True))
        self.admin_client.post(f"/admin/syllabus/{pattern_id}/status", data={"action": "publish"})

        api = self.student_client.get(
            "/api/syllabus?faculty=BCS+%2F+B.Sc.+Computer+Science&class_name=FYBCS"
            "&semester=Semester+I&academic_year=2026-27"
        ).get_json()
        self.assertEqual(api["status"], "published")
        self.assertEqual(len(api["compulsory"]), 2)
        self.assertEqual(api["groups"][0]["choose"], 1)

        page = self.student_client.get(f"/sac/{self.draft_id}/subjects").get_data(as_text=True)
        self.assertIn("Test Major Paper", page)
        self.assertIn('type="radio"', page)
        with sac.app.app_context():
            ids = {s.name: s.id for s in sac.SyllabusSubject.query.all()}

        none_chosen = self.student_client.post(f"/sac/{self.draft_id}/subjects", data={})
        self.assertEqual(none_chosen.status_code, 400)
        self.assertIn("Select exactly one subject", none_chosen.get_data(as_text=True))

        both = self.student_client.post(
            f"/sac/{self.draft_id}/subjects",
            data={"group_BCS Optional": [str(ids["Test Mathematics"]), str(ids["Test Electronics"])]},
        )
        self.assertEqual(both.status_code, 400)

        saved = self.student_client.post(
            f"/sac/{self.draft_id}/subjects",
            data={"group_BCS Optional": str(ids["Test Electronics"])},
        )
        self.assertEqual(saved.status_code, 302)
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.draft_id)
            names = sorted(subject.name for subject in record.subjects)
            self.assertEqual(names, ["Test Electronics", "Test Major Paper", "Test Major Practical"])
            optional = [s for s in record.subjects if s.subject_type == "Optional"]
            self.assertEqual(optional[0].course_code, "TST-112-MN")
            # The earlier (submitted) semester record is untouched.
            self.assertEqual(sac.db.session.get(sac.SACRecord, self.record_id).subjects, [])

        pdf = self.student_client.get(f"/download-sample-sac/{self.draft_id}")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")

        # A batch admitted before the pattern's first year does not get it.
        with sac.app.app_context():
            self.assertIsNone(sac.syllabus_offering(
                "BCS / B.Sc. Computer Science", "FYBCS", "Semester I", "2023-24"
            ))
            self.assertIsNotNone(sac.syllabus_offering(
                "BCS / B.Sc. Computer Science", "FYBCS", "Semester I", "2025-26"
            ))


    def test_bundled_official_bsc_cs_syllabus_minor_option_adds_theory_and_practical(self):
        with sac.app.app_context():
            sac.load_bundled_syllabus(verify=True, publish=True)
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.class_name = "SYBCS"
            record = sac.db.session.get(sac.SACRecord, self.draft_id)
            record.semester = "Semester III"
            sac.db.session.commit()
            fy = sac.syllabus_offering("BCS / B.Sc. Computer Science", "FYBCS", "Semester I", "2024-25")
            self.assertEqual(sum(float(s.credits) for s in fy["compulsory"]), 22)
            self.assertIn("CS-101-T", [s.course_code for s in fy["compulsory"]])
        page = self.student_client.get(f"/sac/{self.draft_id}/subjects").get_data(as_text=True)
        self.assertIn("Minor Subject", page)
        self.assertIn('value="opt:Mathematics"', page)
        saved = self.student_client.post(
            f"/sac/{self.draft_id}/subjects", data={"group_Minor Subject": "opt:Electronics"}
        )
        self.assertEqual(saved.status_code, 302)
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.draft_id)
            minor = sorted(s.course_code for s in record.subjects if s.subject_type == "Optional")
            self.assertEqual(minor, ["CS-241-MN-T", "CS-242-MN-P"])
            self.assertTrue(all("Electronics" in s.name for s in record.subjects if s.subject_type == "Optional"))
            self.assertEqual(sum(float(s.credits) for s in record.subjects), 22)


class StaffPasswordResetTests(WorkflowFixture, unittest.TestCase):
    """Without email, forgotten passwords are reset by the class teacher/admin."""

    def setUp(self):
        super().setUp()
        os.environ["PASSWORD_RESET_MODE"] = "staff"
        self.teacher_client.post("/teacher/login", data={"username": "teacher-test", "password": "teacher-password"})

    def tearDown(self):
        os.environ.pop("PASSWORD_RESET_MODE", None)
        super().tearDown()

    def test_teacher_gives_temporary_password_and_student_must_change_it(self):
        sent = self.student_client.post(
            "/forgot-password", data={"email": "student@example.edu", "note": "Roll 12"}
        ).get_data(as_text=True)
        self.assertIn("Request sent", sent)
        self.student_client.post("/forgot-password", data={"email": "nobody@example.edu"})
        with sac.app.app_context():
            self.assertEqual(sac.PasswordResetRequest.query.count(), 1)

        page = self.teacher_client.get("/staff/password-requests").get_data(as_text=True)
        self.assertIn("student@example.edu", page)
        self.assertIn("Roll 12", page)
        with sac.app.app_context():
            request_id = sac.PasswordResetRequest.query.one().id
        original = sac.generate_temporary_password
        sac.generate_temporary_password = lambda: "SAC-TEST-1234"
        try:
            reset = self.teacher_client.post(
                "/staff/password-requests", data={"request_id": request_id, "action": "reset"}
            ).get_data(as_text=True)
        finally:
            sac.generate_temporary_password = original
        self.assertIn("SAC-TEST-1234", reset)
        self.assertIn("No pending requests", reset)

        client = sac.app.test_client()
        login = client.post("/login", data={"email": "student@example.edu", "password": "SAC-TEST-1234"})
        self.assertEqual(login.status_code, 302)
        forced = client.get("/profile")
        self.assertTrue(forced.headers["Location"].endswith("/account/password"))
        changed = client.post("/account/password", data={
            "current_password": "SAC-TEST-1234", "password": "MyNewPass9", "confirm_password": "MyNewPass9",
        })
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(client.get("/profile").status_code, 200)
        relogin = sac.app.test_client().post(
            "/login", data={"email": "student@example.edu", "password": "MyNewPass9"}
        )
        self.assertEqual(relogin.status_code, 302)
        with sac.app.app_context():
            self.assertEqual(sac.db.session.get(sac.SACRecord, self.record_id).status, "Submitted")

    def test_teacher_of_another_class_cannot_reset(self):
        with sac.app.app_context():
            other = sac.User(
                username="other-teacher", password_hash=sac.generate_password_hash("other-password"),
                role="teacher", assigned_faculty="BCA", assigned_class_name="FYBCA",
            )
            sac.db.session.add(other)
            sac.db.session.commit()
            student_user_id = sac.db.session.get(sac.Student, self.student_profile_id).user_id
        client = sac.app.test_client()
        client.post("/teacher/login", data={"username": "other-teacher", "password": "other-password"})
        denied = client.post("/staff/password-requests", data={"user_id": student_user_id, "action": "reset"})
        self.assertEqual(denied.status_code, 404)



class ClassWiseTeacherFeatureTests(WorkflowFixture, unittest.TestCase):
    """Class teacher logins, class-wise filtering, subjects, scholarships and form fields."""

    PASSWORD = "student-password"

    def setUp(self):
        super().setUp()
        with sac.app.app_context():
            self.created_logins = sac.ensure_class_teacher_accounts()
            sac.seed_scholarship_schemes()
            admin = sac.User(
                username="main-admin", role="admin",
                password_hash=sac.generate_password_hash("admin-password"),
                assigned_faculty="*", assigned_class_name="*",
            )
            sac.db.session.add(admin)
            sac.db.session.commit()
            self.students = {}
            for class_name, faculty in (
                ("FYBCS", "BCS / B.Sc. Computer Science"),
                ("SYBCS", "BCS / B.Sc. Computer Science"),
                ("TYBCS", "BCS / B.Sc. Computer Science"),
                ("FYBSc", "B.Sc."),
                ("TYBSc", "B.Sc."),
            ):
                self.students[class_name] = self.make_student(class_name, faculty)

    def make_student(self, class_name, faculty, status="Submitted"):
        email = f"{class_name.lower()}@example.edu"
        user = sac.User(
            username=f"student-{class_name.lower()}", email=email, role="student",
            password_hash=sac.generate_password_hash(self.PASSWORD),
        )
        user.student = sac.Student(
            name=f"{class_name} Student", faculty=faculty, class_name=class_name,
            prn=f"PRN{class_name}", roll_no="7",
            devanagari_name="विद्यार्थी", mother_name="आई", father_name="वडील",
            mobile="9876543210", parent_mobile="9876543211", address="Baramati",
        )
        sac.db.session.add(user)
        sac.db.session.flush()
        semester = sac.class_semesters(class_name)[0]
        record = sac.SACRecord(
            student_id=user.student.id, academic_year="2026-27", semester=semester,
            status=status, faculty=faculty, class_name=class_name,
            submitted_at=sac.datetime.now(sac.timezone.utc),
            **self.valid_academic_values(),
        )
        sac.db.session.add(record)
        sac.db.session.commit()
        return {"user_id": user.id, "student_id": user.student.id, "record_id": record.id, "email": email}

    def staff_login(self, username, password=None, admin=False):
        client = sac.app.test_client()
        response = client.post(
            "/admin/login" if admin else "/teacher/login",
            data={"username": username, "password": password or self.created_logins[username]},
        )
        return client, response

    def ready_teacher(self, username):
        """Log in with the initial password and set a permanent one."""
        client, response = self.staff_login(username)
        self.assertEqual(response.status_code, 302, username)
        client.post("/admin/change-password", data={
            "current_password": self.created_logins[username],
            "new_password": "Teacher-Secure-2026",
            "confirm_password": "Teacher-Secure-2026",
        })
        return client

    def test_all_22_class_teacher_logins_exist_and_work(self):
        expected = {
            "fyhomesciencesac", "syhomesciencesac", "tyhomesciencesac",
            "fybasac", "sybasac", "tybasac", "fybcomsac", "sybcomsac", "tybcomsac",
            "fybcasac", "sybcasac", "tybcasac",
            "fybcssac", "sybcssac", "tybcssac", "fourthyearbcssac",
            "fybscsac", "sybscsac", "tybscsac", "fybvocsac", "sybvocsac", "tybvocsac",
        }
        self.assertEqual(len(expected), 22)
        self.assertEqual(set(self.created_logins), expected)
        with sac.app.app_context():
            self.assertEqual(sac.ensure_class_teacher_accounts(), {})  # no duplicates
            self.assertEqual(len(set(self.created_logins.values())), 22)  # random, not username+123
            for faculty, class_name, username in sac.CLASS_TEACHER_ACCOUNTS:
                account = sac.User.query.filter_by(username=username).one()
                self.assertEqual((account.role, account.assigned_faculty, account.assigned_class_name),
                                 ("teacher", faculty, class_name))
                self.assertTrue(account.password_hash.startswith(("scrypt:", "pbkdf2:")))
                self.assertNotIn(f"{username}123", account.password_hash)
                self.assertTrue(account.must_change_password)
        for username in sorted(expected):
            client, response = self.staff_login(username)
            self.assertEqual(response.status_code, 302, username)
            self.assertIn("/teacher/dashboard", response.location)
            # Initial password must be changed before using the dashboard.
            self.assertIn("/admin/change-password", client.get("/teacher/dashboard").location)
        _, wrong = self.staff_login("fybcssac", "wrong-password")
        self.assertEqual(wrong.status_code, 200)
        self.assertIn(b"Invalid teacher username or password.", wrong.data)
        # A teacher login cannot be used on the admin login page.
        _, as_admin = self.staff_login("fybcssac", admin=True)
        self.assertEqual(as_admin.status_code, 200)

    def test_each_teacher_sees_only_own_class_students_and_applications(self):
        for username, own_class in (
            ("fybcssac", "FYBCS"), ("sybcssac", "SYBCS"), ("tybcssac", "TYBCS"),
            ("fybscsac", "FYBSc"), ("tybscsac", "TYBSc"),
        ):
            client = self.ready_teacher(username)
            page = client.get("/teacher/dashboard").get_data(as_text=True)
            self.assertIn(f"PRN{own_class}<", page, username)
            for other_class in self.students:
                if other_class != own_class:
                    self.assertNotIn(f"PRN{other_class}<", page, f"{username} sees {other_class}")
            # Changing the URL cannot widen the class scope.
            widened = client.get(
                "/teacher/dashboard?faculty=B.A.&class_name=SYBCS&status=all"
            ).get_data(as_text=True)
            self.assertNotIn("PRNSYBCS<" if own_class != "SYBCS" else "PRNTYBCS<", widened)
            apps = client.get("/admin/applications?status=all").get_data(as_text=True)
            self.assertIn(f"{own_class} Student<", apps)
            for other_class, info in self.students.items():
                if other_class == own_class:
                    continue
                self.assertNotIn(f"{other_class} Student<", apps)
                # IDOR: another class's application id is not reachable.
                self.assertEqual(client.get(f"/admin/applications/{info['record_id']}").status_code, 404)
                self.assertEqual(client.post(f"/teacher/sac/{info['record_id']}/approve").status_code, 404)
                self.assertEqual(client.post(
                    f"/teacher/sac/{info['record_id']}/reject", data={"remarks": "x"}
                ).status_code, 404)
                self.assertEqual(client.get(f"/admin/students/{info['student_id']}/photo").status_code, 404)
        with sac.app.app_context():
            for info in self.students.values():
                self.assertEqual(sac.db.session.get(sac.SACRecord, info["record_id"]).status, "Submitted")

    def test_dashboard_status_semester_filters_and_review_audit(self):
        client = self.ready_teacher("tybcssac")
        record_id = self.students["TYBCS"]["record_id"]
        pending = client.get("/teacher/dashboard?status=pending").get_data(as_text=True)
        self.assertIn("TYBCS Student<", pending)
        self.assertIn("PRNTYBCS<", pending)
        self.assertIn("Semester 1 (Sem V)<", pending)
        self.assertNotIn("PRNTYBCS<", client.get("/teacher/dashboard?status=approved").get_data(as_text=True))
        self.assertNotIn("PRNTYBCS<", client.get("/teacher/dashboard?semester=Semester+VI").get_data(as_text=True))
        self.assertEqual(
            client.post(f"/teacher/sac/{record_id}/reject", data={"remarks": ""}).status_code, 302
        )
        with sac.app.app_context():
            self.assertEqual(sac.db.session.get(sac.SACRecord, record_id).status, "Submitted")
        client.post(f"/teacher/sac/{record_id}/reject", data={"remarks": "Fee receipt missing"})
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, record_id)
            teacher = sac.User.query.filter_by(username="tybcssac").one()
            self.assertEqual(record.status, "Rejected")
            self.assertEqual(record.rejection_reason, "Fee receipt missing")
            self.assertEqual(record.reviewed_by_id, teacher.id)
            self.assertIsNotNone(record.reviewed_at)
            record.status = "Submitted"
            sac.db.session.commit()
        rejected = client.get("/teacher/dashboard?status=pending").get_data(as_text=True)
        self.assertIn("PRNTYBCS<", rejected)
        client.post(f"/teacher/sac/{record_id}/approve")
        approved = client.get("/teacher/dashboard?status=approved").get_data(as_text=True)
        self.assertIn("PRNTYBCS<", approved)
        self.assertIn("Approved (awaiting admin)", approved)
        admin_client, _ = self.staff_login("main-admin", "admin-password", admin=True)
        admin_client.post(f"/admin/sac/{record_id}/approve")
        with sac.app.app_context():
            self.assertEqual(sac.db.session.get(sac.SACRecord, record_id).status, "Approved")
        # Admin can reject a pending card of any class with a reason.
        other_id = self.students["FYBSc"]["record_id"]
        admin_client.post(f"/admin/sac/{other_id}/reject", data={"remarks": "Duplicate card"})
        with sac.app.app_context():
            other = sac.db.session.get(sac.SACRecord, other_id)
            self.assertEqual((other.status, other.rejection_reason), ("Rejected", "Duplicate card"))

    def test_teacher_subject_management_is_scoped_to_own_class(self):
        tybcs = self.ready_teacher("tybcssac")
        page = tybcs.get("/staff/subjects").get_data(as_text=True)
        self.assertIn("TYBCS Subjects", page)
        self.assertIn("Semester 1 (Sem V)", page)
        self.assertNotIn('value="Semester III"', page)
        for name, code, credits in (
            ("Python Programming", "BCS301", "4"), ("Java Programming", "BCS302", "4"),
            ("Database Management", "BCS303", "3"), ("Web Technology", "BCS304", "3"),
        ):
            response = tybcs.post("/staff/subjects", data={
                "action": "add", "semester": "Semester V",
                "subject_name": name, "course_code": code, "credits": credits,
            })
            self.assertEqual(response.status_code, 302)
        # Duplicates and invalid credits are rejected.
        tybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester V",
                                            "subject_name": "python programming", "course_code": "X1", "credits": "4"})
        tybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester V",
                                            "subject_name": "Other", "course_code": "BCS301", "credits": "4"})
        tybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester V",
                                            "subject_name": "Bad credits", "course_code": "", "credits": "four"})
        # A teacher cannot push subjects into another class or year through the form.
        for faculty, class_name, semester in (
            ("B.Sc.", "FYBSc", "Semester I"),
            ("BCS / B.Sc. Computer Science", "TYBCS", "Semester III"),
        ):
            injected = tybcs.post("/staff/subjects", data={
                "action": "add", "faculty": faculty, "class_name": class_name, "semester": semester,
                "subject_name": "Injected", "course_code": "INJ1", "credits": "2",
            })
            self.assertEqual(injected.status_code, 403)
        with sac.app.app_context():
            subjects = sac.ClassSubject.query.order_by(sac.ClassSubject.id).all()
            self.assertEqual([s.subject_name for s in subjects], [
                "Python Programming", "Java Programming", "Database Management", "Web Technology",
            ])
            self.assertTrue(all(
                (s.faculty, s.class_name, s.semester) == ("BCS / B.Sc. Computer Science", "TYBCS", "Semester V")
                for s in subjects
            ))
            python_id = subjects[0].id
        tybcs.post("/staff/subjects", data={"action": "update", "semester": "Semester V", "subject_id": python_id,
                                            "subject_name": "Python Programming", "course_code": "BCS301", "credits": "5"})
        # Another class's teacher cannot edit or delete these subjects.
        sybcs = self.ready_teacher("sybcssac")
        for action in ("update", "delete", "toggle"):
            response = sybcs.post("/staff/subjects", data={
                "action": action, "subject_id": python_id, "semester": "Semester III",
                "subject_name": "Hacked", "course_code": "H1", "credits": "1",
            })
            self.assertEqual(response.status_code, 404, action)
        self.assertNotIn(">Python Programming<", sybcs.get("/staff/subjects").get_data(as_text=True))
        # The admin manages every class.
        admin_client, _ = self.staff_login("main-admin", "admin-password", admin=True)
        admin_page = admin_client.get(
            "/staff/subjects?faculty=BCS+%2F+B.Sc.+Computer+Science&class_name=TYBCS&semester=Semester+V"
        ).get_data(as_text=True)
        self.assertIn(">Python Programming<", admin_page)
        admin_client.post("/staff/subjects", data={
            "action": "add", "faculty": "B.Sc.", "class_name": "FYBSc", "semester": "Semester I",
            "subject_name": "Physics I", "course_code": "PHY101", "credits": "2",
        })
        with sac.app.app_context():
            self.assertEqual(sac.db.session.get(sac.ClassSubject, python_id).credits, "5")
            self.assertEqual(sac.ClassSubject.query.filter_by(class_name="FYBSc").count(), 1)
        tybcs.post("/staff/subjects", data={"action": "delete", "semester": "Semester V", "subject_id": python_id})
        with sac.app.app_context():
            self.assertIsNone(sac.db.session.get(sac.ClassSubject, python_id))

    def test_students_get_their_class_subjects_automatically(self):
        tybcs = self.ready_teacher("tybcssac")
        for name, code, credits in (("Python Programming", "BCS301", "4"), ("Java Programming", "BCS302", "4")):
            tybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester V",
                                                "subject_name": name, "course_code": code, "credits": credits})
        tybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester VI",
                                            "subject_name": "Cloud Computing", "course_code": "BCS351", "credits": "4"})
        with sac.app.app_context():
            sac.db.session.get(sac.SACRecord, self.students["TYBCS"]["record_id"]).status = "Approved"
            sac.db.session.commit()
        student = sac.app.test_client()
        student.post("/login", data={"email": "tybcs@example.edu", "password": self.PASSWORD})
        api = student.get("/api/syllabus?faculty=BCS+%2F+B.Sc.+Computer+Science&class_name=TYBCS"
                          "&semester=Semester+V&academic_year=2026-27").json
        self.assertEqual(api["status"], "class")
        self.assertEqual([s["course_code"] for s in api["subjects"]], ["BCS301", "BCS302"])
        # Student's photo is required to create a card.
        with sac.app.app_context():
            photo = Path(sac.BASE_DIR, "static", "images", "college_logo.png").read_bytes()
            sac.write_stored_file("tybcs-photo.png", photo, "image/png")
            sac.db.session.get(sac.Student, self.students["TYBCS"]["student_id"]).photo_filename = "tybcs-photo.png"
            sac.db.session.commit()
        created = student.post("/sac/new", data={
            "faculty": "BCS / B.Sc. Computer Science", "class_name": "TYBCS",
            "academic_year": "2026-27", "semester": "Semester VI",
        })
        self.assertEqual(created.status_code, 302, created.data[:300])
        new_id = int(created.location.rstrip("/").rsplit("/", 2)[1])
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, new_id)
            self.assertEqual([(s.name, s.course_code, s.credits) for s in record.subjects],
                             [("Cloud Computing", "BCS351", "4")])
            self.assertEqual((record.faculty, record.class_name), ("BCS / B.Sc. Computer Science", "TYBCS"))
        student.post(f"/sac/{new_id}/edit", data=self.valid_academic_values())
        subjects_page = student.get(f"/sac/{new_id}/subjects").get_data(as_text=True)
        self.assertIn("Cloud Computing", subjects_page)
        self.assertIn("set by your class teacher", subjects_page)
        self.assertNotIn("Python Programming", subjects_page)  # other semester
        student.post(f"/sac/{new_id}/submit")
        # Teacher edits after submission do not change the submitted card.
        with sac.app.app_context():
            cloud = sac.ClassSubject.query.filter_by(course_code="BCS351").one()
            cloud_id = cloud.id
        tybcs.post("/staff/subjects", data={"action": "update", "semester": "Semester VI", "subject_id": cloud_id,
                                            "subject_name": "Cloud Computing and DevOps", "course_code": "BCS351", "credits": "3"})
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, new_id)
            self.assertEqual(record.status, "Submitted")
            self.assertEqual([(s.name, s.credits) for s in record.subjects], [("Cloud Computing", "4")])
        # Students of other classes never get TYBCS subjects.
        other = sac.app.test_client()
        other.post("/login", data={"email": "sybcs@example.edu", "password": self.PASSWORD})
        other_api = other.get("/api/syllabus?faculty=BCS+%2F+B.Sc.+Computer+Science&class_name=SYBCS"
                              "&semester=Semester+III&academic_year=2026-27").json
        self.assertNotEqual(other_api["status"], "class")
        with sac.app.app_context():
            self.assertEqual(sac.active_class_subjects("BCS / B.Sc. Computer Science", "SYBCS", "Semester V"), [])

    def publish_official_fybcs(self):
        """A published university pattern with two verified FYBCS Semester I subjects."""
        with sac.app.app_context():
            pattern = sac.SyllabusPattern(
                name="Official Test Pattern", effective_from=2024, status="Published",
                university_name=sac.DEFAULT_UNIVERSITY,
                created_at=sac.datetime.now(sac.timezone.utc),
            )
            sac.db.session.add(pattern)
            sac.db.session.flush()
            ids = {}
            for order, (name, code, credits) in enumerate(
                (("Official Paper A", "OFF101", "4"), ("Official Paper B", "OFF102", "2")), start=1
            ):
                subject = sac.SyllabusSubject(
                    pattern_id=pattern.id, faculty="BCS / B.Sc. Computer Science", class_name="FYBCS",
                    semester="Semester I", category="Major", name=name, course_code=code, credits=credits,
                    subject_type="Compulsory", sort_order=order, is_verified=True,
                )
                sac.db.session.add(subject)
                sac.db.session.flush()
                ids[code] = subject.id
            sac.db.session.commit()
            return pattern.id, ids

    def test_student_gets_university_teacher_and_admin_subjects_once(self):
        _, official_ids = self.publish_official_fybcs()
        fybcs = self.ready_teacher("fybcssac")
        page = fybcs.get("/staff/subjects").get_data(as_text=True)
        self.assertIn("University official subjects", page)
        self.assertIn("Official Paper A", page)
        self.assertIn("Request correction", page)
        self.assertNotIn("Copy compulsory subjects", page)
        # A teacher adds an extra subject; copies of official subjects are refused.
        fybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester I",
                                            "subject_name": "Extra Skill Course", "course_code": "EXT1", "credits": "2"})
        same = fybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester I",
                                                   "subject_name": "Official Paper A", "course_code": "OFF101",
                                                   "credits": "4"}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("already in the University official list", same)
        code_clash = fybcs.post("/staff/subjects", data={"action": "add", "semester": "Semester I",
                                                         "subject_name": "Renamed Paper", "course_code": "off 102",
                                                         "credits": "2"}, follow_redirects=True).get_data(as_text=True)
        self.assertIn("Send a correction request", code_clash)
        admin, _ = self.staff_login("main-admin", "admin-password", admin=True)
        admin.post("/staff/subjects", data={"action": "add", "faculty": "BCS / B.Sc. Computer Science",
                                            "class_name": "FYBCS", "semester": "Semester I",
                                            "subject_name": "Admin Course", "course_code": "ADM1", "credits": "1"})
        with sac.app.app_context():
            names = sorted(s.subject_name for s in sac.ClassSubject.query.all())
            self.assertEqual(names, ["Admin Course", "Extra Skill Course"])
            # An older exact copy of an official subject (same code and name) is shown only once;
            # a subject with the same name but a different course code is a different subject.
            now = sac.datetime.now(sac.timezone.utc)
            for name, code in (("Official Paper A", "OFF101"), ("Official Paper B", "OTHER9")):
                sac.db.session.add(sac.ClassSubject(
                    faculty="BCS / B.Sc. Computer Science", class_name="FYBCS", semester="Semester I",
                    subject_name=name if code == "OFF101" else name + " ", course_code=code, credits="2",
                    is_active=True, created_at=now, updated_at=now, sort_order=9,
                ))
            sac.db.session.commit()

        student = sac.app.test_client()
        student.post("/login", data={"email": "fybcs@example.edu", "password": self.PASSWORD})
        api = student.get("/api/syllabus?faculty=BCS+%2F+B.Sc.+Computer+Science&class_name=FYBCS"
                          "&semester=Semester+I&academic_year=2026-27").json
        self.assertEqual(api["status"], "published")
        self.assertEqual([s["course_code"] for s in api["compulsory"]], ["OFF101", "OFF102"])
        self.assertEqual(sorted(s["course_code"] for s in api["additional"]), ["ADM1", "EXT1", "OTHER9"])
        self.assertIn("Admin", {s["source"] for s in api["additional"]})

        record_id = self.students["FYBCS"]["record_id"]
        with sac.app.app_context():
            sac.db.session.get(sac.SACRecord, record_id).status = "Draft"
            sac.db.session.commit()
        page = student.get(f"/sac/{record_id}/subjects").get_data(as_text=True)
        self.assertIn("Official Paper A", page)
        self.assertIn("Extra Skill Course", page)
        self.assertIn("Additional subjects", page)
        self.assertEqual(student.post(f"/sac/{record_id}/subjects").status_code, 302)
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, record_id)
            codes = sorted(s.course_code for s in record.subjects)
            self.assertEqual(codes, ["ADM1", "EXT1", "OFF101", "OFF102", "OTHER9"])
            self.assertEqual(
                [s.catalog_subject_id for s in record.subjects if s.course_code == "OFF101"],
                [official_ids["OFF101"]],
            )
        # Students of other classes never get FYBCS subjects.
        other = sac.app.test_client()
        other.post("/login", data={"email": "fybsc@example.edu", "password": self.PASSWORD})
        other_api = other.get("/api/syllabus?faculty=B.Sc.&class_name=FYBSc"
                              "&semester=Semester+I&academic_year=2026-27").json
        self.assertEqual(other_api["status"], "pending")

    def test_official_subject_correction_request_and_audit_log(self):
        pattern_id, official_ids = self.publish_official_fybcs()
        fybcs = self.ready_teacher("fybcssac")
        request_data = {"action": "request_correction", "semester": "Semester I",
                        "syllabus_subject_id": official_ids["OFF102"],
                        "reason": "Credits are 4 in the university PDF", "suggested_credits": "4"}
        sent = fybcs.post("/staff/subjects", data=request_data, follow_redirects=True).get_data(as_text=True)
        self.assertIn("Correction request sent", sent)
        self.assertIn("Request pending", sent)
        again = fybcs.post("/staff/subjects", data=request_data, follow_redirects=True).get_data(as_text=True)
        self.assertIn("already have a pending correction", again)
        self.assertEqual(fybcs.post("/staff/subjects", data={**request_data, "reason": ""}).status_code, 302)
        # A teacher of another class cannot report FYBCS official subjects.
        sybcs = self.ready_teacher("sybcssac")
        denied = sybcs.post("/staff/subjects", data={**request_data, "semester": "Semester III"})
        self.assertEqual(denied.status_code, 404)
        # Teachers cannot open the admin review pages.
        self.assertEqual(fybcs.get("/admin/subject-corrections").status_code, 403)
        self.assertEqual(fybcs.get("/admin/audit-log").status_code, 403)
        with sac.app.app_context():
            correction = sac.SubjectCorrectionRequest.query.one()
            self.assertEqual((correction.status, correction.credits, correction.suggested_credits), ("Pending", "2", "4"))
            correction_id = correction.id
            # The official entry is unchanged until the admin corrects it.
            self.assertEqual(sac.db.session.get(sac.SyllabusSubject, official_ids["OFF102"]).credits, "2")

        admin, _ = self.staff_login("main-admin", "admin-password", admin=True)
        listing = admin.get("/admin/subject-corrections").get_data(as_text=True)
        self.assertIn("Credits are 4 in the university PDF", listing)
        self.assertIn("fybcssac", listing)
        admin.post(f"/admin/syllabus/{pattern_id}/subjects", data={
            "action": "update", "subject_id": official_ids["OFF102"], "faculty": "BCS",
            "class_name": "FYBCS", "semester": "Semester I", "category": "Major",
            "name": "Official Paper B", "course_code": "OFF102", "credits": "4", "subject_type": "Compulsory",
        })
        admin.post("/admin/subject-corrections", data={"request_id": correction_id, "action": "resolve",
                                                       "admin_note": "Fixed as per PDF"})
        with sac.app.app_context():
            correction = sac.db.session.get(sac.SubjectCorrectionRequest, correction_id)
            self.assertEqual(correction.status, "Resolved")
            self.assertEqual(sac.db.session.get(sac.SyllabusSubject, official_ids["OFF102"]).credits, "4")
            actions = {(entry.entity_type, entry.action) for entry in sac.AuditLog.query.all()}
            self.assertTrue({("subject_correction", "request"), ("syllabus_subject", "update"),
                             ("subject_correction", "resolve")} <= actions)
        log = admin.get("/admin/audit-log").get_data(as_text=True)
        self.assertIn("Updated official subject Official Paper B", log)
        self.assertIn("main-admin", log)
        teacher_page = fybcs.get("/staff/subjects").get_data(as_text=True)
        self.assertIn("Fixed as per PDF", teacher_page)

    def test_reset_admin_password_command_unlocks_and_sets_password(self):
        with sac.app.app_context():
            admin = sac.User.query.filter_by(username="main-admin").one()
            admin.failed_login_count = 5
            admin.locked_until = sac.datetime.now(sac.timezone.utc) + sac.timedelta(minutes=15)
            sac.db.session.commit()
        runner = sac.app.test_cli_runner()
        short = runner.invoke(args=["reset-admin-password", "--username", "main-admin"], input="short\nshort\n")
        self.assertNotEqual(short.exit_code, 0)
        missing = runner.invoke(args=["reset-admin-password", "--username", "fybcssac"],
                                input="New-Admin-Pass-2026\nNew-Admin-Pass-2026\n")
        self.assertIn("No admin account", missing.output)
        done = runner.invoke(args=["reset-admin-password", "--username", "main-admin"],
                             input="New-Admin-Pass-2026\nNew-Admin-Pass-2026\n")
        self.assertEqual(done.exit_code, 0, done.output)
        self.assertNotIn("New-Admin-Pass-2026", done.output)
        _, old = self.staff_login("main-admin", "admin-password", admin=True)
        self.assertEqual(old.status_code, 200)
        _, new = self.staff_login("main-admin", "New-Admin-Pass-2026", admin=True)
        self.assertEqual(new.status_code, 302)
        with sac.app.app_context():
            self.assertTrue(sac.AuditLog.query.filter_by(action="reset_password").first())

    def test_hosted_easy_logins_use_passwords_from_settings(self):
        os.environ["EASY_ADMIN_PASSWORD"] = "Hosted-Admin-Pass-2026"
        os.environ["EASY_TEACHER_PASSWORD"] = "Hosted-Teacher-Pass-2026"
        try:
            sac.ensure_local_admin(reset_passwords=False)
        finally:
            os.environ.pop("EASY_ADMIN_PASSWORD", None)
            os.environ.pop("EASY_TEACHER_PASSWORD", None)
        _, public_default = self.staff_login("admin", "admin@123", admin=True)
        self.assertEqual(public_default.status_code, 200)
        _, admin = self.staff_login("admin", "Hosted-Admin-Pass-2026", admin=True)
        self.assertEqual(admin.status_code, 302)
        _, teacher = self.staff_login("teacher", "Hosted-Teacher-Pass-2026")
        self.assertEqual(teacher.status_code, 302)

    def test_supabase_database_url_is_cleaned_for_psycopg(self):
        url = ("postgres://postgres.abc:p%40ss@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres"
               "?sslmode=require&supa=base-pooler.x")
        cleaned = sac.clean_postgres_url(url)
        self.assertEqual(cleaned, "postgresql+psycopg://postgres.abc:p%40ss@aws-0-ap-southeast-1"
                                  ".pooler.supabase.com:6543/postgres?sslmode=require")
        self.assertEqual(sac.database_engine_options(cleaned)["connect_args"], {"prepare_threshold": None})
        session_pooler = sac.clean_postgres_url("postgresql://u:p@host.supabase.com:5432/postgres")
        self.assertNotIn("connect_args", sac.database_engine_options(session_pooler))
        self.assertEqual(sac.database_engine_options("sqlite:///x.db"), {"pool_pre_ping": True})

    def test_admin_resets_every_teacher_password_at_once(self):
        admin, _ = self.staff_login("main-admin", "admin-password", admin=True)
        with sac.app.app_context():
            teacher_count = sac.User.query.filter_by(role="teacher", is_active=True).count()
        page = admin.post("/admin/teachers", data={"action": "reset_all_teachers"})
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("New one-time passwords for every teacher login", html)
        with sac.app.app_context():
            teachers = sac.User.query.filter_by(role="teacher", is_active=True).all()
            self.assertEqual(len(teachers), teacher_count)
            self.assertTrue(all(teacher.must_change_password for teacher in teachers))
            self.assertTrue(sac.AuditLog.query.filter_by(action="reset_password").count())
        fybcs_password = html.split("<td>fybcssac</td><td><code>", 1)[1].split("</code>", 1)[0]
        _, login = self.staff_login("fybcssac", fybcs_password)
        self.assertEqual(login.status_code, 302)
        _, old_login = self.staff_login("fybcssac", self.created_logins["fybcssac"])
        self.assertEqual(old_login.status_code, 200)

    def test_admin_sets_one_common_password_for_all_teachers(self):
        admin, _ = self.staff_login("main-admin", "admin-password", admin=True)
        mismatch = admin.post("/admin/teachers", data={
            "action": "set_common_teacher_password",
            "common_password": "teacher@123", "confirm_common_password": "teacher@124",
        })
        self.assertEqual(mismatch.status_code, 302)
        _, still_old = self.staff_login("sybcssac", "teacher@123")
        self.assertEqual(still_old.status_code, 200)
        admin.post("/admin/teachers", data={
            "action": "set_common_teacher_password",
            "common_password": "teacher@123", "confirm_common_password": "teacher@123",
        })
        for username in ("fybcssac", "tybcomsac", "fyhomesciencesac"):
            _, login = self.staff_login(username, "teacher@123")
            self.assertEqual(login.status_code, 302, username)
        with sac.app.app_context():
            self.assertFalse(sac.User.query.filter_by(username="fybcssac").first().must_change_password)
        _, admin_unchanged = self.staff_login("main-admin", "admin-password", admin=True)
        self.assertEqual(admin_unchanged.status_code, 302)

    def test_admin_creates_and_edits_teacher_logins(self):
        admin, _ = self.staff_login("main-admin", "admin-password", admin=True)
        admin.post("/admin/teachers", data={
            "action": "create_teacher", "new_username": "Priya.FYBCS", "class_name": "FYBCS",
            "new_password": "priya-pass-1", "confirm_new_password": "priya-pass-1",
        })
        _, priya = self.staff_login("priya.fybcs", "priya-pass-1")
        self.assertEqual(priya.status_code, 302)
        taken = admin.post("/admin/teachers", data={
            "action": "create_teacher", "new_username": "fybcssac", "class_name": "FYBCS",
            "new_password": "another-pass", "confirm_new_password": "another-pass",
        }, follow_redirects=True)
        self.assertIn("already taken", taken.get_data(as_text=True))
        with sac.app.app_context():
            fybcs_id = sac.User.query.filter_by(username="fybcssac").first().id
        admin.post("/admin/teachers", data={
            "action": "edit_login", "user_id": fybcs_id, "new_username": "fybcs.teacher",
            "new_password": "fybcs-pass-2026", "confirm_new_password": "fybcs-pass-2026",
        })
        _, renamed = self.staff_login("fybcs.teacher", "fybcs-pass-2026")
        self.assertEqual(renamed.status_code, 302)
        _, old_name = self.staff_login("fybcssac", "fybcs-pass-2026")
        self.assertEqual(old_name.status_code, 200)
        with sac.app.app_context():
            self.assertFalse(sac.User.query.get(fybcs_id).must_change_password)
            self.assertEqual(sac.ensure_class_teacher_accounts(), {})  # no second FYBCS login
            self.assertIsNone(sac.User.query.filter_by(username="fybcssac").first())
        page = admin.get("/admin/teachers").get_data(as_text=True)
        self.assertNotIn("missing login", page)
        admin.post("/admin/teachers", data={"action": "edit_login", "user_id": fybcs_id, "new_username": "fybcs.teacher"})
        _, same_password = self.staff_login("fybcs.teacher", "fybcs-pass-2026")
        self.assertEqual(same_password.status_code, 302)

    def test_old_syllabus_pattern_stays_with_its_own_batches(self):
        with sac.app.app_context():
            physics = sac.BScSpecialisation.query.filter_by(name="Physics").first()
            physics.is_enabled = True
            old = sac.SyllabusPattern(name="Old Pattern", effective_from=2019, effective_to=2023,
                                      status="Published", created_at=sac.datetime.now(sac.timezone.utc))
            sac.db.session.add(old)
            sac.db.session.flush()
            subject_values = {
                "faculty": "B.Sc.", "class_name": "TYBSc", "semester": "Semester V",
                "specialisation": "Physics", "category": "Major",
                "name": "Old Physics Paper", "course_code": "OLD501", "credits": "4",
                "subject_type": "Compulsory", "elective_group": None, "option_label": None,
            }
            sac.db.session.add(sac.SyllabusSubject(
                pattern_id=old.id,
                identity_key=sac.syllabus_identity(subject_values),
                is_verified=True,
                **subject_values,
            ))
            sac.db.session.add(sac.SyllabusPublication(
                pattern_id=old.id, faculty="B.Sc.", specialisation="Physics",
                class_name="TYBSc", semester="Semester V", is_published=True,
            ))
            sac.db.session.commit()
            # Without specialisation or for a different specialisation, nothing leaks.
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "TYBSc", "Semester V", "2025-26"))
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "TYBSc", "Semester V", "2025-26", "Botany"))
            # TY in 2025-26 was admitted in 2023: still on the old pattern.
            self.assertIsNotNone(sac.syllabus_offering("B.Sc.", "TYBSc", "Semester V", "2025-26", "Physics"))
            # TY in 2026-27 was admitted in 2024: the old pattern no longer applies.
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "TYBSc", "Semester V", "2026-27", "Physics"))

    def test_sac_form_scholarship_hostel_activities_and_previous_result(self):
        student = sac.app.test_client()
        student.post("/login", data={"email": "fybsc@example.edu", "password": self.PASSWORD})
        record_id = self.students["FYBSc"]["record_id"]
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, record_id)
            record.status = "Draft"
            record.division = "A"  # older data must survive
            sac.db.session.commit()
            sc_scheme = sac.ScholarshipScheme.query.filter_by(
                scheme_name="Government of India Post-Matric Scholarship").one()
            obc_scheme = sac.ScholarshipScheme.query.filter_by(
                scheme_name="Post Matric Scholarship to OBC Students").one()
            sc_id, obc_id = sc_scheme.id, obc_scheme.id
        form = student.get(f"/sac/{record_id}/edit").get_data(as_text=True)
        self.assertIn("Previous Semester Result: Pass?", form)
        self.assertNotIn("Previous year result", form)
        self.assertNotIn('name="division"', form)
        self.assertNotIn("Division", form)
        for option in ("Pass", "Fail", "ATKT", "Not Applicable"):
            self.assertIn(f'<option value="{option}"', form)
        hostel = form[form.index('id="hostel_type"'):form.index("</select>", form.index('id="hostel_type"'))]
        self.assertEqual(hostel.count("<option"), 4)  # placeholder + 3
        for option in ("Up Down", "ADT Hostel", "Private Hostel"):
            self.assertIn(f'value="{option}"', hostel)
        self.assertNotIn("Other", hostel)
        self.assertNotIn("/", hostel.replace("</option>", ""))
        for option in ("NSS", "NCC", "Earn &amp; Learn", "College Clubs", "Other", "None / Not Applicable"):
            self.assertIn(option, form)
        self.assertIn("Government of India Post-Matric Scholarship", form)
        self.assertIn("MahaDBT", form)

        base = {**self.valid_academic_values(), "category": "Scheduled Caste (SC)",
                "scholarship_applied": "Yes", "pass_status": "ATKT", "hostel_type": "ADT Hostel"}
        missing = student.post(f"/sac/{record_id}/edit", data={**base, "scholarship_scheme": ""})
        self.assertIn(b"Choose the scholarship scheme you applied for.", missing.data)
        wrong_category = student.post(f"/sac/{record_id}/edit", data={**base, "scholarship_scheme": str(obc_id)})
        self.assertIn(b"not listed for the selected category", wrong_category.data)
        other_empty = student.post(f"/sac/{record_id}/edit", data={**base, "scholarship_scheme": "other"})
        self.assertIn(b"Enter the scholarship name", other_empty.data)
        bad_hostel = student.post(f"/sac/{record_id}/edit", data={**base, "scholarship_scheme": str(sc_id),
                                                                  "hostel_type": "Up/Down"})
        self.assertIn(b"Choose Up Down, ADT Hostel or Private Hostel.", bad_hostel.data)
        none_combined = student.post(f"/sac/{record_id}/edit", data={
            **base, "scholarship_scheme": str(sc_id), "activities": ["NSS", "None / Not Applicable"]})
        self.assertIn(b"cannot be combined", none_combined.data)
        saved = student.post(f"/sac/{record_id}/edit", data={
            **base, "scholarship_scheme": str(sc_id),
            "activities": ["NSS", "Earn & Learn", "Other"], "activities_other": "Drama club, music",
        })
        self.assertEqual(saved.status_code, 302)
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, record_id)
            self.assertEqual(record.scholarship_scheme_id, sc_id)
            self.assertEqual(record.scholarship_type, "Government of India Post-Matric Scholarship")
            self.assertEqual(record.scholarship_department, "Social Justice and Special Assistance Department")
            self.assertEqual(record.pass_status, "ATKT")
            self.assertEqual(record.hostel_type, "ADT Hostel")
            self.assertEqual(record.activities, "NSS, Earn & Learn, Other: Drama club, music")
            self.assertEqual(record.division, "A")
            self.assertEqual(sac.parse_activities(record.activities),
                             (["NSS", "Earn & Learn", "Other"], "Drama club, music"))
        edit_again = student.get(f"/sac/{record_id}/edit").get_data(as_text=True)
        self.assertIn('value="Drama club, music"', edit_again)
        # Other scholarship with a typed name, then "No" stores Not Applicable.
        student.post(f"/sac/{record_id}/edit", data={**base, "scholarship_scheme": "other",
                                                     "scholarship_other": "College Fee Concession"})
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, record_id)
            self.assertEqual((record.scholarship_scheme_id, record.scholarship_type),
                             (None, "Other: College Fee Concession"))
        student.post(f"/sac/{record_id}/edit", data={**base, "scholarship_applied": "No", "scholarship_scheme": str(obc_id)})
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, record_id)
            self.assertEqual((record.scholarship_scheme_id, record.scholarship_type), (None, "Not Applicable"))
            record.scholarship_applied = "Yes"
            record.scholarship_scheme_id = sc_id
            record.scholarship_type = "Government of India Post-Matric Scholarship"
            record.scholarship_department = "Social Justice and Special Assistance Department"
            sac.db.session.commit()
        # Teacher and admin see the details; the PDF renders them.
        teacher = self.ready_teacher("fybscsac")
        detail = teacher.get(f"/admin/applications/{record_id}").get_data(as_text=True)
        for text_value in ("Government of India Post-Matric Scholarship", "ADT Hostel",
                           "Earn &amp; Learn", "Previous semester result", "ATKT"):
            self.assertIn(text_value, detail)
        pdf = student.get(f"/sac/{record_id}/download")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        from pypdf import PdfReader
        pdf_text = " ".join(" ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.data)).pages).split())
        self.assertIn("Previous Semester Result", pdf_text)
        self.assertIn("ADT Hostel", pdf_text)
        self.assertIn("Shardanagar", pdf_text)
        self.assertIn(sac.COLLEGE, pdf_text)
        self.assertNotIn("Division", pdf_text)

    def test_legacy_yes_result_stays_valid_and_admin_manages_schemes(self):
        with sac.app.app_context():
            record = sac.db.session.get(sac.SACRecord, self.students["SYBCS"]["record_id"])
            record.pass_status = "Yes"
            sac.db.session.commit()
            self.assertEqual(sac.record_academic_errors(record), {})
            self.assertEqual(sac.previous_result_label("Yes"), "Pass")
        admin_client, _ = self.staff_login("main-admin", "admin-password", admin=True)
        page = admin_client.get("/admin/scholarships").get_data(as_text=True)
        self.assertIn("Eklavya Scholarship", page)
        admin_client.post("/admin/scholarships", data={
            "action": "add", "scheme_name": "Test Local Scheme", "department": "College",
            "eligible_categories": ["OBC", "SC"], "academic_year": "2026-27", "description": "Test",
        })
        with sac.app.app_context():
            scheme = sac.ScholarshipScheme.query.filter_by(scheme_name="Test Local Scheme").one()
            self.assertEqual(scheme.eligible_categories, "OBC,SC")
            scheme_id = scheme.id
        admin_client.post("/admin/scholarships", data={"action": "toggle", "scheme_id": scheme_id})
        with sac.app.app_context():
            self.assertFalse(sac.db.session.get(sac.ScholarshipScheme, scheme_id).is_active)
        teacher = self.ready_teacher("fybcssac")
        self.assertEqual(teacher.get("/admin/scholarships").status_code, 403)
        self.assertEqual(teacher.get("/admin/teachers").status_code, 403)
        teachers_page = admin_client.get("/admin/teachers").get_data(as_text=True)
        self.assertIn("fourthyearbcssac", teachers_page)
        self.assertIn("Semester VII", teachers_page)

    def test_csrf_token_is_required_for_post_forms(self):
        sac.app.config["CSRF_ENABLED"] = True
        try:
            client = sac.app.test_client()
            password = self.created_logins["fybcssac"]
            blocked = client.post("/teacher/login", data={"username": "fybcssac", "password": password})
            self.assertEqual(blocked.status_code, 303)
            with client.session_transaction() as flask_session:
                self.assertNotIn("user_id", flask_session)
            page = client.get("/teacher/login").get_data(as_text=True)
            token = page.split('name="csrf_token" value="', 1)[1].split('"', 1)[0]
            allowed = client.post("/teacher/login", data={
                "username": "fybcssac", "password": password, "csrf_token": token,
            })
            self.assertEqual(allowed.status_code, 302)
            self.assertIn("/teacher/dashboard", allowed.location)
        finally:
            sac.app.config["CSRF_ENABLED"] = False

    def test_repeated_wrong_passwords_lock_the_account(self):
        for attempt in range(5):
            _, response = self.staff_login("sybcssac", "wrong-password")
            self.assertIn(b"Invalid teacher username or password.", response.data)
        _, locked = self.staff_login("sybcssac")  # even the right password is refused while locked
        self.assertEqual(locked.status_code, 200)
        self.assertIn(b"locked for 15 minutes", locked.data)
        with sac.app.app_context():
            account = sac.User.query.filter_by(username="sybcssac").one()
            account.locked_until = sac.datetime.now(sac.timezone.utc) - sac.timedelta(seconds=1)
            sac.db.session.commit()
        _, unlocked = self.staff_login("sybcssac")
        self.assertEqual(unlocked.status_code, 302)
        student = sac.app.test_client()
        for attempt in range(5):
            student.post("/login", data={"email": "fybsc@example.edu", "password": "nope"})
        locked_student = student.post("/login", data={"email": "fybsc@example.edu", "password": self.PASSWORD})
        self.assertIn(b"locked for 15 minutes", locked_student.data)
        home = sac.app.test_client().get("/")
        self.assertEqual(home.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(home.headers.get("X-Content-Type-Options"), "nosniff")

    def test_header_uses_correct_college_name_and_location(self):
        client = sac.app.test_client()
        for path in ("/", "/register", "/login", "/teacher/login", "/admin/login"):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn(sac.COLLEGE, response.get_data(as_text=True), path)
        home = client.get("/").get_data(as_text=True)
        self.assertIn("Shardanagar, Malegaon Bk., Baramati, Pune, Maharashtra", home)
        self.assertIn("Agricultural Development Trust", home)
        self.assertNotIn("Shardanager", home)
        student = sac.app.test_client()
        with student.session_transaction() as session:
            session["user_id"] = self.students["FYBSc"]["user_id"]
        self.assertIn(sac.COLLEGE, student.get("/profile").get_data(as_text=True))
        record_id = self.students["FYBSc"]["record_id"]
        self.assertIn(sac.COLLEGE, student.get(f"/sac/{record_id}/preview").get_data(as_text=True))
        admin, login_response = self.staff_login("main-admin", "admin-password", admin=True)
        self.assertEqual(login_response.status_code, 302)
        self.assertIn(sac.COLLEGE, admin.get("/admin").get_data(as_text=True))


class BScSpecialisationTests(WorkflowFixture, unittest.TestCase):
    """End-to-end tests for B.Sc. specialisations, publication scoping, import logs, and migrations."""

    def setUp(self):
        super().setUp()
        with sac.app.app_context():
            admin = sac.User(
                username="bsc-admin",
                password_hash=sac.generate_password_hash("admin-password"),
                role="admin", assigned_faculty="*", assigned_class_name="*",
            )
            sac.db.session.add(admin)
            sac.db.session.commit()
        self.admin_client = sac.app.test_client()
        self.admin_client.post("/admin/login", data={"username": "bsc-admin", "password": "admin-password"})
        self.student_client.post("/login", data={"email": "student@example.edu", "password": "student-password"})

    def test_admin_manages_bsc_specialisations_and_keeps_records_on_disable(self):
        page = self.admin_client.get("/admin/syllabus").get_data(as_text=True)
        self.assertIn("B.Sc. Specialisations", page)
        self.assertIn("Botany", page)

        with sac.app.app_context():
            botany = sac.BScSpecialisation.query.filter_by(name="Botany").first()
            self.assertFalse(botany.is_enabled)
            botany_id = botany.id

        enable = self.admin_client.post(
            "/admin/syllabus/bsc-specialisations",
            data={"action": "toggle", "specialisation_id": str(botany_id)},
            follow_redirects=True,
        )
        self.assertIn("now enabled", enable.get_data(as_text=True))

        added = self.admin_client.post(
            "/admin/syllabus/bsc-specialisations",
            data={"action": "add", "name": "Biotechnology"},
            follow_redirects=True,
        )
        self.assertIn("Biotechnology", added.get_data(as_text=True))

        with sac.app.app_context():
            self.assertTrue(sac.db.session.get(sac.BScSpecialisation, botany_id).is_enabled)
            biotech = sac.BScSpecialisation.query.filter_by(name="Biotechnology").first()
            self.assertIsNotNone(biotech)
            self.assertFalse(biotech.is_enabled)
            self.assertTrue(sac.AuditLog.query.filter_by(entity_type="bsc_specialisation").count() >= 2)

        # Disabling preserves student/syllabus records
        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.faculty = "B.Sc."
            student.specialisation = "Botany"
            sac.db.session.commit()

        disable = self.admin_client.post(
            "/admin/syllabus/bsc-specialisations",
            data={"action": "toggle", "specialisation_id": str(botany_id)},
            follow_redirects=True,
        )
        self.assertIn("now disabled", disable.get_data(as_text=True))
        with sac.app.app_context():
            self.assertFalse(sac.db.session.get(sac.BScSpecialisation, botany_id).is_enabled)
            self.assertEqual(sac.db.session.get(sac.Student, self.student_profile_id).specialisation, "Botany")

    def test_upsert_identity_key_import_log_and_publication_isolation(self):
        with sac.app.app_context():
            for spec_name in ("Botany", "Chemistry"):
                sac.BScSpecialisation.query.filter_by(name=spec_name).first().is_enabled = True
            sac.db.session.commit()

        self.admin_client.post("/admin/syllabus", data={"name": "BSc NEP 2024", "effective_from": "2024"})
        with sac.app.app_context():
            pattern_id = sac.SyllabusPattern.query.one().id

        csv_data = (
            "Faculty,Specialisation,Class,Semester,Category,Subject Name,Course Code,Credits,Type,Elective Group,Choose Count,Option\n"
            "B.Sc.,Botany,FYBSc,Semester I,Major,Plant Diversity,BOT-101,2,Compulsory,,,\n"
            "B.Sc.,Botany,FYBSc,Semester I,AEC,English Common,AEC-101,2,Compulsory,,,\n"
            "B.Sc.,Botany,FYBSc,Semester I,OE,Agro-tourism,OE-101,2,Optional,Botany OE,1,Agro\n"
            "B.Sc.,Botany,FYBSc,Semester I,OE,Medicinal Plants,OE-102,2,Optional,Botany OE,1,Medicinal\n"
            "B.Sc.,Chemistry,FYBSc,Semester I,AEC,English Common,AEC-101,2,Compulsory,,,\n"
            "B.Sc.,Chemistry,FYBSc,Semester I,Major,Inorganic Chemistry,CHE-101,2,Compulsory,,,\n"
            "B.Sc.,,FYBSc,Semester I,Major,Missing Spec Row,BAD-101,2,Compulsory,,,\n"
            "B.Sc.,Botany,SYBSc,Semester III,Major,Plant Physiology,BOT-201,2,Compulsory,,,\n"
            "B.Sc.,Botany,TYBSc,Semester V,Major,Taxonomy,BOT-301,2,Compulsory,,,\n"
        )
        imp = self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/import",
            data={"file": (io.BytesIO(csv_data.encode("utf-8")), "bsc_test.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        page = imp.get_data(as_text=True)
        self.assertIn("8 added", page)
        self.assertIn("bsc_test.csv", page)

        with sac.app.app_context():
            # Every inserted row must have a non-empty identity_key.
            all_rows = sac.SyllabusSubject.query.filter_by(pattern_id=pattern_id).all()
            self.assertEqual(len(all_rows), 8)
            self.assertTrue(all(row.identity_key for row in all_rows))
            # Same course code AEC-101 safely exists under both Botany and Chemistry.
            aec_specs = sorted(
                r.specialisation for r in sac.SyllabusSubject.query.filter_by(course_code="AEC-101").all()
            )
            self.assertEqual(aec_specs, ["Botany", "Chemistry"])
            # Import log persisted
            log = sac.SyllabusImportLog.query.filter_by(pattern_id=pattern_id).one()
            self.assertEqual((log.added, log.updated, log.skipped), (8, 0, 1))
            self.assertIn("specialisation", log.details.lower())

        # Cannot publish Botany Sem I before verifying
        refuse = self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/publication",
            data={"faculty": "B.Sc.", "specialisation": "Botany", "class_name": "FYBSc", "semester": "Semester I", "action": "publish"},
            follow_redirects=True,
        )
        self.assertIn("Verify FYBSc (Botany) Semester I subjects before publishing", refuse.get_data(as_text=True))

        # Verify & publish pattern + Botany FY/SY/TY scopes (leave Chemistry unpublished!)
        for cls_name, sem in (("FYBSc", "Semester I"), ("SYBSc", "Semester III"), ("TYBSc", "Semester V")):
            self.admin_client.post(
                f"/admin/syllabus/{pattern_id}/verify",
                data={"faculty": "B.Sc.", "specialisation": "Botany", "class_name": cls_name, "semester": sem, "action": "verify"},
            )
            self.admin_client.post(
                f"/admin/syllabus/{pattern_id}/publication",
                data={"faculty": "B.Sc.", "specialisation": "Botany", "class_name": cls_name, "semester": sem, "action": "publish"},
            )
        self.admin_client.post(f"/admin/syllabus/{pattern_id}/status", data={"action": "publish"})

        with sac.app.app_context():
            # Botany FY/SY/TY resolve cleanly
            self.assertIsNotNone(sac.syllabus_offering("B.Sc.", "FYBSc", "Semester I", "2024-25", "Botany"))
            self.assertIsNotNone(sac.syllabus_offering("B.Sc.", "SYBSc", "Semester III", "2025-26", "Botany"))
            self.assertIsNotNone(sac.syllabus_offering("B.Sc.", "TYBSc", "Semester V", "2026-27", "Botany"))
            # Chemistry Sem I and Botany Sem II stay hidden
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "FYBSc", "Semester I", "2024-25", "Chemistry"))
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "FYBSc", "Semester II", "2024-25", "Botany"))
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "FYBSc", "Semester I", "2024-25", None))

        # FY/SY/TY student card flow + /api/syllabus + PDF download
        api_bot = self.student_client.get(
            "/api/syllabus?faculty=B.Sc.&class_name=FYBSc&semester=Semester+I&academic_year=2024-25&specialisation=Botany"
        ).get_json()
        self.assertEqual(api_bot["status"], "published")
        api_chem = self.student_client.get(
            "/api/syllabus?faculty=B.Sc.&class_name=FYBSc&semester=Semester+I&academic_year=2024-25&specialisation=Chemistry"
        ).get_json()
        self.assertEqual(api_chem["status"], "pending")

        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            student.faculty = "B.Sc."
            student.class_name = "FYBSc"
            student.specialisation = "Botany"
            # Add valid photo marker if needed for /sac/new
            card_fy = sac.SACRecord(
                student_id=student.id, faculty="B.Sc.", class_name="FYBSc", specialisation="Botany",
                academic_year="2024-25", semester="Semester I", status="Draft",
                **{key: value for key, value in self.valid_academic_values().items()},
            )
            card_sy = sac.SACRecord(
                student_id=student.id, faculty="B.Sc.", class_name="SYBSc", specialisation="Botany",
                academic_year="2025-26", semester="Semester III", status="Draft",
                **{key: value for key, value in self.valid_academic_values().items()},
            )
            card_ty = sac.SACRecord(
                student_id=student.id, faculty="B.Sc.", class_name="TYBSc", specialisation="Botany",
                academic_year="2026-27", semester="Semester V", status="Draft",
                **{key: value for key, value in self.valid_academic_values().items()},
            )
            sac.db.session.add_all([card_fy, card_sy, card_ty])
            sac.db.session.flush()
            self.assertTrue(sac.fill_card_subjects(card_sy))
            self.assertTrue(sac.fill_card_subjects(card_ty))
            sac.db.session.commit()
            fy_id, sy_id, ty_id = card_fy.id, card_sy.id, card_ty.id

        fy_page = self.student_client.get(f"/sac/{fy_id}/subjects").get_data(as_text=True)
        self.assertIn("Plant Diversity", fy_page)
        self.assertIn("Botany", fy_page)
        self.assertNotIn("Inorganic Chemistry", fy_page)

        saved_fy = self.student_client.post(
            f"/sac/{fy_id}/subjects", data={"group_Botany OE": "opt:Agro"},
        )
        self.assertEqual(saved_fy.status_code, 302)
        with sac.app.app_context():
            fy_names = sorted(s.name for s in sac.db.session.get(sac.SACRecord, fy_id).subjects)
            sy_names = sorted(s.name for s in sac.db.session.get(sac.SACRecord, sy_id).subjects)
            ty_names = sorted(s.name for s in sac.db.session.get(sac.SACRecord, ty_id).subjects)
            self.assertEqual(fy_names, ["Agro-tourism", "English Common", "Plant Diversity"])
            self.assertEqual(sy_names, ["Plant Physiology"])
            self.assertEqual(ty_names, ["Taxonomy"])

        pdf_fy = self.student_client.get(f"/download-sample-sac/{fy_id}")
        self.assertEqual(pdf_fy.status_code, 200)
        self.assertEqual(pdf_fy.mimetype, "application/pdf")

        # Unverifying Botany Sem I automatically unpublishes its SyllabusPublication.
        self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/verify",
            data={"faculty": "B.Sc.", "specialisation": "Botany", "class_name": "FYBSc", "semester": "Semester I", "action": "unverify"},
        )
        with sac.app.app_context():
            pub = sac.SyllabusPublication.query.filter_by(
                pattern_id=pattern_id, faculty="B.Sc.", specialisation="Botany",
                class_name="FYBSc", semester="Semester I",
            ).first()
            self.assertFalse(pub.is_published)
            self.assertIsNone(sac.syllabus_offering("B.Sc.", "FYBSc", "Semester I", "2024-25", "Botany"))

    def test_existing_bcs_bca_ba_bcom_workflows_still_work(self):
        self.admin_client.post("/admin/syllabus", data={"name": "Multi Faculty NEP", "effective_from": "2024"})
        with sac.app.app_context():
            pattern_id = sac.SyllabusPattern.query.one().id

        csv_data = (
            "Faculty,Class,Semester,Category,Subject Name,Course Code,Credits,Type,Elective Group,Choose Count,Option\n"
            "BCS,FYBCS,Semester I,Major,CS Paper,CS-101,2,Compulsory,,,\n"
            "BCA,FYBCA,Semester I,Major,BCA Paper,BCA-101,2,Compulsory,,,\n"
            "B.A.,FYBA,Semester I,Major,BA Paper,BA-101,2,Compulsory,,,\n"
            "B.Com.,FYBCom,Semester I,Major,BCom Paper,COM-101,2,Compulsory,,,\n"
        )
        imp = self.admin_client.post(
            f"/admin/syllabus/{pattern_id}/import",
            data={"file": (io.BytesIO(csv_data.encode("utf-8")), "multi.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn("4 added", imp.get_data(as_text=True))

        for fac, cls_name in (
            ("BCS / B.Sc. Computer Science", "FYBCS"),
            ("BCA", "FYBCA"),
            ("B.A.", "FYBA"),
            ("B.Com.", "FYBCom"),
        ):
            self.admin_client.post(
                f"/admin/syllabus/{pattern_id}/verify",
                data={"faculty": fac, "class_name": cls_name, "semester": "Semester I", "action": "verify"},
            )
        self.admin_client.post(f"/admin/syllabus/{pattern_id}/status", data={"action": "publish"})

        with sac.app.app_context():
            student = sac.db.session.get(sac.Student, self.student_profile_id)
            for (fac, cls_name, expected_code, year) in (
                ("BCS / B.Sc. Computer Science", "FYBCS", "CS-101", "2024-25"),
                ("BCA", "FYBCA", "BCA-101", "2025-26"),
                ("B.A.", "FYBA", "BA-101", "2027-28"),
                ("B.Com.", "FYBCom", "COM-101", "2028-29"),
            ):
                offering = sac.syllabus_offering(fac, cls_name, "Semester I", year)
                self.assertIsNotNone(offering, fac)
                self.assertEqual([s.course_code for s in offering["compulsory"]], [expected_code])
                card = sac.SACRecord(
                    student_id=student.id, faculty=fac, class_name=cls_name,
                    academic_year=year, semester="Semester I",
                    status="Draft",
                    **{key: value for key, value in self.valid_academic_values().items()},
                )
                sac.db.session.add(card)
                sac.db.session.flush()
                self.assertTrue(sac.fill_card_subjects(card))
                sac.db.session.commit()
                self.assertEqual([s.course_code for s in card.subjects], [expected_code])


class StandardClassTeacherSystemTests(WorkflowFixture, unittest.TestCase):
    """Covers all 10 class-wise teacher login, scoping, submitted-SAC, and security tests."""

    def setUp(self):
        super().setUp()
        with sac.app.app_context():
            for name in ("Botany", "Chemistry"):
                sac.BScSpecialisation.query.filter_by(name=name).first().is_enabled = True
            self.admin = sac.User(
                username="super-admin", role="admin",
                password_hash=sac.generate_password_hash("Admin-Secure-2026!"),
                assigned_faculty="*", assigned_class_name="*",
            )
            sac.db.session.add(self.admin)
            sac.db.session.commit()

            self.records = {}
            self.students = {}
            self._add_student("FYBCS", "BCS / B.Sc. Computer Science", "PRN-FYBCS-SUB", status="Submitted")
            self._add_student("SYBCS", "BCS / B.Sc. Computer Science", "PRN-SYBCS-SUB", status="Submitted")
            self._add_student("TYBCS", "BCS / B.Sc. Computer Science", "PRN-TYBCS-SUB", status="Submitted")
            self._add_student("TYBCS", "BCS / B.Sc. Computer Science", "PRN-TYBCS-DRF", status="Draft")
            self._add_student("TYBCS", "BCS / B.Sc. Computer Science", "PRN-TYBCS-NON", status=None)
            self._add_student("FYBCA", "BCA", "PRN-FYBCA-SUB", status="Submitted")
            self._add_student("TYBSc", "B.Sc.", "PRN-TYBSC-BOT", status="Submitted", specialisation="Botany")
            self._add_student("TYBSc", "B.Sc.", "PRN-TYBSC-CHE", status="Submitted", specialisation="Chemistry")

    def _add_student(self, class_name, faculty, prn, status="Submitted", specialisation=None):
        slug = prn.lower().replace("-", "")
        user = sac.User(
            username=f"st-{slug}", email=f"{slug}@example.edu", role="student",
            password_hash=sac.generate_password_hash("student-password"),
        )
        user.student = sac.Student(
            name=f"Student {prn}", faculty=faculty, class_name=class_name,
            specialisation=specialisation, prn=prn, roll_no="1",
            devanagari_name="विद्यार्थी", mother_name="आई", father_name="वडील",
            mobile="9876543210", parent_mobile="9876543211", address="Baramati",
        )
        sac.db.session.add(user)
        sac.db.session.flush()
        record_id = None
        if status is not None:
            record = sac.SACRecord(
                student_id=user.student.id, academic_year="2026-27",
                semester=sac.class_semesters(class_name)[0], status=status,
                faculty=faculty, class_name=class_name, specialisation=specialisation,
                submitted_at=(sac.datetime.now(sac.timezone.utc) if status != "Draft" else None),
                **self.valid_academic_values(),
            )
            sac.db.session.add(record)
            sac.db.session.flush()
            record_id = record.id
        sac.db.session.commit()
        self.students[prn] = user.student.id
        self.records[prn] = record_id

    def _login_and_change_password(self, username, initial_password, new_password="Teacher-New-Password-2026!"):
        client = sac.app.test_client()
        resp = client.post("/teacher/login", data={"username": username, "password": initial_password})
        self.assertEqual(resp.status_code, 302, username)
        dash = client.get("/teacher/dashboard")
        self.assertEqual(dash.status_code, 302)
        self.assertIn("/admin/change-password", dash.location)
        changed = client.post("/admin/change-password", data={
            "current_password": initial_password,
            "new_password": new_password,
            "confirm_password": new_password,
        })
        self.assertEqual(changed.status_code, 302)
        return client

    def test_standard_teacher_provisioning_hashing_and_all_10_scenarios(self):
        # CLI provisions all 22 standard lowercase class logins without printing passwords.
        result = sac.app.test_cli_runner().invoke(args=["provision-standard-teachers"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Created 22 standard class teacher login(s)", result.output)
        self.assertNotIn("@123", result.output)  # passwords never printed!

        expected_usernames = {
            "fybcs", "sybcs", "tybcs", "fourthyearbcs",
            "fybca", "sybca", "tybca",
            "fybsc", "sybsc", "tybsc",
            "fyba", "syba", "tyba",
            "fybcom", "sybcom", "tybcom",
            "fybvoc", "sybvoc", "tybvoc",
            "fyhomescience", "syhomescience", "tyhomescience",
        }
        with sac.app.app_context():
            for username in expected_usernames:
                acc = sac.User.query.filter_by(username=username).one()
                self.assertEqual(acc.role, "teacher")
                self.assertTrue(acc.must_change_password)
                self.assertTrue(acc.is_active)
                self.assertTrue(acc.password_hash.startswith(("scrypt:", "pbkdf2:")))
                self.assertTrue(sac.check_password_hash(acc.password_hash, f"{username}@123"))

        # Test 7: Incorrect password rejected
        bad = sac.app.test_client().post("/teacher/login", data={"username": "tybcs", "password": "wrong"})
        self.assertEqual(bad.status_code, 200)
        self.assertIn(b"Invalid teacher username or password.", bad.data)

        # Test 1 & Test 8: tybcs logs in with tybcs@123, forced to change password, sees ONLY submitted TYBCS
        tybcs = self._login_and_change_password("tybcs", "tybcs@123")
        # Re-running provisioning NEVER overwrites tybcs's changed password and reports conflicts
        rerun = sac.app.test_cli_runner().invoke(args=["provision-standard-teachers"])
        self.assertIn("Created 0", rerun.output)
        self.assertIn("Skipped 22 existing username(s)", rerun.output)
        with sac.app.app_context():
            self.assertTrue(sac.check_password_hash(
                sac.User.query.filter_by(username="tybcs").one().password_hash,
                "Teacher-New-Password-2026!",
            ))

        tybcs_page = tybcs.get("/teacher/dashboard").get_data(as_text=True)
        self.assertIn("PRN-TYBCS-SUB", tybcs_page)
        for hidden in ("PRN-TYBCS-DRF", "PRN-TYBCS-NON", "PRN-FYBCS-SUB", "PRN-SYBCS-SUB", "PRN-FYBCA-SUB", "PRN-TYBSC-BOT"):
            self.assertNotIn(hidden, tybcs_page)
        # Even manual URL params ?status=all / ?status=draft / ?status=none cannot reveal Draft or No-SAC students!
        for qs in ("?status=all", "?status=draft", "?status=none", "?faculty=BCA&class_name=FYBCA"):
            forced = tybcs.get(f"/teacher/dashboard{qs}").get_data(as_text=True)
            self.assertNotIn("PRN-TYBCS-DRF", forced)
            self.assertNotIn("PRN-TYBCS-NON", forced)
            self.assertNotIn("PRN-FYBCA-SUB", forced)
        # /admin/students for a scoped teacher also hides Draft / No-SAC students.
        tybcs_students = tybcs.get("/admin/students").get_data(as_text=True)
        self.assertIn("Student PRN-TYBCS-SUB", tybcs_students)
        self.assertNotIn("Student PRN-TYBCS-DRF", tybcs_students)
        self.assertNotIn("Student PRN-TYBCS-NON", tybcs_students)

        # Test 2: fybcs sees ONLY submitted FYBCS
        fybcs = self._login_and_change_password("fybcs", "fybcs@123")
        fybcs_page = fybcs.get("/teacher/dashboard").get_data(as_text=True)
        self.assertIn("PRN-FYBCS-SUB", fybcs_page)
        self.assertNotIn("PRN-TYBCS-SUB", fybcs_page)

        # Test 4: fybca sees ONLY submitted FYBCA
        fybca = self._login_and_change_password("fybca", "fybca@123")
        fybca_page = fybca.get("/teacher/dashboard").get_data(as_text=True)
        self.assertIn("PRN-FYBCA-SUB", fybca_page)
        self.assertNotIn("PRN-TYBCS-SUB", fybca_page)

        # Test 3: tybsc (unscoped) sees both Botany & Chemistry; Botany-scoped teacher sees ONLY Botany!
        tybsc = self._login_and_change_password("tybsc", "tybsc@123")
        tybsc_page = tybsc.get("/teacher/dashboard").get_data(as_text=True)
        self.assertIn("PRN-TYBSC-BOT", tybsc_page)
        self.assertIn("PRN-TYBSC-CHE", tybsc_page)
        self.assertNotIn("PRN-TYBCS-SUB", tybsc_page)

        # Test 5: IDOR — tybcs cannot access FYBCS/FYBCA/TYBSc student profiles or SAC cards via URL
        for other_prn in ("PRN-FYBCS-SUB", "PRN-FYBCA-SUB", "PRN-TYBSC-BOT"):
            self.assertEqual(tybcs.get(f"/admin/students/{self.students[other_prn]}").status_code, 404)
            self.assertEqual(tybcs.get(f"/admin/applications/{self.records[other_prn]}").status_code, 404)
            self.assertEqual(tybcs.post(f"/teacher/sac/{self.records[other_prn]}/approve").status_code, 404)

        # Test 6: Teacher cannot access Admin routes
        for admin_path in ("/admin", "/admin/teachers", "/admin/syllabus"):
            self.assertEqual(tybcs.get(admin_path).status_code, 403, admin_path)

        # Test 9: Logout clears session; dashboard access redirects to login
        tybcs.get("/logout")
        after_logout = tybcs.get("/teacher/dashboard")
        self.assertEqual(after_logout.status_code, 302)
        self.assertIn("/login", after_logout.location)

        # Test 10: Admin creates a B.Sc. Botany-scoped teacher and sees ALL classes & students (incl. Draft/No-SAC)
        admin_client = sac.app.test_client()
        self.assertEqual(
            admin_client.post("/admin/login", data={"username": "super-admin", "password": "Admin-Secure-2026!"}).status_code,
            302,
        )
        admin_students_page = admin_client.get("/admin/students").get_data(as_text=True)
        for prn in ("PRN-FYBCS-SUB", "PRN-TYBCS-SUB", "PRN-TYBCS-DRF", "PRN-TYBCS-NON", "PRN-FYBCA-SUB", "PRN-TYBSC-BOT", "PRN-TYBSC-CHE"):
            self.assertIn(f"Student {prn}", admin_students_page)

        created_bot = admin_client.post("/admin/teachers", data={
            "action": "create_teacher",
            "new_username": "tybsc.botany",
            "class_name": "TYBSc",
            "specialisation": "Botany",
            "new_password": "Botany-Teacher-2026!",
            "confirm_new_password": "Botany-Teacher-2026!",
        }, follow_redirects=True)
        self.assertIn("tybsc.botany", created_bot.get_data(as_text=True))
        self.assertNotIn("Botany-Teacher-2026!", created_bot.get_data(as_text=True))

        bot_client = sac.app.test_client()
        self.assertEqual(
            bot_client.post("/teacher/login", data={"username": "tybsc.botany", "password": "Botany-Teacher-2026!"}).status_code,
            302,
        )
        bot_page = bot_client.get("/teacher/dashboard").get_data(as_text=True)
        self.assertIn("PRN-TYBSC-BOT", bot_page)
        self.assertNotIn("PRN-TYBSC-CHE", bot_page)
        self.assertEqual(bot_client.get(f"/admin/students/{self.students['PRN-TYBSC-CHE']}").status_code, 404)
        self.assertEqual(bot_client.get(f"/admin/applications/{self.records['PRN-TYBSC-CHE']}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
