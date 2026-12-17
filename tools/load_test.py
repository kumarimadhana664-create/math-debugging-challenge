"""Pretend to be many students at once, against a running website.

    python tools/load_test.py --url http://localhost:5000 --students 75

It registers students with enrolment numbers starting LOAD, so run it BEFORE the
competition and then clear the data with: python database.py reset-competition
"""
import argparse
import http.cookiejar
import json
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

QUESTIONS = json.loads((Path(__file__).resolve().parent.parent / "data" / "questions.json")
                       .read_text(encoding="utf-8"))


def student(base, index, count):
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    waits, busy = [], 0

    def page(path, form=None):
        data = urllib.parse.urlencode(form).encode() if form else None
        with opener.open(base + path, data, timeout=120) as response:
            return response.read().decode()

    def token(html):
        return re.search(r'name="csrf-token" content="(\w+)"', html).group(1)

    def api(path, csrf, body):
        request = urllib.request.Request(
            base + path, json.dumps(body).encode(),
            {"Content-Type": "application/json", "X-CSRF-Token": csrf})
        with opener.open(request, timeout=120) as response:
            return json.load(response)

    html = page("/")
    html = page("/register", {
        "csrf_token": token(html), "full_name": "Load Tester",
        "enrolment": f"LOAD{int(time.time()) % 100000}{index:03d}",
        "department": "Testing", "year": "I", "section": "A"})
    html = page("/start", {"csrf_token": token(html)})
    for q in QUESTIONS[:count]:
        body = {"question": q["number"], "code": q["corrected_code"]}
        started = time.time()
        while True:
            try:
                run = api("/api/run", token(html), body)
                break
            except urllib.error.HTTPError as error:
                if error.code != 503 or busy > 5:
                    raise
                busy += 1
        waits.append(time.time() - started)
        if not run["passed"]:
            raise RuntimeError(f"Q{q['number']} failed: {run['status']} {run['error'][-200:]}")
        api("/api/submit", token(html), {**body, "run_id": run["run_id"]})
        html = page("/question")
    return waits, busy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:5000")
    parser.add_argument("--students", type=int, default=75)
    parser.add_argument("--questions", type=int, default=3)
    args = parser.parse_args()
    started = time.time()
    waits, errors, busy = [], [], 0
    with ThreadPoolExecutor(args.students) as pool:
        jobs = [pool.submit(student, args.url.rstrip("/"), i, args.questions)
                for i in range(args.students)]
        for job in jobs:
            try:
                got, retried = job.result()
                waits += got
                busy += retried
            except Exception as error:  # report every failure, keep going
                errors.append(repr(error))
    print(f"{args.students} students, {args.questions} questions each, "
          f"{time.time() - started:.0f} s in total")
    print(f"successful students: {args.students - len(errors)}, failed: {len(errors)}")
    if waits:
        waits.sort()
        print(f"Run Code wait: median {statistics.median(waits):.1f} s, "
              f"95th percentile {waits[int(len(waits) * .95)]:.1f} s, slowest {waits[-1]:.1f} s")
        print(f"'runner busy' retries: {busy}")
    for line in sorted(set(errors))[:5]:
        print(" ", line)


if __name__ == "__main__":
    main()
