from django.urls import path

from . import views

urlpatterns = [
    path("sign-in/chain/start", views.start),
    path("sign-in/chain/finish", views.finish),
    path("chain/answer", views.answer),
    path("me/chain-key", views.my_key),
    path("me/chain-key/link", views.link),
    path("sso/ticket", views.ticket),
]
