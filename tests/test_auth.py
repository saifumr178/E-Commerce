
import pytest
from app import app
from models import db, User


@pytest.fixture
def client():
    app.config["TESTING"] = True
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite://"

    with app.app_context():
        db.create_all()

        with app.test_client() as client:
            yield client

        db.session.remove()
        db.drop_all()


def test_register(client):
    response = client.post("/register", data={
        "username": "testuser",
        "password": "test123"
    }, follow_redirects=True)

    assert response.status_code == 200

    user = User.query.filter_by(username="testuser").first()
    assert user is not None


def test_login(client):
    client.post("/register", data={
        "username": "testuser",
        "password": "test123"
    })

    response = client.post("/login", data={
        "username": "testuser",
        "password": "test123"
    })

    assert response.status_code == 302


def test_wrong_password(client):
    client.post("/register", data={
        "username": "testuser",
        "password": "test123"
    })

    response = client.post("/login", data={
        "username": "testuser",
        "password": "wrong123"
    })

    assert response.status_code == 200
