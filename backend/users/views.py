import json
import logging
import secrets

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.utils.crypto import constant_time_compare
from django.utils.decorators import method_decorator
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from . import account, totp
from .authentication import REFRESH_COOKIE, REMEMBER_COOKIE, clear_auth_cookies, set_auth_cookies
from .models import Profile, User
from .reminders import user_from_token
from .serializers import (
    EMAIL_TAKEN,
    DeleteAccountSerializer,
    Disable2FASerializer,
    Enable2FASerializer,
    LoginSerializer,
    PasswordChangeSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetSerializer,
    ProfileSerializer,
    RegisterSerializer,
    UserSerializer,
    Verify2FASerializer,
    VerifyEmailSerializer,
)
from .verification import RESEND_SECONDS, check_code, send_code

logger = logging.getLogger(__name__)

LOGIN_ERROR = "Пошта немесе құпиясөз қате"
RESET_SENT = "Егер бұл пошта тіркелген болса, 5 минут ішінде сілтеме келеді."


def _login_response(user, remember: bool, status_code=status.HTTP_200_OK):
    refresh = RefreshToken.for_user(user)
    response = Response(UserSerializer(user).data, status=status_code)
    set_auth_cookies(response, str(refresh.access_token), str(refresh), remember)
    return response


def _client_ip(request):
    """The address of the client as seen by our own proxies.

    The first X-Forwarded-For entry is whatever the client sent, so it cannot be trusted. Each trusted proxy
    appends the address it saw: with N proxies the client is the N-th entry from the right.
    """
    hops = settings.TRUSTED_PROXY_COUNT
    forwarded = [ip.strip() for ip in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if ip.strip()]
    if hops and len(forwarded) >= hops:
        return forwarded[-hops]
    return request.META.get("REMOTE_ADDR", "")


def _send_code_safely(user) -> bool:
    """A mail server failure must not lose the account: the learner can ask for a new code later."""
    try:
        send_code(user)
    except Exception:
        logger.exception("Could not send the confirmation code to user %s", user.pk)
        return False
    return True


def _end_all_sessions(user):
    """Blacklists every refresh token of the user, so other devices are logged out."""
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)


@method_decorator(ensure_csrf_cookie, name="get")
class CsrfView(APIView):
    """Sets the csrftoken cookie that Angular echoes back in X-CSRFToken."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        return Response({"ok": True})


class RegisterView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            user = serializer.save()
        except IntegrityError:
            # Two registrations with the same email at the same moment.
            return Response({"email": [EMAIL_TAKEN]}, status=status.HTTP_400_BAD_REQUEST)
        if settings.REQUIRE_EMAIL_VERIFICATION:
            if _send_code_safely(user):
                cache.set(f"email-code-sent:{user.pk}", 1, RESEND_SECONDS)
        else:
            user.email_verified = True
            user.save(update_fields=["email_verified"])
        return _login_response(user, remember=True, status_code=status.HTTP_201_CREATED)


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({"detail": LOGIN_ERROR}, status=status.HTTP_400_BAD_REQUEST)
        email = serializer.validated_data["email"].lower().strip()

        # AUTH-09: 5 failed logins within 15 minutes lock the email for 15 minutes. One address gets more
        # tries, because many learners can share it (a school, a mobile operator).
        limits = {
            f"login-fail:email:{email}": settings.LOGIN_MAX_FAILURES,
            f"login-fail:ip:{_client_ip(request)}": settings.LOGIN_MAX_FAILURES_PER_IP,
        }
        keys = list(limits)
        if any((cache.get(k) or 0) >= limit for k, limit in limits.items()):
            return Response(
                {"detail": "Тым көп сәтсіз әрекет. 15 минуттан кейін қайталаңыз.", "code": "locked"},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        user = authenticate(request, email=email, password=serializer.validated_data["password"])
        if user is None:
            for key in keys:
                if not cache.add(key, 1, settings.LOGIN_LOCKOUT_SECONDS):
                    try:
                        cache.incr(key)
                    except ValueError:
                        cache.set(key, 1, settings.LOGIN_LOCKOUT_SECONDS)
            # AUTH-06: one generic message, never which field was wrong.
            return Response({"detail": LOGIN_ERROR}, status=status.HTTP_400_BAD_REQUEST)

        cache.delete_many(keys)
        remember = serializer.validated_data["remember"]
        if user.totp_enabled:
            temp_token = secrets.token_urlsafe(32)
            cache.set(f"2fa-temp:{temp_token}", {"user_id": user.pk, "remember": remember}, 300)
            return Response({"requires_2fa": True, "temp_token": temp_token})

        return _login_response(user, remember=remember)


class Verify2FAView(APIView):
    """POST /api/auth/2fa/verify/ — complete login with a 6-digit TOTP code."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = Verify2FASerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        temp_token = serializer.validated_data["temp_token"]
        code = serializer.validated_data["code"]

        data = cache.get(f"2fa-temp:{temp_token}")
        if not data:
            return Response(
                {"detail": "Сессияның уақыты өтті. Қайта кіріп көріңіз.", "code": "expired"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = User.objects.filter(pk=data["user_id"], is_active=True).first()
        if not user or not user.totp_enabled:
            return Response({"detail": "Пайдаланушы табылмады."}, status=status.HTTP_400_BAD_REQUEST)

        if not totp.verify_totp(user.totp_secret, code):
            return Response(
                {"detail": "Код қате. Google Authenticator-дегі кодты тексеріңіз.", "code": "invalid_code"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cache.delete(f"2fa-temp:{temp_token}")
        return _login_response(user, remember=data.get("remember", True))


class Setup2FAView(APIView):
    """GET /api/auth/2fa/setup/ — returns secret and otpauth URI to add to Google Authenticator."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        if user.totp_enabled:
            return Response({"totp_enabled": True})

        secret = cache.get(f"2fa-setup:{user.pk}")
        if not secret:
            secret = totp.generate_secret()
            cache.set(f"2fa-setup:{user.pk}", secret, 600)

        otpauth_url = totp.get_totp_uri(secret, user.email)
        return Response(
            {
                "totp_enabled": False,
                "secret": secret,
                "otpauth_url": otpauth_url,
            }
        )


class Enable2FAView(APIView):
    """POST /api/auth/2fa/enable/ — verifies the code and turns 2FA on for the user."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if user.totp_enabled:
            return Response({"detail": "2FA бұрыннан қосулы.", "totp_enabled": True})

        serializer = Enable2FASerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        code = serializer.validated_data["code"]

        secret = cache.get(f"2fa-setup:{user.pk}")
        if not secret:
            return Response(
                {"detail": "Баптау уақыты өтті. Қайта бастаңыз."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not totp.verify_totp(secret, code):
            return Response(
                {"detail": "Код қате. Google Authenticator-дегі кодты тексеріп, қайта енгізіңіз."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.totp_secret = secret
        user.totp_enabled = True
        user.save(update_fields=["totp_secret", "totp_enabled"])
        cache.delete(f"2fa-setup:{user.pk}")
        return Response({"ok": True, "totp_enabled": True})


class Disable2FAView(APIView):
    """POST /api/auth/2fa/disable/ — turns 2FA off with password verification."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        if not user.totp_enabled:
            return Response({"detail": "2FA қосылмаған.", "totp_enabled": False})

        serializer = Disable2FASerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        password = serializer.validated_data["password"]

        if not user.check_password(password):
            return Response({"detail": "Құпиясөз қате."}, status=status.HTTP_400_BAD_REQUEST)

        user.totp_enabled = False
        user.totp_secret = ""
        user.save(update_fields=["totp_secret", "totp_enabled"])
        return Response({"ok": True, "totp_enabled": False})


class RefreshView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        raw = request.COOKIES.get(REFRESH_COOKIE)
        if not raw:
            return Response({"detail": "No session"}, status=status.HTTP_401_UNAUTHORIZED)
        try:
            old = RefreshToken(raw)
            user = User.objects.get(pk=old["user_id"], is_active=True)
            old.blacklist()
        except (TokenError, User.DoesNotExist):
            response = Response({"detail": "Session expired"}, status=status.HTTP_401_UNAUTHORIZED)
            clear_auth_cookies(response)
            return response
        new = RefreshToken.for_user(user)
        response = Response({"ok": True})
        remember = request.COOKIES.get(REMEMBER_COOKIE) == "1"
        set_auth_cookies(response, str(new.access_token), str(new), remember)
        return response


class LogoutView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        raw = request.COOKIES.get(REFRESH_COOKIE)
        if raw:
            try:
                RefreshToken(raw).blacklist()
            except TokenError:
                pass
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_auth_cookies(response)
        return response


class MeView(APIView):
    # Also for learners who have not confirmed the email yet: the app sends them to the code screen.
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(UserSerializer(request.user).data)


class VerifyEmailView(APIView):
    """POST /api/auth/verify-email/ {code} — confirms the email with the 6-digit code."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = VerifyEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if request.user.email_verified:
            return Response(UserSerializer(request.user).data)
        error = check_code(request.user, serializer.validated_data["code"])
        if error:
            return Response({"detail": error}, status=status.HTTP_400_BAD_REQUEST)
        return Response(UserSerializer(request.user).data)


class ResendCodeView(APIView):
    """POST /api/auth/verify-email/resend/ — a new code, no sooner than 60 seconds after the last one."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.email_verified:
            return Response({"detail": "Пошта расталған."})
        key = f"email-code-sent:{request.user.pk}"
        if not cache.add(key, 1, RESEND_SECONDS):
            return Response(
                {"detail": "Жаңа кодты 60 секундтан кейін сұрауға болады.", "retry_after": RESEND_SECONDS},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        if not _send_code_safely(request.user):
            cache.delete(key)  # nothing was sent, so the learner may try again at once
            return Response(
                {"detail": "Хатты жіберу мүмкін болмады. Бірнеше минуттан кейін қайталаңыз.", "code": "mail_failed"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"detail": "Жаңа код жіберілді.", "retry_after": RESEND_SECONDS})


class ProfileView(APIView):
    """AUTH-04: after confirming the email the learner sets level and daily goal."""

    def patch(self, request):
        profile, _ = Profile.objects.get_or_create(user=request.user)
        serializer = ProfileSerializer(profile, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(UserSerializer(request.user).data)


class PasswordResetView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = PasswordResetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"].lower().strip()

        # AUTH-12: resend no sooner than 60 s. Applies to every email so it reveals nothing.
        if not cache.add(f"reset-sent:{email}", 1, RESEND_SECONDS):
            return Response(
                {"detail": "Хатты 60 секундтан кейін қайта жіберуге болады.", "retry_after": RESEND_SECONDS},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        user = User.objects.filter(email=email, is_active=True).first()
        if user:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            link = f"{settings.FRONTEND_URL}/reset/confirm?uid={uid}&token={token}"
            try:
                send_mail(
                    "PoliglotAi — құпиясөзді қалпына келтіру",
                    f"Сәлем, {user.name}!\n\nЖаңа құпиясөз орнату үшін сілтемені ашыңыз (1 сағат жарамды):\n{link}\n\n"
                    "Егер сіз сұрамасаңыз, бұл хатты елемеңіз.",
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                )
            except Exception:
                # Same answer as for an unknown email, so a failure does not reveal that the account exists.
                logger.exception("Could not send the password reset email to user %s", user.pk)
        # AUTH-11: identical answer for registered and unknown emails.
        return Response({"detail": RESET_SENT, "retry_after": RESEND_SECONDS})


class PasswordResetConfirmView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(data["uid"])))
        except (User.DoesNotExist, ValueError, TypeError, OverflowError):
            user = None
        # The token hashes the password and timestamp: valid for 1 hour and only once.
        if user is None or not default_token_generator.check_token(user, data["token"]):
            return Response(
                {"detail": "Сілтеме жарамсыз немесе мерзімі өтіп кеткен. Жаңасын сұраңыз."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        user.set_password(data["password"])
        user.save(update_fields=["password"])
        # Whoever knew the old password is logged out everywhere.
        _end_all_sessions(user)
        return Response({"detail": "Құпиясөз жаңартылды. Енді кіре аласыз."})


TEACHER_CODE_TRIES_PER_HOUR = 5


class BecomeTeacherView(APIView):
    """POST /api/auth/become-teacher/ {code}: the teacher's code from the school opens the teacher's cabinet."""

    def post(self, request):
        code = str(request.data.get("code", "")).strip()
        expected = settings.TEACHER_INVITE_CODE
        if not expected:
            return Response(
                {"detail": "Мұғалім коды әлі қосылмаған. Әкімшіге хабарласыңыз.", "code": "invalid_code"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        key = f"teacher-code-fail:{request.user.pk}"
        if (cache.get(key) or 0) >= TEACHER_CODE_TRIES_PER_HOUR:
            return Response(
                {"detail": "Тым көп қате код. Бір сағаттан кейін қайталаңыз.", "code": "throttled"},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        if not code or not constant_time_compare(code.upper(), expected.upper()):
            if not cache.add(key, 1, 3600):
                try:
                    cache.incr(key)
                except ValueError:
                    cache.set(key, 1, 3600)
            return Response(
                {"detail": "Код қате. Әкімшіден қайта сұраңыз.", "code": "invalid_code"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        request.user.is_teacher = True
        request.user.save(update_fields=["is_teacher"])
        return Response(UserSerializer(request.user).data)


def _password_checked(request, password, field):
    """None when the current password is right, otherwise the error response (wrong, or too many tries)."""
    if account.password_locked(request.user):
        return Response(
            {"detail": account.TOO_MANY_TRIES, "code": "throttled"}, status=status.HTTP_429_TOO_MANY_REQUESTS
        )
    if not account.confirm_password(request.user, password):
        return Response(
            {"detail": account.WRONG_PASSWORD, "code": "wrong_password", field: [account.WRONG_PASSWORD]},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return None


class PasswordChangeView(APIView):
    """POST /api/auth/password/ {old_password, password, password2}: other devices are logged out, this one stays."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PasswordChangeSerializer(data=request.data, context={"user": request.user})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        error = _password_checked(request, data["old_password"], "old_password")
        if error:
            return error
        user = request.user
        user.set_password(data["password"])
        user.save(update_fields=["password"])
        _end_all_sessions(user)
        response = _login_response(user, remember=request.COOKIES.get(REMEMBER_COOKIE) == "1")
        response.data = {"detail": "Құпиясөз өзгертілді. Басқа құрылғылардан шығып кеттіңіз."}
        return response


class ExportDataView(APIView):
    """GET /api/auth/export/: everything stored about the learner, as a JSON file to download."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        body = json.dumps(account.export_data(request.user), ensure_ascii=False, indent=2)
        response = HttpResponse(body, content_type="application/json; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="poliglotai-data.json"'
        response["Cache-Control"] = "no-store"
        return response


class DeleteAccountView(APIView):
    """POST /api/auth/delete/ {password}: the account and all its data are gone; there is no undo."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = DeleteAccountSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        error = _password_checked(request, serializer.validated_data["password"], "password")
        if error:
            return error
        user = request.user
        with transaction.atomic():
            _end_all_sessions(user)
            logger.info("Account %s deleted by its owner", user.pk)
            user.delete()  # words, chats, progress, groups taught and memberships go with it (CASCADE)
        response = Response(status=status.HTTP_204_NO_CONTENT)
        clear_auth_cookies(response)
        return response


UNSUBSCRIBED_PAGE = """<!doctype html><html lang="kk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>PoliglotAi</title></head>
<body style="font-family:system-ui,sans-serif;max-width:480px;margin:15vh auto;padding:0 16px;line-height:1.5">
<h1 style="font-size:22px">{title}</h1><p>{text}</p>{form}<p><a href="{url}">PoliglotAi</a></p></body></html>"""

UNSUBSCRIBE_FORM = """<form method="post"><button type="submit"
style="font:inherit;padding:12px 20px;border-radius:10px;
border:0;background:#d7262e;color:#fff;cursor:pointer">Хат жіберуді тоқтату</button></form>"""


class UnsubscribeRemindersView(APIView):
    """GET (the link in the email): a page with one button; POST (that button, or the mail app's one-click
    List-Unsubscribe-Post): no more reminder emails.

    The GET itself changes nothing: mail security scanners open every link in an email, and would otherwise
    unsubscribe learners who never clicked.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        if user_from_token(request.query_params.get("token", "")) is None:
            return self._invalid()
        return self._page(
            "Еске салғыш хаттарды тоқтату керек пе?",
            "Сабақ болмаған күндері поштаға хат келмейтін болады.",
            form=UNSUBSCRIBE_FORM,
        )

    def post(self, request):
        user_id = user_from_token(request.query_params.get("token", ""))
        if user_id is None:
            return self._invalid()
        Profile.objects.filter(user_id=user_id).update(reminder_enabled=False)
        return self._page(
            "Еске салғыштар өшірілді", "Бұдан былай хат жібермейміз. Қайта қосу үшін «Баптаулар» бетін ашыңыз."
        )

    def _invalid(self):
        return self._page("Сілтеме жарамсыз", "Еске салғыштарды «Баптаулар» бетінде өшіруге болады.", status_code=400)

    @staticmethod
    def _page(title, text, form="", status_code=200):
        page = UNSUBSCRIBED_PAGE.format(title=title, text=text, form=form, url=settings.FRONTEND_URL)
        return HttpResponse(page, status=status_code, content_type="text/html; charset=utf-8")
