"""Run all 25 corrected and buggy programs inside the real sandbox.

Do this once on the competition server, after building the image:

    python tools/verify_answers.py

Every corrected program must produce the expected output, and every buggy
program must be rejected.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import evaluator  # noqa: E402


def main():
    problem = evaluator.check_sandbox()
    if problem:
        raise SystemExit(problem)
    questions = json.loads((ROOT / "data" / "questions.json").read_text(encoding="utf-8"))
    failures = 0
    for q in questions:
        fixed = evaluator.run_code(q["corrected_code"])
        broken = evaluator.run_code(q["buggy_code"])
        fixed_ok = evaluator.is_correct(fixed, q["expected_output"])
        broken_rejected = not evaluator.is_correct(broken, q["expected_output"])
        good = fixed_ok and broken_rejected
        failures += not good
        print(f"Q{q['number']:<3} {'PASS' if good else 'FAIL'}  {q['marks']} mark(s)  "
              f"buggy: {broken.status:<14} {q['title']}")
        if not fixed_ok:
            print("     corrected program gave:", (fixed.stdout + fixed.stderr).strip()[-300:])
        if not broken_rejected:
            print("     the buggy program was accepted")
    print(f"\n{len(questions) - failures} of {len(questions)} questions verified, "
          f"{sum(q['marks'] for q in questions)} marks in total.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
