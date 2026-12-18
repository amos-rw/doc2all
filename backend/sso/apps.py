from django.apps import AppConfig


class SsoConfig(AppConfig):
    name = "sso"

    def ready(self):
        from . import service  # noqa: F401  (its signals end a visit on the chain when its session ends)
