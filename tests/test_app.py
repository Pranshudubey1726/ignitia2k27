import re

import pytest

from app import connect, create_app


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"), "ADMIN_PASSWORD": "pw"})


def post(client, url, **data):
    client.get("/find")  # creates the CSRF token
    with client.session_transaction() as s:
        data["csrf_token"] = s["csrf"]
    return client.post(url, data=data)


def order(client, email="a@example.com", slug="hackathon"):
    r = post(client, f"/events/{slug}", name="Asha", email=email, phone="9876543210")
    assert r.status_code == 302
    return r.headers["Location"]


def row(app):
    return connect(app.config["DATABASE"]).execute("SELECT * FROM orders ORDER BY id DESC").fetchone()


def test_card_success_gives_ticket(app):
    c = app.test_client()
    url = order(c)
    r = post(c, url, method="card", card="4111 1111 1111 1111")
    page = c.get(r.headers["Location"]).get_data(as_text=True)
    assert re.search(r"IGN-[0-9A-F]{10}", page) and "<svg" in page
    assert row(app)["status"] == "PAID" and row(app)["amount"] == 199


def test_decline_then_retry_by_upi(app):
    c = app.test_client()
    url = order(c)
    assert "declined" in post(c, url, method="upi", upi="fail@demopay").get_data(as_text=True)
    assert row(app)["status"] == "FAILED"
    assert post(c, url, method="upi", upi="success@demopay").status_code == 302
    assert row(app)["status"] == "PAID"


def test_real_looking_card_rejected(app):
    c = app.test_client()
    post(c, order(c), method="card", card="5500000000000004")
    assert row(app)["status"] == "PENDING"


def test_cancelled_order_cannot_be_paid(app):
    c = app.test_client()
    url = order(c)
    post(c, url + "/cancel")
    post(c, url, method="upi", upi="success@demopay")
    assert row(app)["status"] == "CANCELLED"


def test_last_seat_sold_once(app):
    db = connect(app.config["DATABASE"])
    with db:
        db.execute("UPDATE events SET capacity=1 WHERE slug='hackathon'")
    c = app.test_client()
    first, second = order(c), order(c, "b@example.com")
    post(c, first, method="upi", upi="success@demopay")
    r = post(c, second, method="upi", upi="success@demopay")
    assert "sold out" in r.get_data(as_text=True)


def test_csrf_required(app):
    assert app.test_client().post("/events/hackathon", data={}).status_code == 400


def test_validation(app):
    r = post(app.test_client(), "/events/hackathon", name="A", email="x", phone="1")
    assert "valid email" in r.get_data(as_text=True)


def test_admin_checkin_once(app):
    c = app.test_client()
    post(c, order(c), method="upi", upi="success@demopay")
    code = row(app)["ticket_code"]
    assert c.get("/admin").status_code == 302
    post(c, "/admin/login", password="pw")
    post(c, "/admin/checkin", code=code)
    assert row(app)["checked_in"] == 1
    post(c, "/admin/checkin", code=code)
    assert "already used" in c.get("/admin").get_data(as_text=True)


def test_health(app):
    assert app.test_client().get("/health").json == {"status": "ok"}
