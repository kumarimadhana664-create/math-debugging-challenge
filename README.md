# Mathematics Debugging Challenge

Flask + SQLite website for a Python debugging competition: 25 questions, 43 marks,
a student side and a private staff dashboard. No leaderboard.

Student programs run only inside throw-away **Docker** containers. Docker is required.

## 1. Run it on one computer (Windows, macOS or Linux)

This suits a college lab: one computer is the server and students open it over the
same network.

**Install once**

1. Python 3.10 or newer: <https://www.python.org/downloads/> (on Windows tick *Add Python to PATH*).
2. Docker: Docker Desktop on Windows/macOS, Docker Engine on Linux. Start it.

**Set up** (open a terminal in this folder)

Windows (PowerShell):

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
docker build -t mdc-sandbox sandbox
.venv\Scripts\python tools\verify_answers.py
.venv\Scripts\python database.py create-staff
.venv\Scripts\python app.py
```

macOS / Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
docker build -t mdc-sandbox sandbox
.venv/bin/python tools/verify_answers.py
.venv/bin/python database.py create-staff
.venv/bin/python app.py
```

`verify_answers.py` must end with **25 of 25 questions verified**. Do not hold the
competition until it does.

- On the server: <http://localhost:5000/> (students), <http://localhost:5000/staff/login> (staff).
- From other computers: `http://SERVER-IP:5000/`. Find the IP with `ipconfig` (Windows)
  or `ip addr` / `ifconfig`, and allow port 5000 through the firewall.
- Stop with Ctrl+C. Data stays in `data/challenge.db`.

Over plain `http://` the staff password travels unencrypted on the network. Sign in as
staff on the server computer itself (localhost), or use the HTTPS setup below.

Optional settings: copy `.env.example` to `.env` and edit it.

## 2. Staff account

There is one staff account. Create it, or change its password, with:

```
python database.py create-staff
```

(use the `.venv` Python shown above). Changing it signs out existing staff sessions.

## 3. Put it online

You need a Linux server (VPS) on which you can run Docker. **Free website hosts such as
PythonAnywhere free, Render free, Vercel or Netlify cannot run the Docker sandbox**, so
do not use them. For 75 students use at least 4 CPU cores and 8 GB RAM; 8 cores is
more comfortable.

On Ubuntu, with a domain name pointing at the server:

```bash
sudo apt update && sudo apt install -y docker.io python3-venv caddy
sudo useradd --system --create-home --groups docker mdc
sudo cp -r math_debugging_challenge /opt/mdc && sudo chown -R mdc:mdc /opt/mdc
cd /opt/mdc
sudo -u mdc python3 -m venv .venv
sudo -u mdc .venv/bin/pip install -r requirements.txt
sudo -u mdc docker build -t mdc-sandbox sandbox
sudo -u mdc .venv/bin/python tools/verify_answers.py
sudo -u mdc .venv/bin/python database.py create-staff
printf 'HOST=127.0.0.1\nHTTPS=1\nBEHIND_PROXY=1\n' | sudo -u mdc tee .env
```

Create `/etc/systemd/system/mdc.service`:

```ini
[Unit]
Description=Mathematics Debugging Challenge
After=docker.service
Requires=docker.service

[Service]
User=mdc
WorkingDirectory=/opt/mdc
ExecStart=/opt/mdc/.venv/bin/python app.py
Restart=always

[Install]
WantedBy=multi-user.target
```

Replace `/etc/caddy/Caddyfile` with (use your domain):

```
challenge.example.com {
    reverse_proxy 127.0.0.1:5000
}
```

Then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now mdc
sudo systemctl restart caddy
```

Open ports 80 and 443. Caddy obtains the HTTPS certificate automatically.

Note: the `mdc` user can control Docker, which is powerful. Use this server only for the
competition. Run **one** copy of the app (do not start several worker processes).

## 4. Rehearsal and competition day

With the site running, in a second terminal:

```
python tools/load_test.py --url http://localhost:5000 --students 75
python database.py reset-competition
```

The second command backs up, then removes the test students. Check the waiting times
the load test prints; if they are long, use a computer with more CPU cores.

Before students arrive:

- The staff dashboard shows no red warning.
- One real run of a test registration works, then reset again.
- Turn off sleep/hibernation on the server computer.

During the event:

- **A student's computer crashed or the browser was closed and cleared:** Staff →
  Results → *allow re-entry*. The student registers again with the same name and
  enrolment number and continues where they stopped.
- **Wrong details typed at registration:** Staff → Results → *delete*, then register again.
- **Backup at any time:** `python database.py backup`

Afterwards: Staff → Download Report (Excel or CSV).

## 5. Marking rules

- Marks per question come from the answer document: Easy 1, Medium 2, Hard 3. Total 43.
- A program is correct when it runs without error and prints the expected output exactly.
  Only trailing spaces, trailing blank lines and Windows/Unix line endings are ignored.
- Students may run as often as they like. Every run is stored.
- Grading checks output only. A student who works out the result and just `print`s it
  would pass. Review suspicious answers with **view code**, which also shows how much of
  the original program was kept.

## 6. Tests

```
python -m unittest tests.test_app -v       # workflows and privacy (no Docker needed)
python -m unittest tests.test_sandbox -v   # attacks the real sandbox
python tools/verify_answers.py             # all 25 questions
```

## 7. Files

| Path | Purpose |
|---|---|
| `app.py` | Pages, API, staff dashboard, downloads |
| `database.py` | Tables and staff/reset/backup commands |
| `evaluator.py` | Docker sandbox and grading |
| `sandbox/Dockerfile` | Image that runs student code |
| `templates/`, `static/` | Pages, styles, scripts |
| `data/questions.json` | Questions **and answers**. Keep private |
| `data/challenge.db` | Created on first start |
| `tools/import_docx.py` | Rebuild questions from the Word files |

Keep this whole folder away from students: it contains the answer key.
