"""Rebuild data/questions.json from the two competition Word files.

You only need this if the Word files change. It needs: pip install python-docx

    python tools/import_docx.py Debugging_Problems.docx Debugging_Answer.docx
"""
import json
import re
import sys
from pathlib import Path

import docx

OUTPUT = Path(__file__).resolve().parent.parent / "data" / "questions.json"
TITLE = re.compile(r"^Q(\d+)\.\s*(.*)$")
MARKS = re.compile(r"^(.*?)\s*\[\s*(\w+)\s*\|\s*(\d+)\s*pts?\s*\]\s*$")


def lines_of(path):
    # Word stores code indentation as non-breaking spaces, which Python rejects.
    return [p.text.replace("\xa0", " ").rstrip() for p in docx.Document(path).paragraphs]


def split_questions(lines):
    blocks, current = {}, None
    for line in lines:
        match = TITLE.match(line.strip())
        if match:
            current = int(match.group(1))
            blocks[current] = [match.group(2).strip()]
        elif current is not None:
            blocks[current].append(line)
    return blocks


def code(block, start, end=None):
    first = block.index(start) + 1
    last = block.index(end) if end else len(block)
    return "\n".join(block[first:last]).strip("\n")


def field(block, prefix):
    return next(x[len(prefix):].strip() for x in block if x.startswith(prefix))


def build(problems_path, answers_path):
    problems = split_questions(lines_of(problems_path))
    answers = split_questions(lines_of(answers_path))
    if sorted(problems) != list(range(1, 26)) or sorted(answers) != list(range(1, 26)):
        raise SystemExit("Both documents must contain Q1 to Q25.")
    questions = []
    for number in range(1, 26):
        problem, answer = problems[number], answers[number]
        header = MARKS.match(answer[0])
        if not header or header.group(1).strip() != problem[0]:
            raise SystemExit(f"Q{number}: titles or marks do not match between the documents.")
        questions.append({
            "number": number,
            "title": problem[0],
            "difficulty": header.group(2),
            "marks": int(header.group(3)),
            "task": field(problem, "Task:"),
            "buggy_code": code(problem, "Buggy program", "Expected output"),
            "expected_output": code(problem, "Expected output"),
            "corrected_code": code(answer, "Corrected program"),
            "bug_type": field(answer, "Bug type:"),
            "explanation": field(answer, "Explanation:"),
            "symptom": field(answer, "Symptom (buggy program):"),
        })
    return questions


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    result = build(sys.argv[1], sys.argv[2])
    OUTPUT.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(result)} questions, {sum(q['marks'] for q in result)} marks, to {OUTPUT}")
