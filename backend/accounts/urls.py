from django.urls import path

from . import views

urlpatterns = [
    # getting in
    path("session", views.session),
    path("register", views.register),
    path("register/confirm", views.register_confirm),
    path("sign-in", views.sign_in),
    path("sign-in/passkey/options", views.passkey_options),
    path("sign-in/passkey", views.sign_in_passkey),
    path("sign-in/code/send", views.send_code),
    path("sign-in/code", views.sign_in_code),
    path("sign-out", views.sign_out),
    # forgot password
    path("password/forgot", views.forgot_password),
    path("password/reset/code", views.reset_code),
    path("password/reset/passkey", views.reset_passkey),
    path("password/reset", views.reset_password),
    # my account
    path("me", views.me_or_delete),
    path("me/settings", views.change_settings),
    path("me/sessions/<str:session_id>", views.sign_out_device),
    path("me/confirm", views.confirm),
    path("me/password", views.change_password),
    path("me/email", views.change_email),
    path("me/email/confirm", views.confirm_email),
    path("me/passkeys/options", views.new_passkey_options),
    path("me/passkeys", views.add_passkey),
    path("me/passkeys/<str:passkey_id>", views.remove_passkey),
    path("me/email-code", views.set_email_code),
    # notices
    path("notices", views.notice_list),
    path("notices/read", views.notices_read),
    path("notices/<str:notice_id>/mine", views.notice_mine),
    path("notices/<str:notice_id>/not-mine", views.notice_not_mine),
    # administrator
    path("admin/audit", views.admin_audit),
    path("admin/records", views.admin_records),
]
