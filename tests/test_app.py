"""Workflow and privacy tests.   python -m unittest tests.test_app -v

These replace the sandbox with a stand-in that only recognises the programs from
the answer document, so they run without Docker and never execute student code.
The sandbox itself is tested in test_sandbox.py and tools/verify_answers.py.
"""
import csv
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import openpyxl  # noqa: E402

import app as webapp  # noqa: E402
import database  # noqa: E402
import evaluator  # noqa: E402

QUESTIONS = json.loads((ROOT / "data" / "questions.json").read_text(encoding="utf-8"))


def fake_run(code):
    for q in QUESTIONS:
        if code.strip() == q["corrected_code"].strip():
            return evaluator.Result("ok", q["expected_output"] + "\n")
    if "SYNTAX" in code:
        return evaluator.Result("syntax_error", "", "SyntaxError: invalid syntax")
    if "CRASH" in code:
        return evaluator.Result("runtime_error", "", "ZeroDivisionError: division by zero")
    return evaluator.Result("ok", "wrong\n")


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        os.environ["DATABASE_PATH"] = str(Path(self.folder.name) / "test.db")
        os.environ["SECRET_KEY"] = "test-key"
        os.environ["SHOW_MARKS_TO_STUDENTS"] = "0"
        self.real = evaluator.run_code, evaluator.check_sandbox
        evaluator.run_code, evaluator.check_sandbox = fake_run, lambda: None
        webapp._failed_logins.clear()
        self.app = webapp.create_app()
        database.set_staff("sir", "correct-horse")

    def tearDown(self):
        evaluator.run_code, evaluator.check_sandbox = self.real
        os.environ.pop("DATABASE_PATH")
        self.folder.cleanup()

    def token(self, client):
        with client.session_transaction() as session:
            session.setdefault("csrf", "t")
            return session["csrf"]

    def post(self, client, url, **data):
        return client.post(url, data={**data, "csrf_token": self.token(client)})

    def api(self, client, url, **body):
        return client.post(url, json=body, headers={"X-CSRF-Token": self.token(client)})

    def register(self, enrolment="24CS001", name="Asha Devi", client=None):
        client = client or self.app.test_client()
        response = self.post(client, "/register", full_name=name, enrolment=enrolment,
                             department="Mathematics", year="II", section="A")
        return client, response

    def student(self, enrolment="24CS001", name="Asha Devi"):
        client, _ = self.register(enrolment, name)
        self.post(client, "/start")
        return client

    def solve(self, client, number):
        code = QUESTIONS[number - 1]["corrected_code"]
        run = self.api(client, "/api/run", question=number, code=code).get_json()
        return self.api(client, "/api/submit", question=number, code=code, run_id=run["run_id"])

    def query(self, sql, *args):
        db = database.connect()
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def staff(self):
        client = self.app.test_client()
        self.post(client, "/staff/login", username="sir", password="correct-horse")
        return client


class StudentTests(Base):
    def test_registration_saves_all_fields(self):
        _, response = self.register(enrolment=" 24cs 001 ")
        self.assertEqual(response.status_code, 302)
        row = self.query("SELECT * FROM students")[0]
        self.assertEqual((row["full_name"], row["enrolment"], row["department"], row["year"],
                          row["section"]), ("Asha Devi", "24CS001", "Mathematics", "II", "A"))

    def test_required_fields_are_validated_on_the_server(self):
        client = self.app.test_client()
        response = self.post(client, "/register", full_name="", enrolment="!", department="",
                             year="9", section="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.query("SELECT * FROM students"), [])

    def test_duplicate_enrolment_is_rejected(self):
        self.register()
        _, response = self.register(enrolment="24cs001", name="Someone Else")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(len(self.query("SELECT * FROM students")), 1)

    def test_all_25_questions_load_in_order_and_hide_answers(self):
        client = self.student()
        for q in QUESTIONS:
            page = client.get("/question").get_data(as_text=True)
            self.assertIn(f"Q{q['number']}/25", page)
            shown = re.search(r'<pre class="original" id="original">(.*?)</pre>', page, re.S)
            from html import unescape
            self.assertEqual(unescape(shown.group(1)), q["buggy_code"])
            for secret in (q["explanation"], q["bug_type"]):
                self.assertNotIn(secret, unescape(page))
            self.assertNotIn(q["expected_output"], unescape(page))
            self.assertEqual(self.solve(client, q["number"]).status_code, 200)
        self.assertIn("Competition Completed!", client.get("/complete").get_data(as_text=True))
        self.assertEqual(self.query("SELECT SUM(marks_awarded) FROM submissions")[0][0], 43)
        self.assertIsNotNone(self.query("SELECT completed_at FROM students")[0][0])
        done = client.get("/complete").get_data(as_text=True)
        self.assertNotIn("Your Total Marks", done)

    def test_marks_can_be_switched_on(self):
        client = self.student()
        for number in range(1, 26):
            self.solve(client, number)
        os.environ["SHOW_MARKS_TO_STUDENTS"] = "1"
        self.assertIn("43 / 43", client.get("/complete").get_data(as_text=True))

    def test_bad_code_cannot_be_submitted(self):
        client = self.student()
        for code, status in (("print(1)", "incorrect"), ("SYNTAX(", "syntax_error"),
                             ("CRASH", "runtime_error")):
            run = self.api(client, "/api/run", question=1, code=code).get_json()
            self.assertEqual((run["status"], run["passed"], run["run_id"]), (status, False, None))
            row_id = self.query("SELECT MAX(id) FROM submissions")[0][0]
            forced = self.api(client, "/api/submit", question=1, code=code, run_id=row_id)
            self.assertEqual(forced.status_code, 409)
        self.assertEqual(self.query("SELECT * FROM submissions WHERE submitted = 1"), [])
        self.assertIn("Q1/25", client.get("/question").get_data(as_text=True))

    def test_submit_needs_the_exact_code_that_passed(self):
        client = self.student()
        good = QUESTIONS[0]["corrected_code"]
        run = self.api(client, "/api/run", question=1, code=good).get_json()
        changed = self.api(client, "/api/submit", question=1, code="print(1)",
                           run_id=run["run_id"])
        self.assertEqual(changed.status_code, 409)

    def test_questions_cannot_be_skipped(self):
        client = self.student()
        code = QUESTIONS[4]["corrected_code"]
        self.assertEqual(self.api(client, "/api/run", question=5, code=code).status_code, 409)
        self.assertEqual(self.api(client, "/api/submit", question=5, code=code,
                                  run_id=1).status_code, 409)
        self.assertEqual(client.get("/complete").status_code, 302)

    def test_cannot_start_before_instructions(self):
        client, _ = self.register()
        self.assertTrue(client.get("/question").location.endswith("/instructions"))
        self.assertEqual(self.api(client, "/api/run", question=1, code="x").status_code, 409)

    def test_no_duplicate_submissions_or_marks(self):
        client = self.student()
        code = QUESTIONS[0]["corrected_code"]
        first = self.api(client, "/api/run", question=1, code=code).get_json()
        second = self.api(client, "/api/run", question=1, code=code).get_json()
        for run_id, expected in ((first["run_id"], 200), (first["run_id"], 409),
                                 (second["run_id"], 409)):
            response = self.api(client, "/api/submit", question=1, code=code, run_id=run_id,
                                marks=100)
            self.assertEqual(response.status_code, expected)
        self.assertEqual(self.query("SELECT SUM(marks_awarded) FROM submissions")[0][0], 1)

    def test_database_refuses_a_second_accepted_answer(self):
        client = self.student()
        self.solve(client, 1)
        db = database.connect()
        with self.assertRaises(database.sqlite3.IntegrityError), db:
            db.execute("""INSERT INTO submissions (student_id, question_number, source_code,
                          actual_output, error_output, status, submitted, run_at)
                          VALUES (1, 1, '', '', '', 'correct', 1, '')""")
        db.close()

    def test_progress_and_draft_are_saved(self):
        client = self.student()
        self.solve(client, 1)
        self.api(client, "/api/draft", question=2, code="\nmy half finished work")
        page = client.get("/question").get_data(as_text=True)
        self.assertIn("Q2/25", page)
        self.assertIn("\n\nmy half finished work</textarea>", page)

    def test_student_b_cannot_use_student_a_run(self):
        a = self.student("24CS001", "Asha Devi")
        code = QUESTIONS[0]["corrected_code"]
        run = self.api(a, "/api/run", question=1, code=code).get_json()
        b = self.student("24CS002", "Bala Kumar")
        stolen = self.api(b, "/api/submit", question=1, code=code, run_id=run["run_id"])
        self.assertEqual(stolen.status_code, 409)
        page = b.get("/question").get_data(as_text=True)
        self.assertNotIn("Asha", page)
        self.assertNotIn("24CS001", page)

    def test_students_cannot_reach_staff_pages(self):
        client = self.student()
        self.solve(client, 1)
        for url in ("/staff", "/staff?tab=answers", "/staff/api/submission/1",
                    "/staff/export/results.csv", "/staff/export/all.xlsx"):
            response = client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn("/staff/login", response.location)
        self.assertEqual(self.post(client, "/staff/students/1/delete").status_code, 302)
        self.assertEqual(len(self.query("SELECT * FROM students")), 1)

    def test_private_files_are_not_served(self):
        client = self.app.test_client()
        for url in ("/data/questions.json", "/static/../data/questions.json",
                    "/static/%2e%2e/data/challenge.db", "/.env"):
            self.assertEqual(client.get(url).status_code, 404, url)

    def test_post_without_csrf_token_is_refused(self):
        client = self.student()
        self.assertEqual(client.post("/api/run", json={"question": 1, "code": "x"}).status_code, 400)
        self.assertEqual(client.post("/logout").status_code, 400)

    def test_logout(self):
        client = self.student()
        self.post(client, "/logout")
        self.assertEqual(client.get("/question").status_code, 302)

    def test_staff_can_allow_reentry(self):
        old = self.student()
        self.solve(old, 1)
        self.post(self.staff(), "/staff/students/1/reentry")
        self.assertEqual(old.get("/question").status_code, 302)  # old browser signed out
        _, wrong = self.register(name="Another Person")
        self.assertEqual(wrong.status_code, 409)
        new, response = self.register()
        self.assertEqual(response.status_code, 302)
        self.assertIn("Q2/25", new.get("/question").get_data(as_text=True))
        _, again = self.register()
        self.assertEqual(again.status_code, 409)

    def test_sandbox_failure_is_not_recorded_as_a_student_error(self):
        client = self.student()

        def broken(_code):
            raise evaluator.RunnerUnavailable("no docker")

        evaluator.run_code = broken
        self.assertEqual(self.api(client, "/api/run", question=1, code="x").status_code, 503)
        self.assertEqual(self.query("SELECT * FROM submissions"), [])


class StaffTests(Base):
    def test_wrong_password_and_lockout(self):
        client = self.app.test_client()
        codes = [self.post(client, "/staff/login", username="sir", password="no").status_code
                 for _ in range(9)]
        self.assertEqual(codes, [401] * 8 + [429])
        self.assertEqual(client.get("/staff").status_code, 302)

    def test_password_is_hashed(self):
        self.assertNotIn("correct-horse", self.query("SELECT password_hash FROM staff")[0][0])

    def test_dashboard_search_filter_and_answers(self):
        for i in range(75):
            client = self.student(f"24CS{i:03d}", f"Student {chr(65 + i % 26)}")
            self.solve(client, 1)
        self.api(client, "/api/run", question=2, code="CRASH")
        staff = self.staff()
        page = staff.get("/staff?tab=results").get_data(as_text=True)
        self.assertIn("Total Students: 75", page)
        self.assertEqual(page.count("24CS0"), 150)  # each shown once, plus its "answers" link
        self.assertIn("76 rows", staff.get("/staff").get_data(as_text=True))
        self.assertIn("1 row<", staff.get("/staff?q=24CS007").get_data(as_text=True))
        self.assertIn("1 row<", staff.get("/staff?question=2").get_data(as_text=True))
        self.assertIn("1 row<", staff.get("/staff?status=incorrect").get_data(as_text=True))
        self.assertIn("0 rows", staff.get("/staff?q=%25").get_data(as_text=True))
        from html import unescape
        answers = unescape(staff.get("/staff?tab=answers").get_data(as_text=True))
        for q in QUESTIONS:
            for key in ("buggy_code", "corrected_code", "expected_output", "explanation", "bug_type"):
                self.assertIn(q[key], answers)
        detail = staff.get("/staff/api/submission/1").get_json()
        self.assertEqual(detail["source_code"], QUESTIONS[0]["corrected_code"])
        self.assertEqual(detail["expected_output"], QUESTIONS[0]["expected_output"])
        self.assertIn("Analytics", staff.get("/staff?tab=analytics").get_data(as_text=True))

    def test_downloads_neutralise_spreadsheet_formulas(self):
        client = self.student()
        self.api(client, "/api/run", question=1, code="=HYPERLINK(1)")
        staff = self.staff()
        text = staff.get("/staff/export/submissions.csv").get_data().decode("utf-8-sig")
        row = list(csv.DictReader(io.StringIO(text)))[0]
        self.assertEqual(row["Submitted code"], "'=HYPERLINK(1)")
        results = staff.get("/staff/export/results.csv").get_data().decode("utf-8-sig")
        self.assertIn("24CS001", results)
        book = openpyxl.load_workbook(io.BytesIO(staff.get("/staff/export/all.xlsx").data))
        self.assertEqual(book.sheetnames, ["Results", "Submissions"])
        self.assertTrue(all(c.data_type != "f" for s in book for r in s for c in r))

    def test_delete_student(self):
        client = self.student()
        self.solve(client, 1)
        self.post(self.staff(), "/staff/students/1/delete")
        self.assertEqual(self.query("SELECT * FROM submissions"), [])
        self.assertEqual(client.get("/question").status_code, 302)


class GradingTests(unittest.TestCase):
    def test_only_trailing_space_and_line_endings_are_ignored(self):
        ok = evaluator.Result("ok", "a  \r\nb\n\n")
        self.assertTrue(evaluator.is_correct(ok, "a\nb"))
        for wrong in ("a b", " a\nb", "a\nB", "a\nb\nc"):
            self.assertFalse(evaluator.is_correct(evaluator.Result("ok", wrong), "a\nb"))
        self.assertFalse(evaluator.is_correct(evaluator.Result("runtime_error", "a\nb"), "a\nb"))


if __name__ == "__main__":
    unittest.main()
