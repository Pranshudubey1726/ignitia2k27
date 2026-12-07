# Ignitia Tickets

Event registration web app with a dummy payment gateway, built with Flask and SQLite, packaged with Docker.
Hackathon demo: events are samples and no real payment is processed.

## Features
- Event list with live seat counts
- Registration with server-side validation
- DemoPay gateway: success, decline, retry and cancel
- QR ticket, printable, recoverable with code + email
- Organiser dashboard with sales figures and one-time check-in

## Run with Docker
    cp .env.example .env      # then edit both values
    docker compose up --build

Open http://localhost:8000. Admin is at /admin.

## Test payment values
| Method | Success | Decline |
|---|---|---|
| Card | 4111 1111 1111 1111 | 4000 0000 0000 0002 |
| UPI | success@demopay | fail@demopay |

## Deploy a public link (Render)
1. Push this folder to a GitHub repository (never commit `.env`).
2. On render.com choose New > Web Service and connect the repository.
3. Language: Docker. Instance type: Free.
4. Add environment variables `SECRET_KEY` (long random string), `ADMIN_PASSWORD`, `COOKIE_SECURE=1`.
5. Set the health check path to `/health`, then deploy.

Free instances sleep after 15 idle minutes, and the SQLite file is lost on restart or redeploy.
Open the site a few minutes before a demo. For permanent data, use a paid disk or PostgreSQL.

## How payment works
Register creates a PENDING order with the price read from the database.
DemoPay moves it to PAID or FAILED; Cancel moves it to CANCELLED.
Settlement runs in one locked transaction, so a repeat submit does not charge twice
and the last seat cannot be sold twice. Card numbers and UPI IDs are never stored.

## Security
CSRF tokens on every form, unguessable order links, parameterised SQL,
escaped templates, non-root container.

## Known limits
No login rate limiting, no email delivery, pending orders do not hold a seat,
and the gateway is simulated inside the app (no webhooks).

## Project layout
    app.py          routes, database, payment logic
    templates/      HTML pages
    static/         stylesheet
    tests/          automated tests (pip install -r requirements.txt pytest; python -m pytest)
