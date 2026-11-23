from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra):
        if not email:
            raise ValueError("Email is required")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        Profile.objects.get_or_create(user=user)
        return user

    def create_superuser(self, email, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("email_verified", True)
        return self.create_user(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(unique=True)
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    email_verified = models.BooleanField(default=False)
    # Given in the admin: the teacher's cabinet (groups and their learners' progress).
    is_teacher = models.BooleanField("teacher", default=False)
    totp_secret = models.CharField(max_length=64, blank=True, default="")
    totp_enabled = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    class Meta:
        db_table = "users"

    def __str__(self):
        return self.email


LEVEL_ORDER = ["A0", "A1", "A2", "B1", "B2", "C1"]


class Profile(models.Model):
    class Level(models.TextChoices):
        # Self-assessed CEFR level. A0 ("from zero") sits below the CEFR scale; the course leads up to A2.
        A0 = "A0", "A0 — нөлден"
        A1 = "A1", "A1 — мектеп деңгейі"
        A2 = "A2", "A2 — негізгі деңгей"
        B1 = "B1", "B1 — орта деңгей"
        B2 = "B2", "B2 — ортадан жоғары"
        C1 = "C1", "C1 — жоғары деңгей"

    class NativeLanguage(models.TextChoices):
        # The language of rule explanations, translations of the tutor's lines and hints in the AI chat.
        KK = "kk", "Қазақша"
        RU = "ru", "Русский"

    class TargetLanguage(models.TextChoices):
        EN = "en", "English"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    native_language = models.CharField(max_length=2, choices=NativeLanguage.choices, default=NativeLanguage.KK)
    target_language = models.CharField(max_length=2, choices=TargetLanguage.choices, default=TargetLanguage.EN)
    level = models.CharField(max_length=2, choices=Level.choices, default=Level.A0)
    daily_new_limit = models.PositiveSmallIntegerField(default=10)  # 5, 10, 15 or 20 (SRS-07)
    daily_minutes = models.PositiveSmallIntegerField(default=15)
    # The day's conversation goal in the AI chat, in minutes; 0 = no chat goal (words only).
    daily_chat_minutes = models.PositiveSmallIntegerField(default=5)
    onboarded = models.BooleanField(default=False)
    # Daily email when the learner has not studied yet today (local time, settings.TIME_ZONE).
    reminder_enabled = models.BooleanField(default=True)
    reminder_hour = models.PositiveSmallIntegerField(default=19)
    reminder_sent_on = models.DateField(null=True, blank=True)
    # The week's summary, on Sundays at the same hour.
    weekly_sent_on = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "profiles"

    def __str__(self):
        return f"Profile({self.user_id})"


class EmailCode(models.Model):
    """A one-time 6-digit code sent to confirm the email. Only its HMAC is stored."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="email_codes")
    code_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used = models.BooleanField(default=False)

    class Meta:
        db_table = "email_codes"
        ordering = ["-created_at"]
