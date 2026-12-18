from django.urls import include, path

urlpatterns = [
    path("api/", include("core.urls")),
    path("api/", include("accounts.urls")),
    path("api/", include("files.urls")),
    path("api/", include("sso.urls")),
]
