import pytest
from rest_framework import status
from rest_framework.test import APIClient

from users import totp
from users.models import User


@pytest.fixture
def api():
    return APIClient()


@pytest.mark.django_db
def test_totp_module():
    secret = totp.generate_secret()
    assert len(secret) == 32
    code = totp.generate_totp(secret)
    assert len(code) == 6
    assert totp.verify_totp(secret, code) is True
    assert totp.verify_totp(secret, "999999") is False


@pytest.mark.django_db
def test_2fa_setup_enable_disable(api):
    user = User.objects.create_user(email="learner@poliglot.kz", password="Password123!", name="Learner")
    api.force_authenticate(user=user)

    # 1. Setup
    res = api.get("/api/auth/2fa/setup/")
    assert res.status_code == status.HTTP_200_OK
    assert res.data["totp_enabled"] is False
    secret = res.data["secret"]
    assert "otpauth://" in res.data["otpauth_url"]

    # 2. Enable with invalid code
    res = api.post("/api/auth/2fa/enable/", {"code": "000000"})
    assert res.status_code == status.HTTP_400_BAD_REQUEST

    # 3. Enable with valid code
    valid_code = totp.generate_totp(secret)
    res = api.post("/api/auth/2fa/enable/", {"code": valid_code})
    assert res.status_code == status.HTTP_200_OK
    user.refresh_from_db()
    assert user.totp_enabled is True
    assert user.totp_secret == secret

    # 4. Disable with invalid password
    res = api.post("/api/auth/2fa/disable/", {"password": "WrongPassword"})
    assert res.status_code == status.HTTP_400_BAD_REQUEST

    # 5. Disable with valid password
    res = api.post("/api/auth/2fa/disable/", {"password": "Password123!"})
    assert res.status_code == status.HTTP_200_OK
    user.refresh_from_db()
    assert user.totp_enabled is False


@pytest.mark.django_db
def test_2fa_login_flow(api):
    user = User.objects.create_user(email="secure@poliglot.kz", password="Password123!", name="Secure")
    secret = totp.generate_secret()
    user.totp_secret = secret
    user.totp_enabled = True
    user.save()

    # 1. First step login -> requires_2fa
    res = api.post("/api/auth/login/", {"email": "secure@poliglot.kz", "password": "Password123!", "remember": True})
    assert res.status_code == status.HTTP_200_OK
    assert res.data["requires_2fa"] is True
    temp_token = res.data["temp_token"]

    # 2. Verify with wrong code
    res = api.post("/api/auth/2fa/verify/", {"temp_token": temp_token, "code": "000000"})
    assert res.status_code == status.HTTP_400_BAD_REQUEST

    # 3. Verify with valid code
    valid_code = totp.generate_totp(secret)
    res = api.post("/api/auth/2fa/verify/", {"temp_token": temp_token, "code": valid_code})
    assert res.status_code == status.HTTP_200_OK
    assert res.data["email"] == "secure@poliglot.kz"
