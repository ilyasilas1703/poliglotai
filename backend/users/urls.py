from django.urls import path

from . import views

urlpatterns = [
    path("csrf/", views.CsrfView.as_view()),
    path("register/", views.RegisterView.as_view()),
    path("login/", views.LoginView.as_view()),
    path("logout/", views.LogoutView.as_view()),
    path("refresh/", views.RefreshView.as_view()),
    path("me/", views.MeView.as_view()),
    path("verify-email/", views.VerifyEmailView.as_view()),
    path("verify-email/resend/", views.ResendCodeView.as_view()),
    path("profile/", views.ProfileView.as_view()),
    path("password-reset/", views.PasswordResetView.as_view()),
    path("password-reset/confirm/", views.PasswordResetConfirmView.as_view()),
    path("password/", views.PasswordChangeView.as_view()),
    path("2fa/verify/", views.Verify2FAView.as_view()),
    path("2fa/setup/", views.Setup2FAView.as_view()),
    path("2fa/enable/", views.Enable2FAView.as_view()),
    path("2fa/disable/", views.Disable2FAView.as_view()),
    path("become-teacher/", views.BecomeTeacherView.as_view()),
    path("export/", views.ExportDataView.as_view()),
    path("delete/", views.DeleteAccountView.as_view()),
    path("reminders/unsubscribe/", views.UnsubscribeRemindersView.as_view()),
]
